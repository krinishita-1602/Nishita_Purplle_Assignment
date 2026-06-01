#!/usr/bin/env bash
# =============================================================================
#  run.sh — Process all CCTV clips in ../videos/ and feed events to the API
#
#  Usage:
#    bash pipeline/run.sh [--api-url http://localhost:8000] [--model-size m]
#
#  Clip naming convention (must match):
#    <STORE_ID>__<CAMERA_ID>__<YYYYMMDD_HHMMSS>.mp4
#    e.g. STORE_BLR_002__CAM_ENTRY_01__20260303_100000.mp4
#
#  Output: data/events.jsonl  (appended per clip)
# =============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(dirname "$SCRIPT_DIR")"

VIDEO_DIR="${ROOT_DIR}/videos"
LAYOUT="${ROOT_DIR}/store_layout_sample.json"
OUTPUT="${ROOT_DIR}/data/events.jsonl"
API_URL=""
MODEL_SIZE="m"

# Parse optional flags
while [[ $# -gt 0 ]]; do
  case "$1" in
    --api-url)   API_URL="$2";    shift 2 ;;
    --model-size) MODEL_SIZE="$2"; shift 2 ;;
    *) echo "Unknown arg: $1"; exit 1 ;;
  esac
done

mkdir -p "$(dirname "$OUTPUT")"
> "$OUTPUT"   # clear previous run

echo "=== Store Intelligence Pipeline ==="
echo "Videos : $VIDEO_DIR"
echo "Layout : $LAYOUT"
echo "Output : $OUTPUT"
echo "API    : ${API_URL:-disabled}"
echo "Model  : yolov8${MODEL_SIZE}.pt"
echo ""

# Activate venv if present
if [[ -f "${ROOT_DIR}/.venv/bin/activate" ]]; then
  source "${ROOT_DIR}/.venv/bin/activate"
fi

CLIP_COUNT=0
for VIDEO in "${VIDEO_DIR}"/*.mp4 "${VIDEO_DIR}"/*.MP4 "${VIDEO_DIR}"/*.avi 2>/dev/null; do
  [[ -f "$VIDEO" ]] || continue

  BASENAME=$(basename "$VIDEO")
  # Expected: STORE_BLR_002__CAM_ENTRY_01__20260303_100000.mp4
  IFS='__' read -ra PARTS <<< "${BASENAME%.*}"

  if [[ ${#PARTS[@]} -lt 3 ]]; then
    echo "⚠  Skipping $BASENAME (unexpected name format — expected STORE__CAM__DATETIME)"
    continue
  fi

  STORE_ID="${PARTS[0]}"
  CAMERA_ID="${PARTS[1]}"
  DATETIME_PART="${PARTS[2]}"   # 20260303_100000

  # Convert YYYYMMDD_HHMMSS → ISO-8601 UTC
  START_TIME="${DATETIME_PART:0:4}-${DATETIME_PART:4:2}-${DATETIME_PART:6:2}T${DATETIME_PART:9:2}:${DATETIME_PART:11:2}:${DATETIME_PART:13:2}Z"

  echo "► Processing: $BASENAME"
  echo "  store=$STORE_ID  cam=$CAMERA_ID  start=$START_TIME"

  API_ARG=""
  [[ -n "$API_URL" ]] && API_ARG="--api-url $API_URL"

  python "${SCRIPT_DIR}/detect.py" \
    --video      "$VIDEO" \
    --store-id   "$STORE_ID" \
    --camera-id  "$CAMERA_ID" \
    --start-time "$START_TIME" \
    --layout     "$LAYOUT" \
    --output     "$OUTPUT" \
    --model-size "$MODEL_SIZE" \
    $API_ARG

  CLIP_COUNT=$((CLIP_COUNT + 1))
  echo ""
done

TOTAL_EVENTS=$(wc -l < "$OUTPUT" 2>/dev/null || echo 0)
echo "=== Done ==="
echo "Clips processed : $CLIP_COUNT"
echo "Total events    : $TOTAL_EVENTS"
echo "Output file     : $OUTPUT"

# If API URL set and events exist, do a final bulk ingest
if [[ -n "$API_URL" && "$TOTAL_EVENTS" -gt 0 ]]; then
  echo ""
  echo "Sending final bulk ingest to $API_URL …"
  python - <<PYEOF
import json, requests, sys

with open("${OUTPUT}") as f:
    events = [json.loads(l) for l in f if l.strip()]

BATCH = 500
for i in range(0, len(events), BATCH):
    batch = events[i:i+BATCH]
    r = requests.post("${API_URL}/events/ingest", json={"events": batch}, timeout=30)
    print(f"  Batch {i//BATCH+1}: HTTP {r.status_code}  ({len(batch)} events)")
PYEOF
fi
