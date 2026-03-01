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
        Destination file.  Defaults to ``variants/{stem}_crop_{counter}{suffix}``
        inside a ``variants/`` subdirectory of the source frame's directory.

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
        variants_dir = frame_path.parent / "variants"
        variants_dir.mkdir(parents=True, exist_ok=True)
        output_path = (
            variants_dir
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
        Directory for tile files.  Defaults to a ``variants/`` subdirectory
        of the source frame's directory.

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
        output_dir = frame_path.parent / "variants"
        output_dir.mkdir(parents=True, exist_ok=True)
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


def numbered_callouts(
    frame_path: str | Path,
    points: list[dict],
    output_path: str | Path | None = None,
    radius: int = 18,
    color: tuple[int, int, int] = (0, 200, 255),
) -> Path:
    """Draw numbered circles at each point with labels.

    Each point: ``{"x": int, "y": int, "label": str}``.
    Numbers are drawn inside circles on the image.
    Returns the output path.
    """
    frame_path = Path(frame_path)
    img = cv2.imread(str(frame_path))
    if img is None:
        raise FileNotFoundError(f"Cannot read image: {frame_path}")

    for i, pt in enumerate(points):
        cx, cy = int(pt["x"]), int(pt["y"])
        num = str(i + 1)
        cv2.circle(img, (cx, cy), radius, color, -1)
        cv2.circle(img, (cx, cy), radius, (0, 0, 0), 2)
        (tw, th), _ = cv2.getTextSize(num, cv2.FONT_HERSHEY_SIMPLEX, 0.6, 2)
        cv2.putText(
            img, num, (cx - tw // 2, cy + th // 2),
            cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 0), 2,
        )
        label = pt.get("label", "")
        if label:
            cv2.putText(
                img, label, (cx + radius + 5, cy + 5),
                cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 1,
            )

    if output_path is None:
        variants_dir = frame_path.parent / "variants"
        variants_dir.mkdir(parents=True, exist_ok=True)
        output_path = variants_dir / f"{frame_path.stem}_callouts{frame_path.suffix}"
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(output_path), img)
    logger.debug("numbered_callouts %s -> %s (%d pts)", frame_path.name, output_path.name, len(points))
    return output_path


def composite(
    frame_path: str | Path,
    operations: list[dict],
    output_path: str | Path | None = None,
) -> Path:
    """Apply a chain of operations to a frame in sequence.

    Each operation: ``{"type": "crop|annotate|numbered_callout", ...params}``.
    The output of each step feeds into the next.
    Returns the final output path.
    """
    import shutil

    frame_path = Path(frame_path)
    if not frame_path.exists():
        raise FileNotFoundError(f"Cannot read image: {frame_path}")

    current = frame_path
    tmp_dir = frame_path.parent / "_composite_tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)

    for i, op in enumerate(operations):
        op_type = op.get("type", "")
        tmp_out = tmp_dir / f"step_{i}{frame_path.suffix}"

        if op_type == "crop":
            current = crop(
                current, x=op["x"], y=op["y"], w=op["w"], h=op["h"],
                output_path=tmp_out,
            )
        elif op_type == "annotate":
            from visulize.pipeline.annotate import draw_annotations
            current = draw_annotations(
                current, op.get("annotations", []), output_path=tmp_out,
            )
        elif op_type == "numbered_callout":
            current = numbered_callouts(
                current, points=op.get("points", []), output_path=tmp_out,
            )
        else:
            shutil.rmtree(str(tmp_dir), ignore_errors=True)
            raise ValueError(f"Unknown operation type: {op_type!r}")

    if output_path is None:
        variants_dir = frame_path.parent / "variants"
        variants_dir.mkdir(parents=True, exist_ok=True)
        output_path = variants_dir / f"{frame_path.stem}_composite{frame_path.suffix}"
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    shutil.copy2(str(current), str(output_path))
    shutil.rmtree(str(tmp_dir), ignore_errors=True)

    logger.debug("composite %s -> %s (%d ops)", frame_path.name, output_path.name, len(operations))
    return output_path
