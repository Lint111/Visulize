"""FFmpeg keyframe extraction."""

from __future__ import annotations

import subprocess
import logging
from pathlib import Path

from PIL import Image
from visulize.process_registry import tracked_subprocess

logger = logging.getLogger("visulize.extract")


def _average_hash(img: Image.Image, hash_size: int = 8) -> int:
    """Compute average hash of an image. Returns a 64-bit integer."""
    resized = img.convert("L").resize((hash_size, hash_size), Image.LANCZOS)
    pixels = list(
        resized.get_flattened_data()
        if hasattr(resized, "get_flattened_data")
        else resized.getdata()
    )
    avg = sum(pixels) / len(pixels)
    bits = 0
    for i, px in enumerate(pixels):
        if px >= avg:
            bits |= 1 << i
    return bits


def _hamming_distance(h1: int, h2: int) -> int:
    """Count differing bits between two hashes."""
    return bin(h1 ^ h2).count("1")


def deduplicate_frames(
    frames: list[dict], threshold: int = 5
) -> list[dict]:
    """Find near-duplicate consecutive frames.

    Returns a list of dicts with {"index": i, "timestamp": t} for each
    frame that should be replaced. The caller is responsible for
    extracting a replacement frame at a different timestamp.
    """
    if len(frames) < 2:
        return []

    hashes = []
    for f in frames:
        try:
            with Image.open(f["path"]) as img:
                hashes.append(_average_hash(img))
        except Exception:
            hashes.append(None)

    duplicates = []
    for i in range(1, len(hashes)):
        if hashes[i] is None or hashes[i - 1] is None:
            continue
        if _hamming_distance(hashes[i], hashes[i - 1]) < threshold:
            duplicates.append({"index": i, "timestamp": frames[i]["timestamp"]})

    return duplicates


def _quality_to_qscale(frame_quality: int) -> int:
    """Convert JPEG quality (0-100) to ffmpeg qscale (1-31).

    Higher quality values produce lower qscale values (better quality).
    """
    return max(1, min(31, int(31 - (frame_quality / 100) * 30)))


def _grab_frame(video_path, timestamp, source_offset, out_path, qscale) -> bool:
    """Write the frame at source time ``timestamp`` to ``out_path``.

    ``video_path`` starts at ``source_offset`` seconds of the source video
    (a downloaded chunk starts at its own zero), so ffmpeg seeks to
    ``timestamp - source_offset``. ffmpeg exits 0 without writing anything
    when the seek lands past the end of the file, so success means the
    file exists and is non-empty, not a zero exit code.
    """
    seek = max(0.0, timestamp - source_offset)
    out_path.unlink(missing_ok=True)
    try:
        tracked_subprocess(
            ["ffmpeg", "-y", "-ss", f"{seek:.3f}", "-i", str(video_path),
             "-frames:v", "1", "-q:v", str(qscale), str(out_path)],
            capture_output=True, check=True, timeout=300,
        )
    except subprocess.TimeoutExpired:
        logger.error("ffmpeg frame extraction timed out after 300s at %.1fs for %s", timestamp, video_path)
        raise RuntimeError(f"Frame extraction timed out after 300s at {timestamp:.1f}s: {video_path}")
    return out_path.exists() and out_path.stat().st_size > 0


def extract_keyframes(video_path, section, output_dir, max_frames=10, frame_quality=85,
                      source_offset=0.0):
    """Extract up to ``max_frames`` evenly spaced frames of ``section``.

    ``section["start"]``/``["end"]`` and the returned timestamps are times in
    the source video. ``source_offset`` is the source time at which
    ``video_path`` begins: 0 for the full video, the chunk start for a
    downloaded chunk. Frames ffmpeg could not write are left out.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    start = section["start"]
    end = section["end"]
    duration = end - start
    interval = duration / (max_frames + 1)
    qscale = _quality_to_qscale(frame_quality)
    frames = []
    for i in range(max_frames):
        timestamp = start + interval * (i + 1)
        out_path = output_dir / f"frame_{i:03d}.png"
        if not _grab_frame(video_path, timestamp, source_offset, out_path, qscale):
            logger.warning("No frame written at %.1fs (offset %.1fs) from %s", timestamp, source_offset, video_path)
            continue
        frames.append({"path": str(out_path), "timestamp": round(timestamp, 2)})
        logger.info("Extracted frame %d at %.1fs -> %s", i, timestamp, out_path)

    if max_frames and not frames:
        logger.error("No frames extracted for %.1f-%.1fs from %s (offset %.1fs)", start, end, video_path, source_offset)

    # Deduplicate: replace near-identical consecutive frames
    dupes = deduplicate_frames(frames, threshold=5)
    for dupe in dupes:
        idx = dupe["index"]
        prev_ts = frames[idx - 1]["timestamp"]
        next_ts = frames[idx + 1]["timestamp"] if idx + 1 < len(frames) else end
        new_ts = (prev_ts + next_ts) / 2.0
        if abs(new_ts - frames[idx]["timestamp"]) > 0.5:
            out_path = Path(frames[idx]["path"])
            candidate = out_path.with_name(out_path.stem + "_replace" + out_path.suffix)
            if not _grab_frame(video_path, new_ts, source_offset, candidate, qscale):
                continue  # keep the duplicate rather than lose the frame
            candidate.replace(out_path)
            frames[idx] = {"path": str(out_path), "timestamp": round(new_ts, 2)}
            logger.info("Replaced duplicate frame %d at %.1fs -> %s", idx, new_ts, out_path)

    return frames
