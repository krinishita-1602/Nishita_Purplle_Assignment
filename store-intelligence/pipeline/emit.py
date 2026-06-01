"""
Event schema builder and emitter.
Writes structured events to a .jsonl file and optionally batches them
to the Intelligence API via POST /events/ingest.
"""
import json
import logging
import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional

import requests

logger = logging.getLogger(__name__)

VALID_EVENT_TYPES = {
    "ENTRY", "EXIT", "ZONE_ENTER", "ZONE_EXIT",
    "ZONE_DWELL", "BILLING_QUEUE_JOIN", "BILLING_QUEUE_ABANDON", "REENTRY",
}


def build_event(
    store_id: str,
    camera_id: str,
    visitor_id: str,
    event_type: str,
    timestamp: datetime,
    zone_id: Optional[str],
    dwell_ms: int,
    is_staff: bool,
    confidence: float,
    session_seq: int,
    queue_depth: Optional[int] = None,
    sku_zone: Optional[str] = None,
) -> dict:
    """Construct a fully-validated event dict matching the required schema."""
    assert event_type in VALID_EVENT_TYPES, f"Unknown event_type: {event_type}"
    return {
        "event_id": str(uuid.uuid4()),
        "store_id": store_id,
        "camera_id": camera_id,
        "visitor_id": visitor_id,
        "event_type": event_type,
        "timestamp": timestamp.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "zone_id": zone_id,
        "dwell_ms": max(0, int(dwell_ms)),
        "is_staff": bool(is_staff),
        "confidence": round(float(confidence), 4),
        "metadata": {
            "queue_depth": queue_depth,
            "sku_zone": sku_zone or zone_id,
            "session_seq": session_seq,
        },
    }


class EventEmitter:
    """Writes events to disk (.jsonl) and optionally flushes to the API."""

    def __init__(
        self,
        output_path: str,
        api_url: Optional[str] = None,
        batch_size: int = 100,
    ):
        self.api_url = api_url
        self.batch_size = batch_size
        self._buffer: list[dict] = []
        self.total_emitted = 0

        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        self._file = open(output_path, "a", encoding="utf-8")
        logger.info(f"EventEmitter → {output_path}  api={api_url or 'disabled'}")

    def emit(self, event: dict) -> None:
        self._file.write(json.dumps(event) + "\n")
        self._buffer.append(event)
        self.total_emitted += 1
        if self.api_url and len(self._buffer) >= self.batch_size:
            self._flush_to_api()

    def flush(self) -> None:
        self._file.flush()
        if self.api_url and self._buffer:
            self._flush_to_api()

    def _flush_to_api(self) -> None:
        payload = {"events": self._buffer}
        try:
            resp = requests.post(
                f"{self.api_url}/events/ingest", json=payload, timeout=15
            )
            if resp.status_code not in (200, 207):
                logger.warning(f"Ingest API returned HTTP {resp.status_code}")
        except Exception as exc:
            logger.error(f"Failed to POST events to API: {exc}")
        finally:
            self._buffer.clear()

    def __del__(self):
        try:
            self._file.close()
        except Exception:
            pass
