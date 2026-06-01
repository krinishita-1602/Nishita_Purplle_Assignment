# Store Intelligence — Apex Retail Analytics

End-to-end pipeline: raw CCTV footage → real-time store analytics API.

---

## Quick Start (5 commands)

```bash
# 1. Clone and enter
git clone <your-repo-url> store-intelligence && cd store-intelligence

# 2. Place CCTV clips in videos/ (see videos/README.md for naming convention)
cp /path/to/your/clips/*.mp4 videos/

# 3. Start the API
docker compose up -d api

# 4. Run the detection pipeline against all clips
bash pipeline/run.sh --api-url http://localhost:8000

# 5. Check live metrics
curl http://localhost:8000/stores/STORE_BLR_002/metrics | python -m json.tool
```

API is live at **http://localhost:8000**  
Interactive docs at **http://localhost:8000/docs**

---

## Video Naming Convention

Files in `videos/` must follow:
```
<STORE_ID>__<CAMERA_ID>__<YYYYMMDD_HHMMSS>.mp4
```
Example:
```
STORE_BLR_002__CAM_ENTRY_01__20260303_100000.mp4
STORE_BLR_002__CAM_FLOOR_01__20260303_100000.mp4
STORE_BLR_002__CAM_BILLING_01__20260303_100000.mp4
```

---

## Running the Detection Pipeline

### Single clip
```bash
python pipeline/detect.py \
  --video      videos/STORE_BLR_002__CAM_ENTRY_01__20260303_100000.mp4 \
  --store-id   STORE_BLR_002 \
  --camera-id  CAM_ENTRY_01 \
  --start-time 2026-03-03T10:00:00Z \
  --layout     store_layout_sample.json \
  --output     data/events.jsonl \
  --api-url    http://localhost:8000 \
  --model-size m
```

### All clips (batch)
```bash
bash pipeline/run.sh --api-url http://localhost:8000 --model-size m
```

Model size options: `n` (fastest) | `s` | `m` (recommended) | `l` | `x` (most accurate)

---

## Loading POS Transactions

```bash
python - <<'PYEOF'
import csv, json, requests

with open("pos_transactions.csv") as f:
    rows = list(csv.DictReader(f))

txns = [{"transaction_id": r["transaction_id"], "store_id": r["store_id"],
         "timestamp": r["timestamp"], "basket_value_inr": float(r["basket_value_inr"])}
        for r in rows]

# Batch in 500s
for i in range(0, len(txns), 500):
    r = requests.post("http://localhost:8000/pos/ingest",
                      json={"transactions": txns[i:i+500]})
    print(f"Batch {i//500+1}: {r.status_code}")
PYEOF
```

---

## API Endpoints

| Method | Path | Description |
|--------|------|-------------|
| `POST` | `/events/ingest` | Ingest up to 500 events (idempotent) |
| `GET`  | `/stores/{id}/metrics` | Unique visitors, conversion rate, dwell, queue |
| `GET`  | `/stores/{id}/funnel` | Entry→Zone→Billing→Purchase funnel |
| `GET`  | `/stores/{id}/heatmap` | Zone visit frequency normalised 0–100 |
| `GET`  | `/stores/{id}/anomalies` | Active anomalies with severity + action |
| `GET`  | `/health` | Service + per-store feed status |

All endpoints accept `?window_hours=N` (default 24, max 168).

---

## Live Dashboard

```bash
# Terminal dashboard (requires: pip install rich requests)
python dashboard/dashboard.py --api-url http://localhost:8000 --store-id STORE_BLR_002

# Refresh rate (default 5s)
python dashboard/dashboard.py --api-url http://localhost:8000 --refresh 3
```

---

## Running Tests

```bash
pip install -r requirements.api.txt
pytest tests/ -v --cov=app --cov-report=term-missing
```

Expected coverage: >70% across `app/`.

---

## Project Structure

```
store-intelligence/
├── videos/                  ← 📹 Place CCTV clips here
├── data/                    ← Output events.jsonl + SQLite DB
├── pipeline/
│   ├── detect.py            ← Main detection script (YOLOv8 + ByteTrack)
│   ├── tracker.py           ← Re-ID + session management
│   ├── emit.py              ← Event schema builder + emitter
│   ├── staff_detector.py    ← HSV uniform colour detection
│   ├── zone_mapper.py       ← store_layout.json → zone lookup
│   └── run.sh               ← One-command batch processor
├── app/
│   ├── main.py              ← FastAPI app + middleware
│   ├── database.py          ← SQLAlchemy + SQLite/PostgreSQL
│   ├── models.py            ← Pydantic v2 schemas
│   ├── ingestion.py         ← POST /events/ingest
│   ├── metrics.py           ← GET /stores/{id}/metrics
│   ├── funnel.py            ← GET /stores/{id}/funnel
│   ├── anomalies.py         ← GET /stores/{id}/anomalies
│   └── health.py            ← GET /health
├── dashboard/
│   └── dashboard.py         ← Rich terminal dashboard
├── tests/
│   ├── conftest.py          ← Fixtures + event factory
│   ├── test_pipeline.py     ← Schema, idempotency, edge cases
│   ├── test_metrics.py      ← Conversion, dwell, funnel, heatmap
│   └── test_anomalies.py    ← Queue spike, dead zone, stale feed
├── docs/
│   ├── DESIGN.md            ← Architecture + AI-assisted decisions
│   └── CHOICES.md           ← Model, schema, API choices
├── store_layout_sample.json ← Zone definitions (edit for your store)
├── docker-compose.yml
├── Dockerfile.api
├── Dockerfile.pipeline
├── requirements.api.txt
├── requirements.pipeline.txt
└── README.md
```

---

## Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `DATABASE_URL` | `sqlite:////data/store_intelligence.db` | Switch to PostgreSQL: `postgresql://user:pass@db/store_intel` |

---

## Switching to PostgreSQL

```yaml
# docker-compose.yml
services:
  db:
    image: postgres:16-alpine
    environment:
      POSTGRES_DB: store_intel
      POSTGRES_USER: si
      POSTGRES_PASSWORD: si_pass
    volumes:
      - pgdata:/var/lib/postgresql/data

  api:
    environment:
      - DATABASE_URL=postgresql://si:si_pass@db/store_intel
    depends_on:
      - db

volumes:
  pgdata:
```
