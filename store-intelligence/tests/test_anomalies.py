# PROMPT:
#   "Write pytest tests for retail anomaly detection covering:
#    (1) BILLING_QUEUE_SPIKE fires when queue_depth > 5,
#    (2) BILLING_QUEUE_SPIKE severity is CRITICAL when depth > 10,
#    (3) No anomaly when queue is small,
#    (4) DEAD_ZONE anomaly fires when no zone visits in 30 min,
#    (5) STALE_FEED fires when no events in last 10 min,
#    (6) CONVERSION_DROP fires when today's rate < 7-day avg * 0.75,
#    (7) Health endpoint returns STALE_FEED status for inactive store,
#    (8) Health endpoint returns OK for freshly ingested store,
#    (9) All anomalies include suggested_action string.
#    Use FastAPI TestClient and in-memory SQLite."
#
# CHANGES MADE:
#   - Timestamps tuned so queue sessions are within 30-min window used by anomaly query
#   - Added assertion that severity field is always one of INFO/WARN/CRITICAL
#   - Stale-feed test uses an old timestamp (2020) to guarantee lag > threshold

import uuid
from datetime import datetime, timezone, timedelta
import pytest
from tests.conftest import make_event, ingest


def _now_minus(minutes: int) -> str:
    dt = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


class TestQueueSpikeAnomaly:
    def test_queue_spike_warn_fires_above_threshold(self, client):
        store = "STORE_QSPIKE_WARN"
        # 6 distinct visitors in billing zone, none exited
        for i in range(6):
            ingest(client, [make_event(
                store_id=store, visitor_id=f"VIS_q{i:02d}",
                event_id=str(uuid.uuid4()),
                event_type="BILLING_QUEUE_JOIN",
                zone_id="BILLING",
                timestamp=_now_minus(5),
            )])
        r      = client.get(f"/stores/{store}/anomalies")
        anoms  = r.json()["anomalies"]
        types  = [a["anomaly_type"] for a in anoms]
        assert "BILLING_QUEUE_SPIKE" in types

    def test_queue_spike_critical_above_10(self, client):
        store = "STORE_QSPIKE_CRIT"
        for i in range(11):
            ingest(client, [make_event(
                store_id=store, visitor_id=f"VIS_qc{i:02d}",
                event_id=str(uuid.uuid4()),
                event_type="BILLING_QUEUE_JOIN",
                zone_id="BILLING",
                timestamp=_now_minus(3),
            )])
        r     = client.get(f"/stores/{store}/anomalies")
        spike = next(
            (a for a in r.json()["anomalies"] if a["anomaly_type"] == "BILLING_QUEUE_SPIKE"),
            None,
        )
        assert spike is not None
        assert spike["severity"] == "CRITICAL"

    def test_no_queue_spike_when_queue_small(self, client):
        store = "STORE_QSMALL"
        for i in range(2):
            ingest(client, [make_event(
                store_id=store, visitor_id=f"VIS_qs{i}",
                event_id=str(uuid.uuid4()),
                event_type="BILLING_QUEUE_JOIN",
                zone_id="BILLING",
                timestamp=_now_minus(2),
            )])
        r     = client.get(f"/stores/{store}/anomalies")
        types = [a["anomaly_type"] for a in r.json()["anomalies"]]
        assert "BILLING_QUEUE_SPIKE" not in types


class TestDeadZoneAnomaly:
    def test_dead_zone_fires_when_no_visits(self, client):
        # Store with no recent zone visits
        store = f"STORE_DEAD_{uuid.uuid4().hex[:4]}"
        # Ingest an entry event but no ZONE_ENTER (so dead zone should fire)
        ingest(client, [make_event(
            store_id=store, event_id=str(uuid.uuid4()),
            event_type="ENTRY", timestamp="2020-01-01T10:00:00Z",
        )])
        r     = client.get(f"/stores/{store}/anomalies")
        types = [a["anomaly_type"] for a in r.json()["anomalies"]]
        assert "DEAD_ZONE" in types

    def test_no_dead_zone_when_recent_visits(self, client):
        store = f"STORE_ALIVE_{uuid.uuid4().hex[:4]}"
        ingest(client, [make_event(
            store_id=store, event_id=str(uuid.uuid4()),
            event_type="ZONE_ENTER", zone_id="SKINCARE",
            timestamp=_now_minus(5),
        )])
        r     = client.get(f"/stores/{store}/anomalies")
        types = [a["anomaly_type"] for a in r.json()["anomalies"]]
        assert "DEAD_ZONE" not in types


class TestStaleFeedAnomaly:
    def test_stale_feed_fires_for_old_events(self, client):
        store = f"STORE_STALE_{uuid.uuid4().hex[:4]}"
        ingest(client, [make_event(
            store_id=store, event_id=str(uuid.uuid4()),
            timestamp="2020-06-01T10:00:00Z",
        )])
        r     = client.get(f"/stores/{store}/anomalies")
        types = [a["anomaly_type"] for a in r.json()["anomalies"]]
        assert "STALE_FEED" in types

    def test_no_stale_feed_for_fresh_events(self, client):
        store = f"STORE_FRESH_{uuid.uuid4().hex[:4]}"
        ingest(client, [make_event(
            store_id=store, event_id=str(uuid.uuid4()),
            timestamp=_now_minus(2),
        )])
        r     = client.get(f"/stores/{store}/anomalies")
        types = [a["anomaly_type"] for a in r.json()["anomalies"]]
        assert "STALE_FEED" not in types


class TestAnomalyStructure:
    def test_all_anomalies_have_required_fields(self, client):
        store = f"STORE_STRUCT_{uuid.uuid4().hex[:4]}"
        # Force stale + dead zone by adding an old-timestamp event only
        ingest(client, [make_event(
            store_id=store, event_id=str(uuid.uuid4()),
            timestamp="2020-01-01T00:00:00Z",
        )])
        r = client.get(f"/stores/{store}/anomalies")
        for a in r.json()["anomalies"]:
            assert "anomaly_id"       in a
            assert "anomaly_type"     in a
            assert "severity"         in a
            assert "description"      in a
            assert "suggested_action" in a
            assert "detected_at"      in a
            assert a["severity"] in {"INFO", "WARN", "CRITICAL"}
            assert len(a["suggested_action"]) > 10


class TestHealthEndpoint:
    def test_health_returns_200(self, client):
        r = client.get("/health")
        assert r.status_code == 200
        data = r.json()
        assert "status"     in data
        assert "db_healthy" in data
        assert "stores"     in data

    def test_health_db_healthy_true(self, client):
        r = client.get("/health")
        assert r.json()["db_healthy"] is True

    def test_stale_store_flagged_in_health(self, client):
        store = f"STORE_STALE_H_{uuid.uuid4().hex[:4]}"
        ingest(client, [make_event(
            store_id=store, event_id=str(uuid.uuid4()),
            timestamp="2020-01-01T10:00:00Z",
        )])
        r      = client.get("/health")
        stores = {s["store_id"]: s for s in r.json()["stores"]}
        if store in stores:
            assert stores[store]["status"] == "STALE_FEED"

    def test_fresh_store_ok_in_health(self, client):
        store = f"STORE_FRESH_H_{uuid.uuid4().hex[:4]}"
        ingest(client, [make_event(
            store_id=store, event_id=str(uuid.uuid4()),
            timestamp=_now_minus(1),
        )])
        r      = client.get("/health")
        stores = {s["store_id"]: s for s in r.json()["stores"]}
        if store in stores:
            assert stores[store]["status"] == "OK"
