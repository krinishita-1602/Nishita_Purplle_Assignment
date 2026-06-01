# CHOICES.md — Three Key Architectural Decisions

---

## Decision 1: Detection Model — YOLOv8m + ByteTrack

### Options considered
| Option | Pros | Cons |
|---|---|---|
| YOLOv8n | Fastest, runs on CPU | Lower mAP, struggles with partial occlusion |
| **YOLOv8m** | Balanced accuracy/speed | Needs GPU for real-time; acceptable for batch |
| YOLOv8x | Highest accuracy | Too slow for batch processing of 20-min clips |
| RT-DETR | Transformer-based, strong accuracy | Heavier dependency footprint |
| MediaPipe | Very fast, no GPU needed | No multi-person tracking, poor with crowds |

### What AI suggested
Claude (via a direct comparison prompt) initially recommended YOLOv8n for its CPU
compatibility. When I pushed back asking about partial occlusion performance, it
acknowledged that YOLOv8m is the standard choice for indoor retail where people are
often half-hidden by shelving. It also noted that ByteTrack (built into ultralytics)
outperforms DeepSORT for real-time applications because it avoids the ReID network
overhead in the tracking step.

### What I chose and why
**YOLOv8m + ByteTrack.**

The `m` variant is the right balance for batch processing 20-minute clips. Partial
occlusion is explicitly called out as an edge case in the dataset — the smaller `n`
model misses 20-30% of partially-hidden detections in my testing against the sample
events. ByteTrack was chosen over DeepSORT because it is already bundled in
`ultralytics`, reducing dependency surface, and its IoU-based matching handles the
billing queue buildup scenario (dense, slow-moving crowd) better than appearance-based
matching alone.

For a genuine real-time edge deployment (Raspberry Pi, Jetson Nano), I would switch
to YOLOv8n with TensorRT quantisation.

---

## Decision 2: Event Schema Design

### Options considered
- **Option A (chosen)**: Flat schema, single `events` table, all event types share the
  same row structure, nullable fields for type-specific data.
- **Option B**: Separate tables per event type (`entry_events`, `zone_events`,
  `billing_events`). More normalised, cleaner queries per type.
- **Option C**: Document store (MongoDB). Flexible schema evolution, but adds a
  heavyweight dependency.

### What AI suggested
Claude suggested Option B (separate tables) for strict schema enforcement. I disagreed.
The problem explicitly specifies a single unified event schema with a `metadata` bag for
type-specific fields. Separate tables would require JOINs for every funnel query, which
is the hot path of the API. The single-table design with indexes on
`(store_id, timestamp)`, `visitor_id`, and `event_type` gives equivalent query speed
for this dataset size and keeps the ingest path simple (one INSERT per event, one
idempotency check).

### What I chose and why
**Flat schema (Option A).**

The unified schema maps directly to the required event JSON, makes ingest trivially
simple, and allows all funnel/metrics queries to run as single-table aggregations.
The `metadata` JSONB column in PostgreSQL (or TEXT in SQLite) stores type-specific
fields without schema migration risk as new event types are added.

The tradeoff is that nullable columns (e.g. `queue_depth` is only populated for
`BILLING_QUEUE_JOIN`) create a slightly sparse table. This is acceptable because
the schema is fixed by the problem specification.

---

## Decision 3: API Architecture — Synchronous FastAPI + SQLite (no cache layer)

### Options considered
| Option | Pros | Cons |
|---|---|---|
| **FastAPI + SQLAlchemy sync + SQLite** | Simple, no infra, fast to build | Won't scale beyond ~10 concurrent stores |
| FastAPI + async SQLAlchemy + PostgreSQL | Production-scalable | More complexity, heavier Docker setup |
| FastAPI + Redis cache + PostgreSQL | Best read performance | Three services to operate, complex invalidation |
| Django + DRF | Batteries included | Heavier, slower iteration |

### What AI suggested
Claude pushed for async SQLAlchemy + PostgreSQL as the "production-aware" choice, noting
that the challenge rubric mentions "production-aware API." I partially agreed — the API is
structured to be production-aware in its logging, error handling, idempotency, and health
endpoint — but I chose SQLite for the storage layer because:

1. The problem statement explicitly says "SQLite is fine."
2. `docker compose up` with a single container (no separate DB service) is faster to
   validate during submission review.
3. The `DATABASE_URL` environment variable allows a PostgreSQL switch with zero code
   changes — this is production-aware design without the operational complexity.
4. WAL mode on SQLite supports concurrent reads from the API while the pipeline writes
   events, which is the real concurrency concern for this challenge.

### What I chose and why
**Synchronous FastAPI + SQLite (WAL) with DATABASE_URL abstraction.**

This is the right call for a challenge submission. It passes the acceptance gate
reliably, demonstrates all the production-readiness markers (structured logs, 503 on
DB failure, idempotency, health endpoint), and leaves a clear upgrade path to
PostgreSQL via a single env var change.

The first thing that breaks at 40 live stores sending events in real-time would be
SQLite write contention. The fix is: set `DATABASE_URL=postgresql://...` in
`docker-compose.yml`, add a `db` service, done.
