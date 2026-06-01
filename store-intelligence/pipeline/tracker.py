"""
Visitor Tracker — tracks visitors across frames, resolves Re-ID, emits events.

Re-ID strategy:
  Lightweight colour-histogram embedding (96-dim HSV histogram on upper body).
  Cosine similarity compared against recently closed sessions.
  If similarity ≥ REENTRY_SIM_THRESHOLD within REENTRY_WINDOW_SECS → REENTRY.

Entry / Exit logic (entry cameras only):
  A virtual horizontal line (entry_line_y from store_layout) divides the frame.
  Crossing south  → ENTRY;  crossing north → EXIT.
  Floor/billing cameras emit zone events only (no ENTRY/EXIT) to prevent
  double-counting via camera-field-of-view overlap.
"""
import hashlib
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

import cv2
import numpy as np

from emit import build_event
from zone_mapper import ZoneMapper

logger = logging.getLogger(__name__)

REENTRY_WINDOW_SECS      = 300    # 5-minute re-entry window
REENTRY_SIM_THRESHOLD    = 0.82   # cosine similarity to flag re-entry
DWELL_INTERVAL_SECS      = 30     # emit ZONE_DWELL every 30 s of continuous dwell
EXIT_TIMEOUT_SECS        = 5      # track gone for >5 s → closed
MAX_CLOSED_SESSIONS      = 500    # cap on stored closed sessions for Re-ID lookup


@dataclass
class _ZoneState:
    zone_id: str
    entered_at: datetime
    last_dwell_at: Optional[datetime] = None


@dataclass
class _Session:
    visitor_id: str
    track_id: int
    is_staff: bool
    started_at: datetime
    last_seen_at: datetime
    embedding: Optional[np.ndarray] = None
    current_zone: Optional[_ZoneState] = None
    prev_cy: Optional[int] = None          # for line-crossing detection
    entry_emitted: bool = False
    is_reentry: bool = False               # set by Re-ID at track creation
    seq: int = 0
    closed: bool = False


