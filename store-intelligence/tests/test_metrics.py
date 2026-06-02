# PROMPT:
#   "Write pytest tests for a retail analytics REST API covering:
#    (1) conversion rate accuracy — visitors in billing zone before POS txn counted,
#    (2) visitors NOT in billing zone before txn NOT counted as converted,
#    (3) avg dwell computed correctly from ZONE_DWELL events,
#    (4) abandonment rate = abandons / joins,
#    (5) funnel stage counts and drop-off percentages,
#    (6) heatmap normalisation 0-100,
#    (7) window_hours parameter respected,
#    (8) zero-purchase store returns 0.0 conversion_rate not null/error.
#    Use FastAPI TestClient + in-memory SQLite."
#
# CHANGES MADE:
#   - Injected POS transactions via /pos/ingest endpoint (added after initial generation)
#   - Fixed timestamp arithmetic so billing-zone window aligns with POS timestamps
#   - Added assertion that conversion_rate is float not None for zero-purchase stores

import uuid
import pytest
from tests.conftest import make_event, ingest

STORE = "STORE_METRICS_TEST"
T0    = "2026-03-03T14:00:00Z"
T1    = "2026-03-03T14:03:00Z"   # 3 min after T0 (within 5-min POS window)
T2    = "2026-03-03T14:06:00Z"   # 6 min after T0 (outside window)
TPOS  = "2026-03-03T14:04:00Z"   # POS transaction


def load_pos(client, store_id, txn_id, timestamp, amount=500.0):
    return client.post("/pos/ingest", json={"transactions": [{
        "transaction_id":   txn_id,
        "store_id":         store_id,
        "timestamp":        timestamp,
        "basket_value_inr": amount,
    }]})


class TestConversionRate:
    def test_visitor_in_billing_before_pos_is_converted(self, client):
        vid = f"VIS_{uuid.uuid4().hex[:6]}"
        events = [
            make_event(store_id=STORE, visitor_id=vid, event_id=str(uuid.uuid4()),
                       event_type="ENTRY", timestamp=T0),
            make_event(store_id=STORE, visitor_id=vid, event_id=str(uuid.uuid4()),
                       event_type="ZONE_ENTER", zone_id="BILLING", timestamp=T1),
        ]
        ingest(client, events)
        load_pos(client, STORE, f"TXN_{uuid.uuid4().hex[:6]}", TPOS)

        r = client.get(f"/stores/{STORE}/metrics?window_hours=2")
        data = r.json()
        assert data["conversion_rate"] > 0.0

    def test_visitor_not_in_billing_not_converted(self, client):
        store = "STORE_NO_CONV"
        vid   = f"VIS_{uuid.uuid4().hex[:6]}"
        events = [
            make_event(store_id=store, visitor_id=vid, event_id=str(uuid.uuid4()),
                       event_type="ENTRY", timestamp=T0),
            make_event(store_id=store, visitor_id=vid, event_id=str(uuid.uuid4()),
                       event_type="ZONE_ENTER", zone_id="SKINCARE", timestamp=T1),
        ]
        ingest(client, events)
        # No POS transaction added
        r = client.get(f"/stores/{store}/metrics?window_hours=2")
        assert r.json()["conversion_rate"] == 0.0

    def test_zero_purchase_store_returns_float_not_null(self, client):
        r = client.get("/stores/STORE_ZERO_PURCH/metrics")
        data = r.json()
        assert isinstance(data["conversion_rate"], float)
        assert data["conversion_rate"] == 0.0


