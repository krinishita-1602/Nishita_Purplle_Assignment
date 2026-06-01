"""
GET /health  — service and per-store feed status.
"""
import logging
from datetime import datetime, timezone, timedelta
from typing import List

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session
from sqlalchemy import text

from app.database import get_db, check_db_health
from app.models import HealthResponse, StoreFeedStatus

logger = logging.getLogger(__name__)
router = APIRouter()

STALE_THRESHOLD_MINUTES = 10


@router.get("/health", response_model=HealthResponse)
def health_check(db: Session = Depends(get_db)):
    db_ok  = check_db_health()
    now    = datetime.now(timezone.utc)
    now_s  = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    stores: List[StoreFeedStatus] = []

    if db_ok:
        store_rows = db.execute(text(
            "SELECT DISTINCT store_id FROM events"
        )).fetchall()
        store_ids = [r.store_id for r in store_rows]

        for sid in store_ids:
            row = db.execute(text("""
                SELECT MAX(timestamp) AS last_ts FROM events WHERE store_id = :sid
            """), {"sid": sid}).fetchone()

            last_ts = row.last_ts if row else None
            if last_ts:
                try:
                    last_dt = datetime.fromisoformat(last_ts.replace("Z", "+00:00"))
                    lag = (now - last_dt).total_seconds()
                    status = "STALE_FEED" if lag > STALE_THRESHOLD_MINUTES * 60 else "OK"
                except ValueError:
                    lag = None
                    status = "UNKNOWN"
            else:
                lag    = None
                status = "NO_DATA"

            stores.append(StoreFeedStatus(
                store_id=sid,
                last_event_at=last_ts,
                lag_seconds=round(lag, 1) if lag is not None else None,
                status=status,
            ))

    overall = "ok" if db_ok else "degraded"
    return HealthResponse(
        status=overall,
        db_healthy=db_ok,
        stores=stores,
        checked_at=now_s,
    )