class VisitorTracker:
    def __init__(self):
        self._active: Dict[int, _Session] = {}      # track_id → session
        self._closed: List[_Session] = []
        self._last_seen: Dict[int, datetime] = {}

    # ------------------------------------------------------------------
    # Main per-frame update
    # ------------------------------------------------------------------
    def update(
        self,
        track_id: int,
        bbox: Tuple[int, int, int, int],
        frame: np.ndarray,
        crop: np.ndarray,
        frame_time: datetime,
        store_id: str,
        camera_id: str,
        camera_type: str,       # 'entry' | 'floor' | 'billing'
        is_staff: bool,
        conf: float,
        zone_mapper: ZoneMapper,
    ) -> List[dict]:
        events: List[dict] = []
        self._last_seen[track_id] = frame_time
        cx, cy = _centroid(bbox)

        # ── New track ──────────────────────────────────────────────────
        if track_id not in self._active:
            emb = _embed(crop)
            vid, is_reentry = self._resolve_identity(emb, frame_time)
            sess = _Session(
                visitor_id=vid,
                track_id=track_id,
                is_staff=is_staff,
                started_at=frame_time,
                last_seen_at=frame_time,
                embedding=emb,
                prev_cy=cy,
                is_reentry=is_reentry,     # ← stored here, used at line-crossing
            )
            self._active[track_id] = sess

            # On entry cameras: initial ENTRY emitted on first line-crossing
            # (handled below). For floor/billing: no ENTRY.

        sess = self._active[track_id]
        sess.last_seen_at = frame_time
        sess.is_staff = is_staff  # re-classify each frame (gradual change)

        # ── Entry / Exit line crossing (entry cameras only) ────────────
        if camera_type == "entry":
            cfg = zone_mapper.get_entry_config(camera_id)
            if cfg and sess.prev_cy is not None:
                line_y = cfg["entry_line_y"]
                direction = cfg.get("entry_direction", "south")
                crossing = _detect_crossing(sess.prev_cy, cy, line_y, direction)
                if crossing == "entry" and not sess.entry_emitted:
                    event_type = "REENTRY" if sess.is_reentry else "ENTRY"
                    sess.seq += 1
                    sess.entry_emitted = True
                    events.append(build_event(
                        store_id=store_id, camera_id=camera_id,
                        visitor_id=sess.visitor_id, event_type=event_type,
                        timestamp=frame_time, zone_id=None, dwell_ms=0,
                        is_staff=is_staff, confidence=conf, session_seq=sess.seq,
                    ))
                elif crossing == "exit" and sess.entry_emitted:
                    events.extend(self._emit_exit(sess, frame_time, store_id, camera_id, conf))
                    self._close_session(track_id, sess)
                    return events

        sess.prev_cy = cy

        # ── Zone tracking (all camera types) ──────────────────────────
        zone_id = zone_mapper.get_zone(cx, cy, camera_id)
        cur_zone_id = sess.current_zone.zone_id if sess.current_zone else None

        if zone_id != cur_zone_id:
            if sess.current_zone:
                dwell_ms = _ms_between(sess.current_zone.entered_at, frame_time)
                sess.seq += 1
                events.append(build_event(
                    store_id=store_id, camera_id=camera_id,
                    visitor_id=sess.visitor_id, event_type="ZONE_EXIT",
                    timestamp=frame_time, zone_id=cur_zone_id, dwell_ms=dwell_ms,
                    is_staff=is_staff, confidence=conf, session_seq=sess.seq,
                ))
            if zone_id:
                sess.current_zone = _ZoneState(zone_id=zone_id, entered_at=frame_time)
                sess.seq += 1
                events.append(build_event(
                    store_id=store_id, camera_id=camera_id,
                    visitor_id=sess.visitor_id, event_type="ZONE_ENTER",
                    timestamp=frame_time, zone_id=zone_id, dwell_ms=0,
                    is_staff=is_staff, confidence=conf, session_seq=sess.seq,
                ))
                # BILLING_QUEUE_JOIN
                if "BILL" in zone_id.upper():
                    qdepth = self._queue_depth(sess.visitor_id)
                    if qdepth > 0:
                        sess.seq += 1
                        events.append(build_event(
                            store_id=store_id, camera_id=camera_id,
                            visitor_id=sess.visitor_id,
                            event_type="BILLING_QUEUE_JOIN",
                            timestamp=frame_time, zone_id=zone_id, dwell_ms=0,
                            is_staff=is_staff, confidence=conf,
                            session_seq=sess.seq, queue_depth=qdepth,
                        ))
            else:
                sess.current_zone = None

        # ZONE_DWELL every 30 s
        if sess.current_zone:
            ref = sess.current_zone.last_dwell_at or sess.current_zone.entered_at
            if (frame_time - ref).total_seconds() >= DWELL_INTERVAL_SECS:
                dwell_ms = _ms_between(sess.current_zone.entered_at, frame_time)
                sess.seq += 1
                events.append(build_event(
                    store_id=store_id, camera_id=camera_id,
                    visitor_id=sess.visitor_id, event_type="ZONE_DWELL",
                    timestamp=frame_time, zone_id=sess.current_zone.zone_id,
                    dwell_ms=dwell_ms, is_staff=is_staff, confidence=conf,
                    session_seq=sess.seq,
                ))
                sess.current_zone.last_dwell_at = frame_time

        return events

    # ------------------------------------------------------------------
    # Timeout-based exit detection
    # ------------------------------------------------------------------
    def check_exits(
        self, frame_time: datetime, store_id: str, camera_id: str
    ) -> List[dict]:
        events: List[dict] = []
        to_close = [
            tid for tid, sess in self._active.items()
            if sess.last_seen_at == sess.started_at  # guard
            or (frame_time - self._last_seen.get(tid, sess.started_at)).total_seconds()
            > EXIT_TIMEOUT_SECS
        ]
        for tid in to_close:
            sess = self._active[tid]
            events.extend(
                self._emit_exit(sess, frame_time, store_id, camera_id, conf=0.70)
            )
            self._close_session(tid, sess)
        return events

    def flush_sessions(
        self, frame_time: datetime, store_id: str, camera_id: str
    ) -> List[dict]:
        events: List[dict] = []
        for tid in list(self._active.keys()):
            sess = self._active[tid]
            events.extend(
                self._emit_exit(sess, frame_time, store_id, camera_id, conf=0.70)
            )
            self._close_session(tid, sess)
        return events

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    def _emit_exit(
        self, sess: _Session, ts: datetime, store_id: str, camera_id: str, conf: float
    ) -> List[dict]:
        events: List[dict] = []
        if sess.current_zone:
            dwell_ms = _ms_between(sess.current_zone.entered_at, ts)
            sess.seq += 1
            events.append(build_event(
                store_id=store_id, camera_id=camera_id,
                visitor_id=sess.visitor_id, event_type="ZONE_EXIT",
                timestamp=ts, zone_id=sess.current_zone.zone_id,
                dwell_ms=dwell_ms, is_staff=sess.is_staff,
                confidence=conf, session_seq=sess.seq,
            ))
            sess.current_zone = None
        if sess.entry_emitted:
            sess.seq += 1
            events.append(build_event(
                store_id=store_id, camera_id=camera_id,
                visitor_id=sess.visitor_id, event_type="EXIT",
                timestamp=ts, zone_id=None, dwell_ms=0,
                is_staff=sess.is_staff, confidence=conf,
                session_seq=sess.seq,
            ))
        return events

    def _close_session(self, track_id: int, sess: _Session):
        self._active.pop(track_id, None)
        sess.closed = True
        self._closed.append(sess)
        if len(self._closed) > MAX_CLOSED_SESSIONS:
            self._closed = self._closed[-MAX_CLOSED_SESSIONS:]

    def _resolve_identity(
        self, emb: np.ndarray, now: datetime
    ) -> Tuple[str, bool]:
        cutoff = now - timedelta(seconds=REENTRY_WINDOW_SECS)
        best_sim, best_sess = 0.0, None
        for old in self._closed:
            if old.started_at < cutoff or old.embedding is None:
                continue
            sim = _cosine_sim(emb, old.embedding)
            if sim > best_sim:
                best_sim, best_sess = sim, old
        if best_sim >= REENTRY_SIM_THRESHOLD and best_sess:
            return best_sess.visitor_id, True
        short = hashlib.md5(uuid.uuid4().bytes).hexdigest()[:6]
        return f"VIS_{short}", False

    def _queue_depth(self, exclude_vid: str) -> int:
        return sum(
            1 for s in self._active.values()
            if s.visitor_id != exclude_vid
            and s.current_zone
            and "BILL" in s.current_zone.zone_id.upper()
        )