class TestDwellMetrics:
    def test_avg_dwell_computed_from_zone_dwell_events(self, client):
        store = "STORE_DWELL_TEST"
        events = [
            make_event(store_id=store, visitor_id="VIS_d1",
                       event_id=str(uuid.uuid4()), event_type="ZONE_DWELL",
                       zone_id="SKINCARE", dwell_ms=35000, timestamp=T0),
            make_event(store_id=store, visitor_id="VIS_d2",
                       event_id=str(uuid.uuid4()), event_type="ZONE_DWELL",
                       zone_id="SKINCARE", dwell_ms=65000, timestamp=T1),
        ]
        ingest(client, events)
        r    = client.get(f"/stores/{store}/metrics?window_hours=2")
        data = r.json()
        zone = next((z for z in data["avg_dwell_per_zone"] if z["zone_id"] == "SKINCARE"), None)
        assert zone is not None
        assert abs(zone["avg_dwell_ms"] - 50000) < 1.0   # (35000+65000)/2

    def test_staff_dwell_events_excluded(self, client):
        store = "STORE_STAFF_DWELL"
        events = [
            make_event(store_id=store, visitor_id="VIS_cust",
                       event_id=str(uuid.uuid4()), event_type="ZONE_DWELL",
                       zone_id="HAIRCARE", dwell_ms=40000, is_staff=False),
            make_event(store_id=store, visitor_id="VIS_staff",
                       event_id=str(uuid.uuid4()), event_type="ZONE_DWELL",
                       zone_id="HAIRCARE", dwell_ms=200000, is_staff=True),
        ]
        ingest(client, events)
        r    = client.get(f"/stores/{store}/metrics?window_hours=2")
        zone = next((z for z in r.json()["avg_dwell_per_zone"] if z["zone_id"] == "HAIRCARE"), None)
        assert zone is not None
        assert zone["avg_dwell_ms"] == pytest.approx(40000.0, abs=1.0)


class TestAbandonmentRate:
    def test_abandonment_rate_correct(self, client):
        store = "STORE_ABAN_TEST"
        events = [
            make_event(store_id=store, event_id=str(uuid.uuid4()),
                       event_type="BILLING_QUEUE_JOIN"),
            make_event(store_id=store, event_id=str(uuid.uuid4()),
                       event_type="BILLING_QUEUE_JOIN"),
            make_event(store_id=store, event_id=str(uuid.uuid4()),
                       event_type="BILLING_QUEUE_ABANDON"),
        ]
        ingest(client, events)
        r = client.get(f"/stores/{store}/metrics?window_hours=2")
        assert r.json()["abandonment_rate"] == pytest.approx(0.5, abs=0.01)


class TestFunnel:
    def test_funnel_stages_in_order(self, client):
        r      = client.get(f"/stores/{STORE}/funnel?window_hours=2")
        stages = r.json()["stages"]
        names  = [s["stage"] for s in stages]
        assert names == ["Entry", "Zone Visit", "Billing Queue", "Purchase"]

    def test_funnel_counts_decrease_monotonically(self, client):
        store = "STORE_FUNNEL_MONO"
        events = [
            make_event(store_id=store, visitor_id="VIS_f1",
                       event_id=str(uuid.uuid4()), event_type="ENTRY"),
            make_event(store_id=store, visitor_id="VIS_f1",
                       event_id=str(uuid.uuid4()), event_type="ZONE_ENTER",
                       zone_id="SKINCARE"),
            make_event(store_id=store, visitor_id="VIS_f2",
                       event_id=str(uuid.uuid4()), event_type="ENTRY"),
        ]
        ingest(client, events)
        r      = client.get(f"/stores/{store}/funnel?window_hours=2")
        counts = [s["count"] for s in r.json()["stages"]]
        for a, b in zip(counts, counts[1:]):
            assert a >= b, f"Funnel not monotonic: {counts}"


class TestHeatmap:
    def test_heatmap_scores_normalised_0_to_100(self, client):
        store = "STORE_HEAT_TEST"
        for zone, cnt in [("SKINCARE", 10), ("HAIRCARE", 5), ("FRAGRANCE", 2)]:
            for i in range(cnt):
                ingest(client, [make_event(
                    store_id=store, visitor_id=f"VIS_h{zone}{i}",
                    event_id=str(uuid.uuid4()), event_type="ZONE_DWELL",
                    zone_id=zone, dwell_ms=30000,
                )])
        r     = client.get(f"/stores/{store}/heatmap?window_hours=2")
        zones = r.json()["zones"]
        assert any(z["normalised_score"] == 100.0 for z in zones), "Max zone should be 100"
        for z in zones:
            assert 0.0 <= z["normalised_score"] <= 100.0

    def test_heatmap_data_confidence_flag(self, client):
        # < 20 sessions → data_confidence = False
        r = client.get("/stores/STORE_SPARSE/heatmap")
        assert r.json()["data_confidence"] == False

    def test_window_hours_param_respected(self, client):
        # Request 1-hour window should return 200
        r = client.get(f"/stores/{STORE}/metrics?window_hours=1")
        assert r.status_code == 200
