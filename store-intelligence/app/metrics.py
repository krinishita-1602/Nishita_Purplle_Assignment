"""
GET /stores/{store_id}/metrics
"""
import logging
from datetime import datetime, timezone, timedelta
from typing import List

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from sqlalchemy import text

from app.database import get_db, check_db_health
from app.models import StoreMetrics, ZoneDwell

logger = logging.getLogger(__name__)
router = APIRouter()

POS_WINDOW_MINUTES = 5   # visitor in billing ≤ 5 min before txn = converted


@router.get("/stores/{store_id}/metrics", response_model=StoreMetrics)
def get_metrics(
    store_id: str,
    window_hours: int = Query(default=24, ge=1, le=168),
    db: Session = Depends(get_db),
):
    if not check_db_health():
        raise HTTPException(status_code=503, detail={"error": "Database unavailable"})

    now = datetime.now(timezone.utc)
    window_start = now - timedelta(hours=window_hours)
    ws = window_start.strftime("%Y-%m-%dT%H:%M:%SZ")
    we = now.strftime("%Y-%m-%dT%H:%M:%SZ")

    # ── 1. Unique customer visitors ─────────────────────────────────
    row = db.execute(text("""
        SELECT COUNT(DISTINCT visitor_id) AS cnt
        FROM events
        WHERE store_id    = :store_id
          AND event_type  IN ('ENTRY','REENTRY')
          AND is_staff    = 0
          AND timestamp  >= :ws
          AND timestamp  <= :we
    """), {"store_id": store_id, "ws": ws, "we": we}).fetchone()
    unique_visitors = row.cnt if row else 0

    # ── 2. Conversion rate ───────────────────────────────────────────
    # A visitor is converted if they were in any BILLING zone within 5 min
    # before a POS transaction in the same store.
    converted = _compute_converted(db, store_id, ws, we)
    conversion_rate = (converted / unique_visitors) if unique_visitors > 0 else 0.0

    # ── 3. Avg dwell per zone ────────────────────────────────────────
    zone_rows = db.execute(text("""
        SELECT   zone_id,
                 AVG(dwell_ms)   AS avg_dwell,
                 COUNT(*)        AS visits
        FROM     events
        WHERE    store_id   = :store_id
          AND    event_type = 'ZONE_DWELL'
          AND    is_staff   = 0
          AND    zone_id    IS NOT NULL
          AND    timestamp >= :ws
          AND    timestamp <= :we
        GROUP BY zone_id
    """), {"store_id": store_id, "ws": ws, "we": we}).fetchall()

    avg_dwell = [
        ZoneDwell(
            zone_id=r.zone_id,
            avg_dwell_ms=round(r.avg_dwell, 1),
            visit_count=r.visits,
        )
        for r in zone_rows
    ]

    # ── 4. Current queue depth ───────────────────────────────────────
    # Recent BILLING_QUEUE_JOIN events in the last 30 min without a matching EXIT
    thirty_min_ago = (now - timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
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
    """), {"store_id": store_id, "cutoff": thirty_min_ago}).fetchone()
    queue_depth = q_row.qdepth if q_row else 0

    # ── 5. Abandonment rate ──────────────────────────────────────────
    aban_row = db.execute(text("""
        SELECT
            SUM(CASE WHEN event_type='BILLING_QUEUE_ABANDON' THEN 1 ELSE 0 END) AS abandoned,
            SUM(CASE WHEN event_type='BILLING_QUEUE_JOIN'    THEN 1 ELSE 0 END) AS joined
        FROM events
        WHERE store_id  = :store_id
          AND is_staff  = 0
          AND timestamp >= :ws
          AND timestamp <= :we
    """), {"store_id": store_id, "ws": ws, "we": we}).fetchone()
    joined    = aban_row.joined    or 0
    abandoned = aban_row.abandoned or 0
    abandonment_rate = (abandoned / joined) if joined > 0 else 0.0

    return StoreMetrics(
        store_id=store_id,
        window_start=ws,
        window_end=we,
        unique_visitors=unique_visitors,
        conversion_rate=round(conversion_rate, 4),
        avg_dwell_per_zone=avg_dwell,
        queue_depth=queue_depth,
        abandonment_rate=round(abandonment_rate, 4),
    )


def _compute_converted(db: Session, store_id: str, ws: str, we: str) -> int:
    """
    Count distinct visitors who were in a BILLING zone within POS_WINDOW_MINUTES
    before any POS transaction in the same store.
    """
    pos_rows = db.execute(text("""
        SELECT timestamp FROM pos_transactions
        WHERE  store_id  = :store_id
          AND  timestamp >= :ws
          AND  timestamp <= :we
    """), {"store_id": store_id, "ws": ws, "we": we}).fetchall()

    if not pos_rows:
        return 0

    converted_visitors = set()
    for txn in pos_rows:
        txn_ts = txn.timestamp
        # Compute window start = txn_ts - 5 minutes
        try:
            txn_dt = datetime.fromisoformat(txn_ts.replace("Z", "+00:00"))
        except ValueError:
            continue
        window_open = (txn_dt - timedelta(minutes=POS_WINDOW_MINUTES)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        rows = db.execute(text("""
            SELECT DISTINCT visitor_id FROM events
            WHERE store_id  = :store_id
              AND zone_id LIKE '%BILL%'
              AND is_staff = 0
              AND timestamp >= :wopen
              AND timestamp <= :txn_ts
        """), {"store_id": store_id, "wopen": window_open, "txn_ts": txn_ts}).fetchall()
        for r in rows:
            converted_visitors.add(r.visitor_id)

    return len(converted_visitors)
