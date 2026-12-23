"""Frame annotation -- draw bounding boxes, arrows, highlights, labels."""

from __future__ import annotations

import logging
from pathlib import Path

import cv2
import numpy as np

logger = logging.getLogger("visulize.annotate")

COLORS = {
    "red": (0, 0, 255),
    "green": (0, 255, 0),
    "blue": (255, 0, 0),
    "yellow": (0, 255, 255),
    "cyan": (255, 255, 0),
    "magenta": (255, 0, 255),
    "white": (255, 255, 255),
}


def _parse_color(color):
    if isinstance(color, str):
        return COLORS.get(color.lower(), (0, 0, 255))
    if isinstance(color, (list, tuple)) and len(color) == 3:
        return tuple(int(c) for c in color)
    return (0, 0, 255)


def _is_normalized(value: float) -> bool:
    """Return True if coordinate appears to be in 0.0-1.0 normalized range."""
    return isinstance(value, float) and 0.0 <= value <= 1.0


def _all_normalized(values) -> bool:
    """Fractions of the frame: all numbers in 0-1 and at least one float (x=0, y=0.4 counts)."""
    nums = [v for v in values if isinstance(v, (int, float)) and not isinstance(v, bool)]
    return (len(nums) == len(values) and any(_is_normalized(v) for v in nums)
            and all(0 <= v <= 1 for v in nums))


def _px(value, default: int = 0) -> int:
    """A pixel coordinate cv2 accepts: rounded int, or *default* when not a number."""
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return default


def normalize_annotations(
    annotations: list[dict], width: int, height: int
) -> list[dict]:
    """Convert normalized (0.0-1.0) annotation coords to pixel coords.

    If coordinates are already > 1.0, they are assumed to be pixel values
    and passed through unchanged (backward compatibility).
    """
    result = []
    for ann in annotations:
        out = dict(ann)
        ann_type = ann.get("type", "box")
        if ann_type in ("box", "highlight"):
            x, y, w, h = ann.get("x", 0), ann.get("y", 0), ann.get("w", 0), ann.get("h", 0)
            if _all_normalized((x, y, w, h)):
                out["x"] = int(x * width)
                out["y"] = int(y * height)
                out["w"] = int(w * width)
                out["h"] = int(h * height)
        elif ann_type == "arrow":
            x1, y1 = ann.get("x1", 0), ann.get("y1", 0)
            x2, y2 = ann.get("x2", 0), ann.get("y2", 0)
            if _all_normalized((x1, y1, x2, y2)):
                out["x1"] = int(x1 * width)
                out["y1"] = int(y1 * height)
                out["x2"] = int(x2 * width)
                out["y2"] = int(y2 * height)
        result.append(out)
    return result


def draw_annotations(frame_path, annotations, output_path=None):
    frame_path = Path(frame_path)
    if output_path is None:
        output_path = frame_path.parent / f"{frame_path.stem}_annotated{frame_path.suffix}"
    img = cv2.imread(str(frame_path))
    if img is None:
        raise FileNotFoundError(f"Cannot read image: {frame_path}")
    overlay = img.copy()
    for ann in annotations:
        color = _parse_color(ann.get("color", "red"))
        ann_type = ann.get("type", "box")
        if ann_type == "box":
            x, y, w, h = (_px(ann.get(k), d) for k, d in (("x", 0), ("y", 0), ("w", 50), ("h", 50)))
            cv2.rectangle(img, (x, y), (x + w, y + h), color, 2)
            if "label" in ann:
                cv2.putText(img, str(ann["label"]), (x, y - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.6, color, 2)
        elif ann_type == "arrow":
            x1, y1 = _px(ann.get("x1"), 0), _px(ann.get("y1"), 0)
            x2, y2 = _px(ann.get("x2"), 50), _px(ann.get("y2"), 50)
            cv2.arrowedLine(img, (x1, y1), (x2, y2), color, 2)
            if "label" in ann:
                mx, my = (x1 + x2) // 2, (y1 + y2) // 2
                cv2.putText(img, str(ann["label"]), (mx, my - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 2)
        elif ann_type == "highlight":
            x, y, w, h = (_px(ann.get(k), d) for k, d in (("x", 0), ("y", 0), ("w", 50), ("h", 50)))
            alpha = ann.get("alpha", 0.3)
            cv2.rectangle(overlay, (x, y), (x + w, y + h), color, -1)
            img = cv2.addWeighted(overlay, alpha, img, 1 - alpha, 0)
            overlay = img.copy()
    cv2.imwrite(str(output_path), img)
    return Path(output_path)
