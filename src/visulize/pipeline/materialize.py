"""Materialize refined sub-sections on disk.

After refine_scenes splits a chunk into logical sub-sections, this module
creates physical directories, copies/hardlinks parent frames, extracts
additional frames from the video for timestamp gaps, and pre-splits dense
frames into tiles for downstream analysis.
"""

from __future__ import annotations

import logging
import os
import shutil
from pathlib import Path

from visulize.process_registry import tracked_subprocess

logger = logging.getLogger("visulize.materialize")


def materialize_subsection(
    job_dir: Path,
    chunk_index: int,
    sub_index: int,
    parent_frames: list[str],
    timestamp_range: list[float],
    video_path: Path | None = None,
) -> dict:
    """Create a physical sub-section directory with frames.

    Returns a dict with:
      - ``dir``: path to the sub-section directory
      - ``frame_paths``: list of frame paths in the new directory
      - ``tiles``: dict mapping frame path -> list of tile paths (for dense frames)
    """
    sub_dir = job_dir / "sections" / f"{chunk_index:03d}_{sub_index:02d}" / "keyframes"
    sub_dir.mkdir(parents=True, exist_ok=True)

    frame_paths: list[str] = []
    tiles: dict[str, list[str]] = {}

    # A. Copy/hardlink parent frames
    for i, src in enumerate(parent_frames):
        src_path = Path(src)
        if not src_path.exists():
            logger.warning("Parent frame missing, skipping: %s", src)
            continue
        dst = sub_dir / f"frame_{i:03d}{src_path.suffix}"
        _link_or_copy(src_path, dst)
        frame_paths.append(str(dst))

    # B. Extract additional frames from video when needed
    duration = (timestamp_range[1] - timestamp_range[0]) if len(timestamp_range) == 2 else 0
    needs_extraction = (len(frame_paths) == 0) or (duration > 30)
    if needs_extraction and video_path is not None and video_path.exists():
        offset = len(frame_paths)
        extracted = _extract_gap_frames(
            video_path, timestamp_range, sub_dir, offset=offset,
        )
        frame_paths.extend(extracted)

    # C. Pre-split dense frames
    for fp in list(frame_paths):
        tile_paths = _try_presplit(fp, sub_dir)
        if tile_paths:
            tiles[fp] = tile_paths

    return {
        "dir": str(sub_dir),
        "frame_paths": frame_paths,
        "tiles": tiles,
    }


def _link_or_copy(src: Path, dst: Path) -> None:
    """Hard-link src to dst, falling back to copy on cross-device or permission errors."""
    if dst.exists():
        return
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def _extract_gap_frames(
    video_path: Path,
    timestamp_range: list[float],
    output_dir: Path,
    offset: int = 0,
    max_frames: int = 3,
) -> list[str]:
    """Extract up to *max_frames* frames from the video at evenly-spaced timestamps."""
    if len(timestamp_range) < 2:
        return []

    start, end = timestamp_range[0], timestamp_range[1]
    duration = end - start
    if duration <= 0:
        return []

    # Space frames evenly across the duration
    n = min(max_frames, max(1, int(duration // 15)))
    extracted: list[str] = []

    for j in range(n):
        ts = start + (j + 0.5) * duration / n
        out_path = output_dir / f"frame_{offset + j:03d}.png"
        if out_path.exists():
            extracted.append(str(out_path))
            continue
        try:
            tracked_subprocess(
                [
                    "ffmpeg", "-ss", f"{ts:.2f}",
                    "-i", str(video_path),
                    "-frames:v", "1",
                    "-q:v", "2",
                    str(out_path),
                ],
                capture_output=True,
                timeout=15,
            )
            if out_path.exists():
                extracted.append(str(out_path))
            else:
                logger.warning("FFmpeg did not produce output at ts=%.2f", ts)
        except Exception as exc:
            logger.warning("Frame extraction failed at ts=%.2f: %s", ts, exc)

    return extracted


def _try_presplit(frame_path: str, sub_dir: Path) -> list[str]:
    """Pre-split a frame into 2x2 tiles if it exceeds the density threshold.

    Returns a list of tile paths, or an empty list if not dense enough.
    """
    try:
        from visulize.pipeline.density import should_presplit
        from visulize.pipeline.frame_ops import grid_split

        if not should_presplit(frame_path):
            return []

        variants_dir = sub_dir / "variants"
        variants_dir.mkdir(parents=True, exist_ok=True)
        tiles = grid_split(frame_path, rows=2, cols=2, output_dir=variants_dir)
        return [t["path"] for t in tiles]
    except Exception as exc:
        logger.warning("Pre-split failed for %s: %s", frame_path, exc)
        return []
