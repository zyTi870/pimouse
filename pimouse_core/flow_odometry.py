import math
from dataclasses import dataclass
from typing import Optional

import cv2
import numpy as np


@dataclass
class FlowResult:
    dx_pix: float
    dy_pix: float
    dtheta_rad: float
    n_tracked: int
    n_inliers: int
    quality: float


class FlowOdometry:
    def __init__(
        self,
        max_corners: int = 300,
        quality_level: float = 0.01,
        min_distance: int = 7,
        block_size: int = 7,
        win_size: int = 21,
        max_level: int = 3,
        ransac_reproj_threshold: float = 3.0,
        min_inliers: int = 12,
        reinit_below: int = 60,
    ):
        self._max_corners = int(max_corners)
        self._quality_level = float(quality_level)
        self._min_distance = int(min_distance)
        self._block_size = int(block_size)
        self._win_size = (int(win_size), int(win_size))
        self._max_level = int(max_level)
        self._ransac_reproj_threshold = float(ransac_reproj_threshold)
        self._min_inliers = int(min_inliers)
        self._reinit_below = int(reinit_below)

        self._prev_gray = None
        self._prev_pts = None

    def reset(self):
        self._prev_gray = None
        self._prev_pts = None

    def _detect(self, gray: np.ndarray) -> Optional[np.ndarray]:
        pts = cv2.goodFeaturesToTrack(
            gray,
            maxCorners=self._max_corners,
            qualityLevel=self._quality_level,
            minDistance=self._min_distance,
            blockSize=self._block_size,
            useHarrisDetector=False,
        )
        if pts is None or len(pts) == 0:
            return None
        return pts.astype(np.float32)

    def update(self, gray: np.ndarray) -> Optional[FlowResult]:
        if self._prev_gray is None:
            self._prev_gray = gray
            self._prev_pts = self._detect(gray)
            return None

        if self._prev_pts is None or len(self._prev_pts) < self._reinit_below:
            self._prev_pts = self._detect(self._prev_gray)
            if self._prev_pts is None:
                self._prev_gray = gray
                return None

        next_pts, status, err = cv2.calcOpticalFlowPyrLK(
            self._prev_gray,
            gray,
            self._prev_pts,
            None,
            winSize=self._win_size,
            maxLevel=self._max_level,
            criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 30, 0.01),
        )
        if next_pts is None or status is None:
            self._prev_gray = gray
            self._prev_pts = self._detect(gray)
            return None

        status = status.reshape(-1).astype(bool)
        p0 = self._prev_pts.reshape(-1, 2)[status]
        p1 = next_pts.reshape(-1, 2)[status]
        n_tracked = int(p0.shape[0])
        if n_tracked < 8:
            self._prev_gray = gray
            self._prev_pts = self._detect(gray)
            return None

        M, inliers = cv2.estimateAffinePartial2D(
            p0,
            p1,
            method=cv2.RANSAC,
            ransacReprojThreshold=self._ransac_reproj_threshold,
            maxIters=2000,
            confidence=0.99,
            refineIters=10,
        )

        if inliers is None:
            inliers_mask = np.ones((n_tracked,), dtype=bool)
        else:
            inliers_mask = inliers.reshape(-1).astype(bool)

        n_inliers = int(np.count_nonzero(inliers_mask))
        quality = float(n_inliers) / float(max(1, n_tracked))

        if M is None or n_inliers < self._min_inliers:
            disp = p1 - p0
            dx = float(np.median(disp[:, 0]))
            dy = float(np.median(disp[:, 1]))
            dtheta = 0.0
        else:
            dx = float(M[0, 2])
            dy = float(M[1, 2])
            a = float(M[0, 0])
            b = float(M[0, 1])
            dtheta = math.atan2(b, a)

        self._prev_gray = gray
        self._prev_pts = p1.reshape(-1, 1, 2).astype(np.float32)
        if self._prev_pts is not None and len(self._prev_pts) > self._max_corners:
            self._prev_pts = self._prev_pts[: self._max_corners]

        return FlowResult(
            dx_pix=dx,
            dy_pix=dy,
            dtheta_rad=dtheta,
            n_tracked=n_tracked,
            n_inliers=n_inliers,
            quality=quality,
        )

