# 📹 CCTV Video Clips

Place your raw CCTV video files here before running the pipeline.

## Expected naming convention
```
<store_id>__<camera_id>__<YYYYMMDD_HHMMSS>.mp4
```
Example:
```
STORE_BLR_002__CAM_ENTRY_01__20260303_100000.mp4
STORE_BLR_002__CAM_FLOOR_01__20260303_100000.mp4
STORE_BLR_002__CAM_BILLING_01__20260303_100000.mp4
```

## Camera ID conventions
| Camera Role         | ID Pattern         |
|---------------------|--------------------|
| Entry / Exit camera | CAM_ENTRY_XX       |
| Main floor camera   | CAM_FLOOR_XX       |
| Billing area camera | CAM_BILLING_XX     |

## Running the pipeline
From project root:
```bash
bash pipeline/run.sh
```
Or for a single clip:
```bash
python pipeline/detect.py \
  --video  videos/STORE_BLR_002__CAM_ENTRY_01__20260303_100000.mp4 \
  --store-id STORE_BLR_002 \
  --camera-id CAM_ENTRY_01 \
  --start-time 2026-03-03T10:00:00Z \
  --layout store_layout_sample.json \
  --output data/events.jsonl
```
Output events are written to `data/events.jsonl` and optionally POSTed
to the API if `--api-url http://localhost:8000` is passed.
