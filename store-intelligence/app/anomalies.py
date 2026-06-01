"""
GET /stores/{store_id}/anomalies
Detects: queue spike, conversion drop vs 7-day avg, dead zones, stale feed.
"""
import logging
import uuid
from datetime import datetime, timezone, timedelta
from typing import List

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from sqlalchemy import text

from app.database import get_db, check_db_health
from app.models import Anomaly, StoreAnomalies
from app.metrics import _compute_converted

logger = logging.getLogger(__name__)
router = APIRouter()

QUEUE_SPIKE_THRESHOLD     = 5      # queue depth > 5 → WARN; > 10 → CRITICAL
DEAD_ZONE_MINUTES         = 30     # no visits in any zone → INFO
CONVERSION_DROP_THRESHOLD = 0.25   # 25% drop vs 7-day avg → WARN; 50% → CRITICAL
STALE_FEED_MINUTES        = 10     # no events in 10 min → WARN


@router.get("/stores/{store_id}/anomalies", response_model=StoreAnomalies)
def get_anomalies(store_id: str, db: Session = Depends(get_db)):
    if not check_db_health():
        raise HTTPException(status_code=503, detail={"error": "Database unavailable"})

    anomalies: List[Anomaly] = []
    now     = datetime.now(timezone.utc)
    now_str = now.strftime("%Y-%m-%dT%H:%M:%SZ")

    # ── 1. Queue spike ────────────────────────────────────────────────
    cutoff_30 = (now - timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    q_row = db.execute(text("""
        SELECT COUNT(DISTINCT visitor_id) AS qdepth
        FROM events
        WHERE store_id   = :store_id
          AND event_type = 'BILLING_QUEUE_JOIN'
          AND is_staff   = 0
          AND timestamp >= :cutoff
          AND visitor_id NOT IN (
              SELECT visitor_id FROM events
              WHERE  store_id   = :store_id
                AND  event_type = 'EXIT'
                AND  timestamp >= :cutoff
          )
    """), {"store_id": store_id, "cutoff": cutoff_30}).fetchone()

    qdepth = q_row.qdepth if q_row else 0
    if qdepth > QUEUE_SPIKE_THRESHOLD:
        severity = "CRITICAL" if qdepth > 10 else "WARN"
        anomalies.append(Anomaly(
            anomaly_id=str(uuid.uuid4())[:8],
            anomaly_type="BILLING_QUEUE_SPIKE",
            severity=severity,
            description=f"Billing queue depth is {qdepth} (threshold {QUEUE_SPIKE_THRESHOLD})",
            suggested_action="Open additional billing counter or redirect staff to billing area.",
            detected_at=now_str,
            metadata={"queue_depth": qdepth},
        ))

    # ── 2. Conversion drop vs 7-day average ──────────────────────────
    today_ws  = (now - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
    today_we  = now_str
    hist_ws   = (now - timedelta(days=8)).strftime("%Y-%m-%dT%H:%M:%SZ")
    hist_we   = (now - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")

    # Today
    today_uv_row = db.execute(text("""
        SELECT COUNT(DISTINCT visitor_id) AS cnt FROM events
        WHERE store_id=:s AND event_type IN ('ENTRY','REENTRY')
          AND is_staff=0 AND timestamp>=:ws AND timestamp<=:we
    """), {"s": store_id, "ws": today_ws, "we": today_we}).fetchone()
    today_uv = today_uv_row.cnt if today_uv_row else 0
    today_conv = _compute_converted(db, store_id, today_ws, today_we)
    today_rate = today_conv / today_uv if today_uv > 0 else None

    # 7-day historical
    hist_uv_row = db.execute(text("""
        SELECT COUNT(DISTINCT visitor_id) AS cnt FROM events
        WHERE store_id=:s AND event_type IN ('ENTRY','REENTRY')
          AND is_staff=0 AND timestamp>=:ws AND timestamp<=:we
    """), {"s": store_id, "ws": hist_ws, "we": hist_we}).fetchone()
    hist_uv = hist_uv_row.cnt if hist_uv_row else 0
    hist_conv = _compute_converted(db, store_id, hist_ws, hist_we)
    hist_rate = hist_conv / hist_uv if hist_uv > 0 else None

    if today_rate is not None and hist_rate is not None and hist_rate > 0:
        drop_pct = (hist_rate - today_rate) / hist_rate
        if drop_pct >= CONVERSION_DROP_THRESHOLD:
            severity = "CRITICAL" if drop_pct >= 0.50 else "WARN"
            anomalies.append(Anomaly(
                anomaly_id=str(uuid.uuid4())[:8],
                anomaly_type="CONVERSION_DROP",
                severity=severity,
                description=(
                    f"Conversion rate {today_rate:.1%} is {drop_pct:.0%} below "
                    f"7-day average {hist_rate:.1%}"
                ),
                suggested_action=(
                    "Review product zone dwell data. Check if billing queue "
                    "abandonment has increased. Consider promotional intervention."
                ),
                detected_at=now_str,
                metadata={
                    "today_rate": round(today_rate, 4),
                    "hist_rate":  round(hist_rate, 4),
                    "drop_pct":   round(drop_pct, 4),
                },
            ))

    # ── 3. Dead zone (no zone visits in last 30 min) ──────────────────
    dead_cutoff = cutoff_30
    visited_zones_row = db.execute(text("""
        SELECT COUNT(*) AS cnt FROM events
        WHERE store_id   = :store_id
          AND event_type = 'ZONE_ENTER'
          AND is_staff   = 0
          AND timestamp >= :cutoff
    """), {"store_id": store_id, "cutoff": dead_cutoff}).fetchone()

    if (visited_zones_row.cnt == 0):
        anomalies.append(Anomaly(
            anomaly_id=str(uuid.uuid4())[:8],
            anomaly_type="DEAD_ZONE",
            severity="INFO",
            description="No customer zone visits recorded in the last 30 minutes.",
            suggested_action=(
                "Verify camera feeds are live and detection pipeline is running. "
                "Could be legitimate low-traffic period."
            ),
            detected_at=now_str,
            metadata={"window_minutes": 30},
        ))

    # ── 4. Stale feed ─────────────────────────────────────────────────
    stale_cutoff = (now - timedelta(minutes=STALE_FEED_MINUTES)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    fresh_row = db.execute(text("""
        SELECT COUNT(*) AS cnt FROM events
        WHERE store_id  = :store_id
          AND timestamp >= :cutoff
    """), {"store_id": store_id, "cutoff": stale_cutoff}).fetchone()

    if fresh_row.cnt == 0:
        anomalies.append(Anomaly(
            anomaly_id=str(uuid.uuid4())[:8],
            anomaly_type="STALE_FEED",
            severity="WARN",
            description=(
                f"No events received from {store_id} in the last "
                f"{STALE_FEED_MINUTES} minutes."
            ),
            suggested_action=(
                "Check detection pipeline process. Verify video feed from cameras. "
                "Check network connectivity between pipeline and API."
            ),
            detected_at=now_str,
            metadata={"stale_threshold_minutes": STALE_FEED_MINUTES},
        ))

    return StoreAnomalies(store_id=store_id, anomalies=anomalies)