# ------------------------------------------------------------------
# Module-level helpers
# ------------------------------------------------------------------
def _centroid(bbox: Tuple[int, int, int, int]) -> Tuple[int, int]:
    x1, y1, x2, y2 = bbox
    return (x1 + x2) // 2, (y1 + y2) // 2


def _ms_between(start: datetime, end: datetime) -> int:
    return max(0, int((end - start).total_seconds() * 1000))


def _detect_crossing(
    prev_cy: int, curr_cy: int, line_y: int, direction: str
) -> Optional[str]:
    """
    Returns 'entry', 'exit', or None.
    direction='south' means entering = crossing line downward (increasing y).
    """
    if direction == "south":
        if prev_cy < line_y <= curr_cy:
            return "entry"
        if prev_cy >= line_y > curr_cy:
            return "exit"
    else:  # north
        if prev_cy > line_y >= curr_cy:
            return "entry"
        if prev_cy <= line_y < curr_cy:
            return "exit"
    return None


def _embed(crop: np.ndarray) -> np.ndarray:
    """96-dim normalised HSV histogram embedding (upper body)."""
    h = crop.shape[0]
    upper = crop[: max(1, int(h * 0.55))]
    if upper.size == 0:
        upper = crop
    try:
        hsv = cv2.cvtColor(upper, cv2.COLOR_BGR2HSV)
    except cv2.error:
        return np.zeros(96)
    hh = cv2.calcHist([hsv], [0], None, [32], [0, 180]).flatten()
    hs = cv2.calcHist([hsv], [1], None, [32], [0, 256]).flatten()
    hv = cv2.calcHist([hsv], [2], None, [32], [0, 256]).flatten()
    feat = np.concatenate([hh, hs, hv])
    norm = np.linalg.norm(feat) + 1e-6
    return feat / norm


def _cosine_sim(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-6))
