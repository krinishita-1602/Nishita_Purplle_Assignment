"""
GET /stores/{store_id}/funnel
Session-level conversion funnel:  Entry → Zone Visit → Billing Queue → Purchase
"""
import logging
from datetime import datetime, timezone, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from sqlalchemy import text

from app.database import get_db, check_db_health
from app.models import StoreFunnel, FunnelStage
from app.metrics import _compute_converted

logger = logging.getLogger(__name__)
router = APIRouter()


@router.get("/stores/{store_id}/funnel", response_model=StoreFunnel)
def get_funnel(
    store_id: str,
    window_hours: int = Query(default=24, ge=1, le=168),
    db: Session = Depends(get_db),
):
    if not check_db_health():
        raise HTTPException(status_code=503, detail={"error": "Database unavailable"})

    now = datetime.now(timezone.utc)
    ws  = (now - timedelta(hours=window_hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    we  = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    params = {"store_id": store_id, "ws": ws, "we": we}

    # Stage 1 — unique customer sessions (ENTRY or REENTRY, deduplicated by visitor_id)
    r = db.execute(text("""
        SELECT COUNT(DISTINCT visitor_id) AS cnt
        FROM events
        WHERE store_id   = :store_id
          AND event_type IN ('ENTRY','REENTRY')
          AND is_staff   = 0
          AND timestamp >= :ws AND timestamp <= :we
    """), params).fetchone()
    s1_entry = r.cnt if r else 0

    # Stage 2 — sessions that visited ≥1 product zone (excluding ENTRY_ZONE / BILLING)
    r = db.execute(text("""
        SELECT COUNT(DISTINCT visitor_id) AS cnt
        FROM events
        WHERE store_id   = :store_id
          AND event_type = 'ZONE_ENTER'
          AND is_staff   = 0
          AND zone_id    NOT LIKE '%ENTRY%'
          AND zone_id    NOT LIKE '%BILL%'
          AND timestamp >= :ws AND timestamp <= :we
    """), params).fetchone()
    s2_zone = r.cnt if r else 0

    # Stage 3 — sessions that reached billing queue
    r = db.execute(text("""
        SELECT COUNT(DISTINCT visitor_id) AS cnt
        FROM events
        WHERE store_id   = :store_id
          AND event_type IN ('BILLING_QUEUE_JOIN','ZONE_ENTER')
          AND zone_id    LIKE '%BILL%'
          AND is_staff   = 0
          AND timestamp >= :ws AND timestamp <= :we
    """), params).fetchone()
    s3_billing = r.cnt if r else 0

    # Stage 4 — converted (POS-correlated)
    s4_purchase = _compute_converted(db, store_id, ws, we)

    def drop(prev: int, curr: int) -> float:
        if prev == 0:
            return 0.0
        return round((1 - curr / prev) * 100, 1)

    stages = [
        FunnelStage(stage="Entry",        count=s1_entry,   drop_off_pct=0.0),
        FunnelStage(stage="Zone Visit",   count=s2_zone,    drop_off_pct=drop(s1_entry,   s2_zone)),
        FunnelStage(stage="Billing Queue",count=s3_billing, drop_off_pct=drop(s2_zone,    s3_billing)),
        FunnelStage(stage="Purchase",     count=s4_purchase,drop_off_pct=drop(s3_billing, s4_purchase)),
    ]

    return StoreFunnel(store_id=store_id, stages=stages)
