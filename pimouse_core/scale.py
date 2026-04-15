import math
from dataclasses import dataclass
from typing import Optional

import cv2
import numpy as np


@dataclass
class ScaleEstimate:
    meters_per_pixel_x: float
    meters_per_pixel_y: float
    method: str
    confidence: float


def _median_grid_spacing_from_hough(rhos: np.ndarray) -> Optional[float]:
    if rhos.size < 6:
        return None
    rhos = np.sort(np.abs(rhos.astype(np.float32)))
    diffs = np.diff(rhos)
    diffs = diffs[(diffs > 6.0) & (diffs < 200.0)]
    if diffs.size < 4:
        return None
    return float(np.median(diffs))


def estimate_grid_scale(
    gray: np.ndarray,
    grid_size_m: float = 0.5,
    canny1: int = 60,
    canny2: int = 160,
) -> Optional[ScaleEstimate]:
    h, w = gray.shape[:2]
    blur = cv2.GaussianBlur(gray, (5, 5), 0)
    edges = cv2.Canny(blur, canny1, canny2, apertureSize=3, L2gradient=True)

    lines = cv2.HoughLines(edges, 1.0, np.pi / 180.0, threshold=max(120, min(h, w) // 3))
    if lines is None or len(lines) < 8:
        return None

    lines = lines.reshape(-1, 2)
    rhos = lines[:, 0]
    thetas = lines[:, 1]

    vert = np.abs(np.cos(thetas)) < 0.35
    hori = np.abs(np.sin(thetas)) < 0.35

    rho_v = rhos[vert]
    rho_h = rhos[hori]

    spacing_v = _median_grid_spacing_from_hough(rho_v)
    spacing_h = _median_grid_spacing_from_hough(rho_h)

    if spacing_v is None and spacing_h is None:
        return None

    conf = 0.5
    if spacing_v is not None and spacing_h is not None:
        ratio = max(spacing_v, spacing_h) / max(1e-6, min(spacing_v, spacing_h))
        conf = float(np.clip(1.0 - (ratio - 1.0) * 0.8, 0.2, 0.95))

    mpp_x = float(grid_size_m / spacing_v) if spacing_v is not None else float(grid_size_m / spacing_h)
    mpp_y = float(grid_size_m / spacing_h) if spacing_h is not None else float(grid_size_m / spacing_v)

    if not (math.isfinite(mpp_x) and math.isfinite(mpp_y)):
        return None

    mpp_x = float(np.clip(mpp_x, 1e-5, 1.0))
    mpp_y = float(np.clip(mpp_y, 1e-5, 1.0))

    return ScaleEstimate(
        meters_per_pixel_x=mpp_x,
        meters_per_pixel_y=mpp_y,
        method="hough_grid",
        confidence=conf,
    )

