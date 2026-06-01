"""
ZoneMapper: maps a (cx, cy) centroid + camera_id to a zone_id.

store_layout.json zone structure expected:
  zones[].cameras[].camera_id  → string
  zones[].cameras[].rect       → [x1, y1, x2, y2] in frame pixels
  zones[].zone_id              → string label

Also exposes entry-line config for entry cameras:
  zones[].cameras[].entry_line_y      → int (y-pixel of crossing line)
  zones[].cameras[].entry_direction   → "south" | "north"
"""
import logging
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


class ZoneMapper:
    def __init__(self, store_layout):
        # Per-camera: list of (zone_id, [x1,y1,x2,y2])
        self._zones: Dict[str, List[Tuple[str, List[int]]]] = {}
        # Entry camera config: camera_id → {entry_line_y, entry_direction}
        self._entry_cfg: Dict[str, dict] = {}
        self._load(store_layout)

    def _load(self, layout):
        stores = layout if isinstance(layout, list) else [layout]
        for store in stores:
            for zone in store.get("zones", []):
                zone_id = zone.get("zone_id", "UNKNOWN")
                for cam in zone.get("cameras", []):
                    cam_id = cam.get("camera_id")
                    if not cam_id:
                        continue
                    rect = cam.get("rect")
                    if rect:
                        self._zones.setdefault(cam_id, []).append((zone_id, rect))
                    # Entry line config
                    if "entry_line_y" in cam:
                        self._entry_cfg[cam_id] = {
                            "entry_line_y": cam["entry_line_y"],
                            "entry_direction": cam.get("entry_direction", "south"),
                        }
        logger.info(
            f"ZoneMapper loaded: {len(self._zones)} cameras, "
            f"{len(self._entry_cfg)} entry-line configs"
        )

    def get_zone(self, cx: int, cy: int, camera_id: str) -> Optional[str]:
        """Return zone_id for centroid, or None if outside all zones."""
        for zone_id, rect in self._zones.get(camera_id, []):
            x1, y1, x2, y2 = rect
            if x1 <= cx <= x2 and y1 <= cy <= y2:
                return zone_id
        return None

    def get_entry_config(self, camera_id: str) -> Optional[dict]:
        """Return entry-line config dict or None for non-entry cameras."""
        return self._entry_cfg.get(camera_id)

    def is_entry_camera(self, camera_id: str) -> bool:
        return camera_id in self._entry_cfg or "ENTRY" in camera_id.upper()
