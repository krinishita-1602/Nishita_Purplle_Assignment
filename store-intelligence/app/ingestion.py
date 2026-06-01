"""
POST /events/ingest  — idempotent batch ingest endpoint.
"""
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException
from pydantic import ValidationError
from sqlalchemy.orm import Session
from sqlalchemy import text

from app.database import get_db, check_db_health
from app.models import EventIn, IngestRequest, IngestResponse

logger = logging.getLogger(__name__)
router = APIRouter()

INSERT_SQL = text("""
    INSERT OR IGNORE INTO events
        (event_id, store_id, camera_id, visitor_id, event_type,
         timestamp, zone_id, dwell_ms, is_staff, confidence,
         queue_depth, sku_zone, session_seq, ingested_at)
    VALUES
        (:event_id, :store_id, :camera_id, :visitor_id, :event_type,
         :timestamp, :zone_id, :dwell_ms, :is_staff, :confidence,
         :queue_depth, :sku_zone, :session_seq, :ingested_at)
""")


@router.post("/events/ingest", response_model=IngestResponse, status_code=200)
def ingest_events(payload: IngestRequest, db: Session = Depends(get_db)):
    """
    Accept up to 500 events per call.
    Idempotent: duplicate event_ids are silently ignored.
    Returns partial success (207 semantics) — errors included in response body.
    """
    if not check_db_health():
        raise HTTPException(status_code=503, detail={"error": "Database unavailable"})

    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    accepted = 0
    duplicate = 0
    errors: List[Dict[str, Any]] = []

    for raw in payload.events:
        try:
            row = {
                "event_id":   raw.event_id,
                "store_id":   raw.store_id,
                "camera_id":  raw.camera_id,
                "visitor_id": raw.visitor_id,
                "event_type": raw.event_type,
                "timestamp":  raw.timestamp,
                "zone_id":    raw.zone_id,
                "dwell_ms":   raw.dwell_ms,
                "is_staff":   int(raw.is_staff),
                "confidence": raw.confidence,
                "queue_depth": raw.metadata.queue_depth,
                "sku_zone":    raw.metadata.sku_zone,
                "session_seq": raw.metadata.session_seq,
                "ingested_at": now_str,
            }
            result = db.execute(INSERT_SQL, row)
            if result.rowcount == 0:
                duplicate += 1
            else:
                accepted += 1
        except Exception as exc:
            errors.append({"event_id": getattr(raw, "event_id", "?"), "error": str(exc)})

    try:
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.error(f"DB commit failed: {exc}")
        raise HTTPException(status_code=503, detail={"error": "Database write failed"})

    logger.info(
        f"ingest accepted={accepted} duplicate={duplicate} "
        f"rejected={len(errors)} total={len(payload.events)}"
    )
    return IngestResponse(
        accepted=accepted,
        rejected=len(errors),
        duplicate=duplicate,
        errors=errors,
    )


@router.post("/pos/ingest", status_code=200)
def ingest_pos(payload: dict, db: Session = Depends(get_db)):
    """Load POS transactions from pos_transactions.csv data."""
    transactions = payload.get("transactions", [])
    inserted = 0
    for t in transactions:
        try:
            db.execute(text("""
                INSERT OR IGNORE INTO pos_transactions
                    (transaction_id, store_id, timestamp, basket_value_inr)
                VALUES (:txn_id, :store_id, :timestamp, :amount)
            """), {
                "txn_id":    t["transaction_id"],
                "store_id":  t["store_id"],
                "timestamp": t["timestamp"],
                "amount":    t.get("basket_value_inr", 0),
            })
            inserted += 1
        except Exception:
            pass
    db.commit()
    return {"inserted": inserted}
