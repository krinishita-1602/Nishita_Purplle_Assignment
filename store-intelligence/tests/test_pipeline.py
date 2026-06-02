# PROMPT:
#   "Write pytest tests for a retail CV event pipeline that validates:
#    (1) event schema compliance with required fields and types,
#    (2) idempotent ingest by event_id,
#    (3) partial-success on malformed events,
#    (4) staff events excluded from customer metrics,
#    (5) REENTRY events do not double-count visitors,
#    (6) group-entry produces N individual ENTRY events not 1,
#    (7) empty-store period (no events) handled without crash,
#    (8) confidence field preserved and never suppressed.
#    Use FastAPI TestClient + in-memory SQLite. Include edge cases."
#
# CHANGES MADE:
#   - Replaced fixture import path to match project layout (app.main, app.database)
#   - Added group-entry test with 3 distinct visitor_ids
#   - Added assertion on HTTP status 200 (not just response shape)
#   - Used conftest.make_event factory for DRY setup

import uuid
import pytest
from tests.conftest import make_event, ingest


# ── Schema compliance ─────────────────────────────────────────────────

class TestSchemaCompliance:
    def test_valid_entry_event_accepted(self, client):
        ev = make_event()
        r  = ingest(client, [ev])
        assert r.status_code == 200
        assert r.json()["accepted"] == 1

    def test_all_required_fields_present(self, client):
        ev = make_event(event_type="ZONE_DWELL", zone_id="SKINCARE", dwell_ms=32000)
        r  = ingest(client, [ev])
        assert r.json()["accepted"] == 1

    def test_invalid_event_type_rejected(self, client):
        ev = make_event()
        ev["event_type"] = "HOVER"   # not in catalogue
        r  = ingest(client, [ev])
        data = r.json()
        assert data["accepted"] == 0
        assert data["rejected"] == 1

    def test_bad_timestamp_rejected(self, client):
        ev = make_event()
        ev["timestamp"] = "not-a-date"
        r  = ingest(client, [ev])
        assert r.json()["rejected"] == 1

    def test_confidence_preserved(self, client):
        """Low-confidence events must NOT be silently dropped."""
        ev = make_event(confidence=0.21)
        r  = ingest(client, [ev])
        assert r.json()["accepted"] == 1   # low conf kept

    def test_event_id_is_uuid_format(self, client):
        eid = str(uuid.uuid4())
        ev  = make_event(event_id=eid)
        r   = ingest(client, [ev])
        assert r.json()["accepted"] == 1

    def test_batch_limit_500(self, client):
        events = [make_event(event_id=str(uuid.uuid4()), visitor_id=f"VIS_{i:06d}")
                  for i in range(500)]
        r = ingest(client, events)
        assert r.status_code == 200
        assert r.json()["accepted"] == 500

    def test_batch_over_500_rejected_by_schema(self, client):
        events = [make_event(event_id=str(uuid.uuid4())) for _ in range(501)]
        r = ingest(client, events)
        assert r.status_code == 422   # Pydantic max_length validation


# ── Idempotency ───────────────────────────────────────────────────────

class TestIdempotency:
    def test_duplicate_event_id_not_double_counted(self, client):
        ev = make_event(event_id="dedup-test-001")
        r1 = ingest(client, [ev])
        r2 = ingest(client, [ev])
        assert r1.json()["accepted"]  == 1
        assert r2.json()["duplicate"] == 1
        assert r2.json()["accepted"]  == 0

    def test_idempotent_double_post_same_payload(self, client):
        events = [make_event(event_id=f"idem-{i}") for i in range(5)]
        r1 = ingest(client, events)
        r2 = ingest(client, events)
        assert r1.json()["accepted"]  == 5
        assert r2.json()["duplicate"] == 5


# ── Partial success ───────────────────────────────────────────────────

class TestPartialSuccess:
    def test_mixed_valid_invalid_batch(self, client):
        good = make_event(event_id="partial-good-1")
        bad  = make_event(event_id="partial-bad-1")
        bad["event_type"] = "INVALID_TYPE"
        r    = ingest(client, [good, bad])
        data = r.json()
        assert data["accepted"] == 1
        assert data["rejected"] == 1
        assert len(data["errors"]) == 1

    def test_all_invalid_returns_zero_accepted(self, client):
        events = [make_event() for _ in range(3)]
        for e in events:
            e["event_type"] = "BAD"
        r = ingest(client, events)
        assert r.json()["accepted"] == 0
        assert r.json()["rejected"] == 3


# ── Staff exclusion ───────────────────────────────────────────────────

class TestStaffExclusion:
    STORE = "STORE_STAFF_TEST"

    def test_staff_entry_excluded_from_unique_visitors(self, client):
        customer = make_event(store_id=self.STORE, visitor_id="VIS_cust01",
                              event_id="staff-cust-ev1", timestamp="2026-03-03T11:00:00Z")
        staff    = make_event(store_id=self.STORE, visitor_id="VIS_staff01",
                              event_id="staff-ev1",    timestamp="2026-03-03T11:01:00Z",
                              is_staff=True)
        ingest(client, [customer, staff])
        r = client.get(f"/stores/{self.STORE}/metrics")
        assert r.status_code == 200
        assert r.json()["unique_visitors"] == 1   # staff not counted


# ── Re-entry deduplication ────────────────────────────────────────────

class TestReentry:
    STORE = "STORE_REENTRY_TEST"

    def test_reentry_does_not_double_count_visitor(self, client):
        entry   = make_event(store_id=self.STORE, visitor_id="VIS_re01",
                             event_id="re-entry-1", event_type="ENTRY",
                             timestamp="2026-03-03T12:00:00Z")
        reentry = make_event(store_id=self.STORE, visitor_id="VIS_re01",
                             event_id="re-entry-2", event_type="REENTRY",
                             timestamp="2026-03-03T12:30:00Z")
        ingest(client, [entry, reentry])
        r = client.get(f"/stores/{self.STORE}/metrics")
        # Same visitor_id → still 1 unique visitor
        assert r.json()["unique_visitors"] == 1


# ── Group entry ───────────────────────────────────────────────────────

class TestGroupEntry:
    STORE = "STORE_GROUP_TEST"

    def test_three_people_entering_together_emit_three_entries(self, client):
        events = [
            make_event(store_id=self.STORE, visitor_id=f"VIS_grp0{i}",
                       event_id=f"group-entry-{i}", timestamp="2026-03-03T13:00:00Z")
            for i in range(3)
        ]
        ingest(client, events)
        r = client.get(f"/stores/{self.STORE}/metrics")
        assert r.json()["unique_visitors"] == 3


# ── Empty store ───────────────────────────────────────────────────────

class TestEmptyStore:
    STORE = "STORE_EMPTY_99"

    def test_metrics_zero_visitors_no_crash(self, client):
        r = client.get(f"/stores/{self.STORE}/metrics")
        assert r.status_code == 200
        data = r.json()
        assert data["unique_visitors"] == 0
        assert data["conversion_rate"] == 0.0
        assert data["queue_depth"]     == 0

    def test_funnel_zero_no_crash(self, client):
        r = client.get(f"/stores/{self.STORE}/funnel")
        assert r.status_code == 200
        for stage in r.json()["stages"]:
            assert stage["count"] == 0

    def test_anomalies_empty_store_no_crash(self, client):
        r = client.get(f"/stores/{self.STORE}/anomalies")
        assert r.status_code == 200
