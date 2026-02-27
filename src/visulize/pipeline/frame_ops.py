"""Composable frame operations -- crop, grid-split, annotate, callouts.

Each function is a pure image operation: takes a frame path (+ params),
writes a new image, returns the output path.  No pipeline or storage
knowledge -- callers handle variant tracking.
"""

from __future__ import annotations

import logging
from pathlib import Path

import cv2

logger = logging.getLogger("visulize.frame_ops")

# Module-level counter for auto-naming cropped outputs.
_crop_counter = 0


def crop(
    frame_path: str | Path,
    x: int,
    y: int,
    w: int,
    h: int,
    output_path: str | Path | None = None,
) -> Path:
    """Crop a rectangular region from *frame_path*.

    Coordinates are clamped to image bounds so out-of-range values never
    cause a crash.  Returns the path to the written crop file.

    Parameters
    ----------
    frame_path : path-like
        Source image to crop.
    x, y : int
        Top-left corner of the crop rectangle (pixels).
    w, h : int
        Width and height of the crop rectangle (pixels).
    output_path : path-like, optional
        Destination file.  Defaults to ``{stem}_crop_{counter}{suffix}``
        in the same directory as the source frame.

    Raises
    ------
    FileNotFoundError
        If *frame_path* does not exist or cannot be read by OpenCV.
    """
    global _crop_counter

    frame_path = Path(frame_path)
    if not frame_path.exists():
        raise FileNotFoundError(f"Image not found: {frame_path}")

    img = cv2.imread(str(frame_path))
    if img is None:
        raise FileNotFoundError(f"Cannot read image: {frame_path}")

    img_h, img_w = img.shape[:2]

    # Clamp origin to image bounds.
    x = max(0, min(x, img_w - 1))
    y = max(0, min(y, img_h - 1))

    # Clamp width/height so the crop stays inside the image.
    w = max(1, min(w, img_w - x))
    h = max(1, min(h, img_h - y))

    cropped = img[y : y + h, x : x + w]

    if output_path is None:
        output_path = (
            frame_path.parent
            / f"{frame_path.stem}_crop_{_crop_counter}{frame_path.suffix}"
        )
        _crop_counter += 1
    else:
        output_path = Path(output_path)

    cv2.imwrite(str(output_path), cropped)
    logger.debug("crop %s -> %s (%dx%d)", frame_path.name, output_path.name, w, h)
    return output_path


def grid_split(
    frame_path: str | Path,
    rows: int,
    cols: int,
    output_dir: str | Path | None = None,
) -> list[dict]:
    """Split *frame_path* into a *rows* x *cols* grid of tiles.

    The last row and column absorb any remainder pixels when the image
    dimensions are not evenly divisible.

    Parameters
    ----------
    frame_path : path-like
        Source image to split.
    rows, cols : int
        Number of rows and columns in the grid.
    output_dir : path-like, optional
        Directory for tile files.  Defaults to the source frame's directory.

    Returns
    -------
    list[dict]
        Each dict has keys ``"path"`` (str), ``"row"`` (int), ``"col"`` (int).

    Raises
    ------
    FileNotFoundError
        If *frame_path* does not exist or cannot be read by OpenCV.
    """
    frame_path = Path(frame_path)
    if not frame_path.exists():
        raise FileNotFoundError(f"Image not found: {frame_path}")

    img = cv2.imread(str(frame_path))
    if img is None:
        raise FileNotFoundError(f"Cannot read image: {frame_path}")

    if output_dir is None:
        output_dir = frame_path.parent
    else:
        output_dir = Path(output_dir)

    img_h, img_w = img.shape[:2]
    base_h = img_h // rows
    base_w = img_w // cols

    tiles: list[dict] = []

    for r in range(rows):
        y_start = r * base_h
        # Last row absorbs remainder.
        y_end = img_h if r == rows - 1 else (r + 1) * base_h

        for c in range(cols):
            x_start = c * base_w
            # Last column absorbs remainder.
            x_end = img_w if c == cols - 1 else (c + 1) * base_w

            tile = img[y_start:y_end, x_start:x_end]
            tile_name = f"{frame_path.stem}_tile_{r}_{c}{frame_path.suffix}"
            tile_path = output_dir / tile_name
            cv2.imwrite(str(tile_path), tile)

            tiles.append(
                {
                    "path": str(tile_path),
                    "row": r,
                    "col": c,
                }
            )

    logger.debug(
        "grid_split %s -> %d tiles (%dx%d)",
        frame_path.name,
        len(tiles),
        rows,
        cols,
    )
    return tiles
