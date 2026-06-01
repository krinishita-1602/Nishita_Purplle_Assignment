"""
Staff detection via HSV colour-range matching on the upper body crop.

Logic:
  - Convert upper-60% of bounding-box crop to HSV.
  - Check coverage of each defined uniform colour profile.
  - If any profile covers ≥ THRESHOLD fraction of pixels → is_staff = True.

Calibration:
  - Edit UNIFORM_PROFILES below to match the actual store uniform colours.
  - Lower COVERAGE_THRESHOLD if uniforms are partially obscured.
  - Run `python staff_detector.py --calibrate <image>` to preview masks.
"""
import sys
import logging
import numpy as np
import cv2
from typing import List, Tuple

logger = logging.getLogger(__name__)

# (name, hsv_lower, hsv_upper)
UNIFORM_PROFILES: List[Tuple[str, np.ndarray, np.ndarray]] = [
    ("dark_navy",  np.array([100, 50,  20]),  np.array([130, 255, 100])),
    ("black",      np.array([0,   0,   0]),   np.array([180, 60,  60])),
    ("red_lo",     np.array([0,   120, 80]),  np.array([10,  255, 255])),
    ("red_hi",     np.array([170, 120, 80]),  np.array([180, 255, 255])),
    ("royal_blue", np.array([100, 80,  80]),  np.array([130, 255, 255])),
    ("white",      np.array([0,   0,   200]), np.array([180, 30,  255])),
]

COVERAGE_THRESHOLD = 0.35   # 35 % of upper body pixels must match


class StaffDetector:
    def __init__(self, profiles=None, threshold: float = COVERAGE_THRESHOLD):
        self.profiles = profiles or UNIFORM_PROFILES
        self.threshold = threshold

    def is_staff(self, crop: np.ndarray) -> bool:
        """Return True if crop appears to be a staff member."""
        if crop is None or crop.size == 0:
            return False
        h = crop.shape[0]
        upper = crop[: int(h * 0.60)]
        if upper.size == 0:
            upper = crop
        try:
            hsv = cv2.cvtColor(upper, cv2.COLOR_BGR2HSV)
        except cv2.error:
            return False
        total = hsv.shape[0] * hsv.shape[1]
        if total == 0:
            return False
        for name, lo, hi in self.profiles:
            mask = cv2.inRange(hsv, lo, hi)
            coverage = float(np.sum(mask > 0)) / total
            if coverage >= self.threshold:
                logger.debug(f"Staff detected via profile '{name}' ({coverage:.2f})")
                return True
        return False


# ------------------------------------------------------------------
# Quick calibration helper
# ------------------------------------------------------------------
if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Staff detector calibration")
    parser.add_argument("--calibrate", metavar="IMAGE", help="Show HSV masks for an image")
    args = parser.parse_args()

    if args.calibrate:
        img = cv2.imread(args.calibrate)
        if img is None:
            print(f"Cannot read: {args.calibrate}")
            sys.exit(1)
        h = img.shape[0]
        upper = img[: int(h * 0.6)]
        hsv = cv2.cvtColor(upper, cv2.COLOR_BGR2HSV)
        total = hsv.shape[0] * hsv.shape[1]
        for name, lo, hi in UNIFORM_PROFILES:
            mask = cv2.inRange(hsv, lo, hi)
            cov = np.sum(mask > 0) / total
            print(f"  {name:<12} coverage = {cov:.3f}  ({'STAFF ✓' if cov >= COVERAGE_THRESHOLD else 'no'})")
            cv2.imshow(name, mask)
        cv2.waitKey(0)
        cv2.destroyAllWindows()
