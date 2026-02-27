"""Edge-density heuristic for deciding whether to pre-split frames."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np


def edge_density(frame_path: str | Path) -> float:
    """Compute the fraction of edge pixels in a frame using Canny.

    Returns 0.0 for unreadable/missing images.
    """
    frame_path = Path(frame_path)
    img = cv2.imread(str(frame_path), cv2.IMREAD_GRAYSCALE)
    if img is None:
        return 0.0

    edges = cv2.Canny(img, 50, 150)
    return float(np.count_nonzero(edges)) / edges.size


def should_presplit(frame_path: str | Path, threshold: float = 0.08) -> bool:
    """Return True if the frame is dense enough to benefit from grid splitting."""
    return edge_density(frame_path) > threshold
