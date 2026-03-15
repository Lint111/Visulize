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


def extract_keyframes(video_path, section, output_dir, max_frames=10, frame_quality=85):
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
        try:
            tracked_subprocess(
                ["ffmpeg", "-y", "-ss", f"{timestamp:.3f}", "-i", str(video_path),
                 "-frames:v", "1", "-q:v", str(qscale), str(out_path)],
                capture_output=True, check=True, timeout=300,
            )
        except subprocess.TimeoutExpired:
            logger.error("ffmpeg frame extraction timed out after 300s at %.1fs for %s", timestamp, video_path)
            raise RuntimeError(f"Frame extraction timed out after 300s at {timestamp:.1f}s: {video_path}")
        frames.append({"path": str(out_path), "timestamp": round(timestamp, 2)})
        logger.info("Extracted frame %d at %.1fs -> %s", i, timestamp, out_path)

    # Deduplicate: replace near-identical consecutive frames
    dupes = deduplicate_frames(frames, threshold=5)
    for dupe in dupes:
        idx = dupe["index"]
        prev_ts = frames[idx - 1]["timestamp"]
        next_ts = frames[idx + 1]["timestamp"] if idx + 1 < len(frames) else end
        new_ts = (prev_ts + next_ts) / 2.0
        if abs(new_ts - frames[idx]["timestamp"]) > 0.5:
            out_path = output_dir / f"frame_{idx:03d}.png"
            try:
                tracked_subprocess(
                    ["ffmpeg", "-y", "-ss", f"{new_ts:.3f}", "-i", str(video_path),
                     "-frames:v", "1", "-q:v", str(qscale), str(out_path)],
                    capture_output=True, check=True, timeout=300,
                )
            except subprocess.TimeoutExpired:
                logger.error("ffmpeg frame replace timed out after 300s at %.1fs for %s", new_ts, video_path)
                raise RuntimeError(f"Frame replace timed out after 300s at {new_ts:.1f}s: {video_path}")
            frames[idx] = {"path": str(out_path), "timestamp": round(new_ts, 2)}
            logger.info("Replaced duplicate frame %d at %.1fs -> %s", idx, new_ts, out_path)

    return frames
