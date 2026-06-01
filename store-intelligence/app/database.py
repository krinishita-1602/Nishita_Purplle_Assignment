"""
Database initialisation and session management.
Uses synchronous SQLAlchemy + SQLite (or PostgreSQL via DATABASE_URL env var).
"""
import logging
import os
from contextlib import contextmanager

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker, Session

logger = logging.getLogger(__name__)

DATABASE_URL = os.getenv(
    "DATABASE_URL", "sqlite:////data/store_intelligence.db"
)

connect_args = {}
if DATABASE_URL.startswith("sqlite"):
    connect_args = {"check_same_thread": False}

engine = create_engine(
    DATABASE_URL,
    connect_args=connect_args,
    pool_pre_ping=True,
)

# Enable WAL mode for SQLite (better concurrent read perf)
if DATABASE_URL.startswith("sqlite"):
    @event.listens_for(engine, "connect")
    def _set_wal(dbapi_conn, _):
        dbapi_conn.execute("PRAGMA journal_mode=WAL")
        dbapi_conn.execute("PRAGMA synchronous=NORMAL")

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db():
    """Create all tables and indexes."""
    ddl = [
        """
        CREATE TABLE IF NOT EXISTS events (
            event_id    TEXT PRIMARY KEY,
            store_id    TEXT NOT NULL,
            camera_id   TEXT NOT NULL,
            visitor_id  TEXT NOT NULL,
            event_type  TEXT NOT NULL,
            timestamp   TEXT NOT NULL,
            zone_id     TEXT,
            dwell_ms    INTEGER DEFAULT 0,
            is_staff    INTEGER DEFAULT 0,
            confidence  REAL,
            queue_depth INTEGER,
            sku_zone    TEXT,
            session_seq INTEGER,
            ingested_at TEXT NOT NULL
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_ev_store_ts  ON events(store_id, timestamp)",
        "CREATE INDEX IF NOT EXISTS idx_ev_visitor    ON events(visitor_id)",
        "CREATE INDEX IF NOT EXISTS idx_ev_type       ON events(event_type)",
        "CREATE INDEX IF NOT EXISTS idx_ev_zone       ON events(store_id, zone_id)",
        """
        CREATE TABLE IF NOT EXISTS pos_transactions (
            transaction_id   TEXT PRIMARY KEY,
            store_id         TEXT NOT NULL,
            timestamp        TEXT NOT NULL,
            basket_value_inr REAL
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_pos_store_ts ON pos_transactions(store_id, timestamp)",
    ]
    with engine.connect() as conn:
        for stmt in ddl:
            conn.execute(text(stmt))
        conn.commit()
    logger.info(f"Database ready: {DATABASE_URL}")


def check_db_health() -> bool:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception as exc:
        logger.error(f"DB health check failed: {exc}")
        return False
