"""
Main detection pipeline.

Usage:
  python detect.py \
    --video   videos/STORE_BLR_002__CAM_ENTRY_01__20260303_100000.mp4 \
    --store-id  STORE_BLR_002 \
    --camera-id CAM_ENTRY_01 \
    --start-time 2026-03-03T10:00:00Z \
    --layout  ../store_layout_sample.json \
    --output  ../data/events.jsonl \
    [--api-url http://localhost:8000] \
    [--model-size m]

Model size trade-off:
  n → fastest (edge GPU / CPU)   m → balanced ✓   l/x → highest accuracy
"""
import argparse
import json
import logging
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

import cv2
import numpy as np

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-7s  %(name)s  %(message)s",
)
logger = logging.getLogger("detect")

FRAME_SKIP = 3          # process every Nth frame → effective ~5 fps at 15 fps source
LOG_EVERY  = 300        # log progress every N processed frames


def _camera_type(camera_id: str) -> str:
    cid = camera_id.upper()
    if "ENTRY" in cid or "EXIT" in cid:
        return "entry"
    if "BILL" in cid:
        return "billing"
    return "floor"


class DetectionPipeline:
    def __init__(
        self,
        store_layout_path: str,
        output_path: str,
        api_url: Optional[str] = None,
        model_size: str = "m",
    ):
        # Lazy imports so the module is importable without GPU/ultralytics installed
        from ultralytics import YOLO
        from tracker import VisitorTracker
        from emit import EventEmitter
        from zone_mapper import ZoneMapper
        from staff_detector import StaffDetector

        model_name = f"yolov8{model_size}.pt"
        logger.info(f"Loading {model_name} …")
        self.model = YOLO(model_name)

        with open(store_layout_path, encoding="utf-8") as f:
            layout = json.load(f)

        self.zone_mapper   = ZoneMapper(layout)
        self.tracker       = VisitorTracker()
        self.staff_det     = StaffDetector()
        self.emitter       = EventEmitter(output_path, api_url)
        logger.info("Pipeline ready.")

    # ------------------------------------------------------------------
    def process_clip(
        self,
        video_path: str,
        store_id: str,
        camera_id: str,
        clip_start_time: str,
    ) -> None:
        cap = cv2.VideoCapture(video_path)
        if not cap.isOpened():
            raise RuntimeError(f"Cannot open video: {video_path}")

        fps          = cap.get(cv2.CAP_PROP_FPS) or 15.0
        total        = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        cam_type     = _camera_type(camera_id)
        start_dt     = datetime.fromisoformat(clip_start_time.replace("Z", "+00:00"))
        frame_idx    = 0
        proc_idx     = 0
        last_ts      = start_dt

        logger.info(
            f"► {Path(video_path).name}  store={store_id}  cam={camera_id}  "
            f"fps={fps:.1f}  frames={total}  cam_type={cam_type}"
        )

        while cap.isOpened():
            ret, frame = cap.read()
            if not ret:
                break

            frame_idx += 1
            if frame_idx % FRAME_SKIP != 0:
                continue

            frame_time = start_dt + timedelta(seconds=frame_idx / fps)
            last_ts    = frame_time
            proc_idx  += 1

            # ------ YOLO + ByteTrack --------------------------------
            results = self.model.track(
                frame,
                persist=True,
                classes=[0],          # person class only
                conf=0.35,
                iou=0.45,
                tracker="bytetrack.yaml",
                verbose=False,
            )

            boxes = results[0].boxes if (results and results[0].boxes is not None) else []

            for box in boxes:
                if box.id is None:
                    continue
                track_id = int(box.id.item())
                x1, y1, x2, y2 = box.xyxy[0].cpu().numpy().astype(int)
                conf_val = float(box.conf.item())

                crop = frame[y1:y2, x1:x2]
                if crop.size == 0:
                    continue

                is_staff = self.staff_det.is_staff(crop)

                events = self.tracker.update(
                    track_id=track_id,
                    bbox=(x1, y1, x2, y2),
                    frame=frame,
                    crop=crop,
                    frame_time=frame_time,
                    store_id=store_id,
                    camera_id=camera_id,
                    camera_type=cam_type,
                    is_staff=is_staff,
                    conf=conf_val,
                    zone_mapper=self.zone_mapper,
                )
                for e in events:
                    self.emitter.emit(e)

            # Timeout-based exit detection
            for e in self.tracker.check_exits(frame_time, store_id, camera_id):
                self.emitter.emit(e)

            if proc_idx % LOG_EVERY == 0:
                pct = frame_idx / total * 100 if total else 0
                logger.info(f"  {pct:5.1f}%  frames_proc={proc_idx}  events={self.emitter.total_emitted}")

        cap.release()

        # Flush any open sessions at clip end
        for e in self.tracker.flush_sessions(last_ts, store_id, camera_id):
            self.emitter.emit(e)

        self.emitter.flush()
        logger.info(
            f"✓ Done.  total_events={self.emitter.total_emitted}  output={self.emitter._file.name}"
        )


# ------------------------------------------------------------------
def main():
    p = argparse.ArgumentParser(description="Store Intelligence — Detection Pipeline")
    p.add_argument("--video",       required=True)
    p.add_argument("--store-id",    required=True)
    p.add_argument("--camera-id",   required=True)
    p.add_argument("--start-time",  required=True, help="ISO-8601 UTC  e.g. 2026-03-03T10:00:00Z")
    p.add_argument("--layout",      default="store_layout_sample.json")
    p.add_argument("--output",      default="data/events.jsonl")
    p.add_argument("--api-url",     default=None,  help="POST events to API if provided")
    p.add_argument("--model-size",  default="m",   choices=["n", "s", "m", "l", "x"])
    args = p.parse_args()

    pipeline = DetectionPipeline(
        store_layout_path=args.layout,
        output_path=args.output,
        api_url=args.api_url,
        model_size=args.model_size,
    )
    pipeline.process_clip(
        video_path=args.video,
        store_id=args.store_id,
        camera_id=args.camera_id,
        clip_start_time=args.start_time,
    )


if __name__ == "__main__":
    main()
