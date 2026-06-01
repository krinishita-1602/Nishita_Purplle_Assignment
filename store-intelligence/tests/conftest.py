"""
Shared pytest fixtures.
DATABASE_URL is set to in-memory SQLite BEFORE any app module is imported,
so SQLAlchemy picks it up at engine-creation time.
"""
import os
import uuid

# ── MUST be set before any app import ─────────────────────────────────
os.environ["DATABASE_URL"] = "sqlite:///:memory:"

import pytest
from fastapi.testclient import TestClient

from app.database import init_db, SessionLocal
from app.main import app


@pytest.fixture(scope="session", autouse=True)
def setup_db():
    """Create all tables once for the entire test session."""
    init_db()
    yield


@pytest.fixture()
def db():
    """Yield a DB session, rollback after each test."""
    session = SessionLocal()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


@pytest.fixture()
def client(setup_db):
    """FastAPI TestClient with tables already created."""
    with TestClient(app) as c:
        yield c


# ── Event factory ──────────────────────────────────────────────────────

def make_event(
    event_type="ENTRY",
    store_id="STORE_BLR_002",
    visitor_id="VIS_aaa111",
    camera_id="CAM_ENTRY_01",
    timestamp="2026-03-03T10:00:00Z",
    zone_id=None,
    dwell_ms=0,
    is_staff=False,
    confidence=0.92,
    session_seq=1,
    queue_depth=None,
    event_id=None,
):
    return {
        "event_id":   event_id or str(uuid.uuid4()),
        "store_id":   store_id,
        "camera_id":  camera_id,
        "visitor_id": visitor_id,
        "event_type": event_type,
        "timestamp":  timestamp,
        "zone_id":    zone_id,
        "dwell_ms":   dwell_ms,
        "is_staff":   is_staff,
        "confidence": confidence,
        "metadata":   {
            "queue_depth": queue_depth,
            "sku_zone":    zone_id,
            "session_seq": session_seq,
        },
    }


def ingest(client, events: list):
    return client.post("/events/ingest", json={"events": events})
