"""
Store Intelligence API — FastAPI entrypoint.
Structured JSON logging on every request (trace_id, store_id, latency_ms).
Graceful degradation: DB unavailable → 503, no raw stack traces in responses.
"""
import logging
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.database import init_db
from app.ingestion import router as ingest_router
from app.metrics   import router as metrics_router
from app.funnel    import router as funnel_router
from app.anomalies import router as anomalies_router
from app.health    import router as health_router

logging.basicConfig(
    level=logging.INFO,
    format='{"time":"%(asctime)s","level":"%(levelname)s","logger":"%(name)s","msg":%(message)s}',
)
logger = logging.getLogger("api")


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    logger.info('"Database initialised"')
    yield


app = FastAPI(
    title="Store Intelligence API",
    version="1.0.0",
    description="Real-time retail store analytics from CCTV detection pipeline",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def structured_logging_middleware(request: Request, call_next):
    trace_id  = str(uuid.uuid4())[:8]
    store_id  = request.path_params.get("store_id", "-")
    start     = time.perf_counter()

    try:
        response = await call_next(request)
    except Exception as exc:
        logger.error(
            f'"trace_id":"{trace_id}","error":"{exc}",'
            f'"path":"{request.url.path}"'
        )
        return JSONResponse(
            status_code=500,
            content={"error": "Internal server error", "trace_id": trace_id},
        )

    latency_ms = int((time.perf_counter() - start) * 1000)
    # Count events for ingest endpoint
    event_count = ""
    if "ingest" in request.url.path:
        event_count = f',"event_count":"see_response"'

    logger.info(
        f'"trace_id":"{trace_id}","store_id":"{store_id}",'
        f'"endpoint":"{request.url.path}","method":"{request.method}",'
        f'"status":{response.status_code},"latency_ms":{latency_ms}{event_count}'
    )
    response.headers["X-Trace-Id"] = trace_id
    return response


app.include_router(ingest_router)
app.include_router(metrics_router)
app.include_router(funnel_router)
app.include_router(anomalies_router)
app.include_router(health_router)


@app.get("/stores/{store_id}/heatmap")
def get_heatmap(store_id: str, window_hours: int = 24):
    """
    Zone visit frequency + avg dwell, normalised 0-100.
    Includes data_confidence=false if fewer than 20 sessions in window.
    """
    from datetime import datetime, timezone, timedelta
    from fastapi import Depends
    from app.database import get_db, check_db_health, SessionLocal
    from sqlalchemy import text

    if not check_db_health():
        return JSONResponse(status_code=503, content={"error": "Database unavailable"})

    now = datetime.now(timezone.utc)
    ws  = (now - timedelta(hours=window_hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    we  = now.strftime("%Y-%m-%dT%H:%M:%SZ")

    db = SessionLocal()
    try:
        rows = db.execute(text("""
            SELECT zone_id,
                   COUNT(DISTINCT visitor_id) AS visits,
                   AVG(dwell_ms)              AS avg_dwell
            FROM events
            WHERE store_id   = :sid
              AND event_type = 'ZONE_DWELL'
              AND is_staff   = 0
              AND zone_id    IS NOT NULL
              AND timestamp >= :ws AND timestamp <= :we
            GROUP BY zone_id
        """), {"sid": store_id, "ws": ws, "we": we}).fetchall()

        total_sessions_row = db.execute(text("""
            SELECT COUNT(DISTINCT visitor_id) AS cnt FROM events
            WHERE store_id=:sid AND event_type IN ('ENTRY','REENTRY')
              AND is_staff=0 AND timestamp>=:ws AND timestamp<=:we
        """), {"sid": store_id, "ws": ws, "we": we}).fetchone()
        total_sessions = total_sessions_row.cnt if total_sessions_row else 0
    finally:
        db.close()

    if not rows:
        return {
            "store_id": store_id,
            "zones": [],
            "data_confidence": total_sessions >= 20,
        }

    max_visits = max(r.visits for r in rows) or 1
    zones = [
        {
            "zone_id":          r.zone_id,
            "visit_count":      r.visits,
            "avg_dwell_ms":     round(r.avg_dwell or 0, 1),
            "normalised_score": round((r.visits / max_visits) * 100, 1),
        }
        for r in rows
    ]
    zones.sort(key=lambda z: z["normalised_score"], reverse=True)

    return {
        "store_id":        store_id,
        "zones":           zones,
        "data_confidence": total_sessions >= 20,
    }
