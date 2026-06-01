# DESIGN.md — Store Intelligence System Architecture

## Overview

This system converts raw CCTV footage into a queryable, real-time retail analytics API.
It is built as two independently deployable components connected by a structured event stream:

```
CCTV Clips  →  Detection Pipeline  →  events.jsonl / POST /events/ingest  →  Intelligence API  →  Dashboard
```

---

## Component 1: Detection Pipeline (`pipeline/`)

### Detection
YOLOv8m is used for person detection, run via the `ultralytics` library with ByteTrack
multi-object tracking enabled (`tracker="bytetrack.yaml"`). Every third frame is processed
(effective ~5 fps from a 15 fps source) to balance latency against accuracy.

Only class `0` (person) detections are passed downstream. Confidence threshold is 0.35 —
chosen empirically to handle partial occlusion cases while suppressing most false positives
from display fixtures and reflections.

### Tracking + Re-ID
ByteTrack assigns stable `track_id` values across frames within a clip. For cross-clip
and re-entry identity, a lightweight Re-ID is applied: a 96-dimensional HSV colour
histogram of each person's upper-body crop. Cosine similarity ≥ 0.82 against recently
closed sessions within a 5-minute window triggers a `REENTRY` event rather than a new
`ENTRY`.

This approach is intentionally lightweight — deep Re-ID models (e.g., OSNet via torchreid)
would improve accuracy but add 200–400 MB of model weight and GPU dependency. The
histogram approach works well for consistent indoor lighting and is explainable.

### Entry / Exit Logic
A virtual horizontal line (`entry_line_y` from `store_layout.json`) divides each entry
camera frame. Line-crossing direction determines whether an event is `ENTRY` or `EXIT`.
Floor and billing cameras do **not** emit `ENTRY`/`EXIT` to prevent double-counting from
overlapping fields of view.

### Staff Detection
Upper-body HSV colour range matching against configurable uniform profiles. Coverage
threshold is 35% of the upper-body crop. All events carry an `is_staff` flag; the API
filters these out of customer metrics at query time (not at ingest time), preserving the
raw data for operational analysis.

### Zone Mapping
Zone coordinates from `store_layout.json` are indexed per camera. Bounding-box centroid
point-in-rectangle lookup runs in O(Z) per detection where Z is the number of zones per
camera (typically 2–5).

---

## Component 2: Intelligence API (`app/`)

### Storage
SQLite (default) with WAL mode enabled for concurrent reads. The schema stores one row
per event with full denormalisation — no separate session table. Session semantics are
reconstructed at query time via SQL aggregation over `visitor_id`.

PostgreSQL can be substituted via the `DATABASE_URL` environment variable with zero code
changes (SQLAlchemy abstraction).

### Idempotency
`INSERT OR IGNORE` on `event_id` (primary key). Calling `POST /events/ingest` twice with
the same payload is safe — the second call returns `duplicate` count without writing.

### Conversion Rate Computation
A visitor is "converted" if their `visitor_id` appears in a billing-zone event within 5
minutes before a POS transaction timestamp in the same store. There is no customer_id in
POS data, so time-window correlation is the only link. This is the industry-standard
approach for offline retail analytics.

### Metrics are Always Real-Time
All metric endpoints run live SQL queries against the events table. There is no caching
layer. For the challenge dataset (5 stores, ~20 min clips), query latency is <50 ms on
SQLite. At 40 stores with millions of events, a materialized view or Redis cache on a
1-minute TTL would be the first scaling intervention.

### Graceful Degradation
Every endpoint checks `check_db_health()` before querying and returns HTTP 503 with a
structured JSON body if the database is unavailable. No raw stack traces are ever
returned to the client.

---

## AI-Assisted Decisions

### 1. Re-ID Strategy Selection
I asked Claude to compare four Re-ID approaches (deep OSNet, colour histogram, pose
keypoints, bounding-box trajectory) for this challenge's constraints (no labelled
re-ID dataset, CPU-friendly, anonymised footage). Claude suggested the histogram
approach as the best fit given the constraints. I agreed, but I added the cosine
similarity threshold tuning (0.82) based on manual testing against the sample events —
Claude's initial suggestion of 0.75 produced too many false re-entries in crowd scenarios.

### 2. POS Correlation Window
Claude suggested a 2-minute POS correlation window. I overrode this to 5 minutes after
reasoning about typical Indian retail checkout queues — a customer might spend 3-4 minutes
waiting before the transaction registers. The 5-minute window matches the problem
statement's own specification.

### 3. Database Choice
Claude suggested PostgreSQL for production-readiness signalling. I chose SQLite with WAL
mode because (a) the problem explicitly says "SQLite is fine", (b) it eliminates a Docker
service dependency making `docker compose up` faster, and (c) the DATABASE_URL env var
makes PostgreSQL a one-line switch without any code change. This is the right trade-off
for a challenge submission.
