"""Scene detection and transcript alignment into sections."""

from __future__ import annotations

import logging
import subprocess
import tempfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from visulize.process_registry import tracked_subprocess

logger = logging.getLogger("visulize.segment")


def detect_scenes(video_path: Path, threshold: float = 27.0) -> list[tuple[float, float]]:
    """Detect scene boundaries using scenedetect CLI (subprocess).

    Runs as a tracked subprocess so it's killable on job cancel and
    bypasses the GIL for true parallelism across chunks.
    """
    import csv
    import io

    logger.info("Detecting scenes in %s (threshold=%.1f)", video_path, threshold)
    with tempfile.TemporaryDirectory(prefix="visulize_scenes_") as tmp_dir:
        csv_prefix = Path(tmp_dir) / "scenes"
        cmd = [
            "scenedetect",
            "-i", str(video_path),
            "-b", "opencv",
            "detect-content", "-t", str(threshold),
            "list-scenes", "-o", tmp_dir, "-f", csv_prefix.name,
            "--no-output-file",  # suppress scene list to stdout
        ]
        result = tracked_subprocess(cmd, capture_output=True, text=True, timeout=1800)

        # scenedetect writes CSV as <prefix>-Scenes.csv
        csv_files = list(Path(tmp_dir).glob("*-Scenes.csv"))
        if not csv_files:
            # No scenes found or no CSV generated — treat as single scene
            logger.info("No scenes CSV generated for %s", video_path)
            return []

        scenes: list[tuple[float, float]] = []
        csv_text = csv_files[0].read_text()
        reader = csv.DictReader(io.StringIO(csv_text), skipinitialspace=True)
        for row in reader:
            # CSV columns: Scene Number, Start Timecode, Start Frame,
            # Start Time (seconds), End Timecode, End Frame, End Time (seconds), Length (seconds)
            start = float(row.get("Start Time (seconds)", 0))
            end = float(row.get("End Time (seconds)", 0))
            if end > start:
                scenes.append((start, end))

        logger.info("Detected %d scenes in %s", len(scenes), video_path)
        return scenes


def build_sections(scenes, transcript, min_section_sec=15.0):
    if not scenes:
        # Fallback: chunk by transcript gaps or treat as single section
        segments = transcript.get("segments", [])
        if not segments:
            return []
        total_start = segments[0]["start"]
        total_end = segments[-1]["end"]
        duration = total_end - total_start
        # Split into ~60s chunks based on transcript segment boundaries
        chunk_target = 60.0
        sections = []
        chunk_start = total_start
        chunk_text_parts = []
        for seg in segments:
            chunk_text_parts.append(seg["text"].strip())
            if seg["end"] - chunk_start >= chunk_target:
                sections.append({
                    "index": len(sections), "start": chunk_start,
                    "end": seg["end"], "duration": seg["end"] - chunk_start,
                    "transcript": " ".join(chunk_text_parts),
                })
                chunk_start = seg["end"]
                chunk_text_parts = []
        # Remaining
        if chunk_text_parts:
            sections.append({
                "index": len(sections), "start": chunk_start,
                "end": total_end, "duration": total_end - chunk_start,
                "transcript": " ".join(chunk_text_parts),
            })
        for i, s in enumerate(sections):
            s["index"] = i
            s["dir_name"] = f"{i:03d}"
            s["timestamp_range"] = [s["start"], s["end"]]
        logger.info("No scenes detected — created %d sections from transcript (%ds chunks)", len(sections), chunk_target)
        return sections
    sections = []
    for i, (start, end) in enumerate(scenes):
        text_chunks = [seg for seg in transcript.get("segments", []) if seg["end"] > start and seg["start"] < end]
        transcript_text = " ".join(c["text"].strip() for c in text_chunks)
        sections.append({"index": i, "start": start, "end": end, "duration": end - start, "transcript": transcript_text})
    merged = []
    for s in sections:
        if merged and merged[-1]["duration"] < min_section_sec:
            # Current accumulated section is still too short — absorb next scene
            merged[-1]["end"] = s["end"]
            merged[-1]["duration"] = merged[-1]["end"] - merged[-1]["start"]
            if s["transcript"]:
                merged[-1]["transcript"] += " " + s["transcript"]
        else:
            merged.append(dict(s))
    # Absorb trailing runt section into previous
    if len(merged) > 1 and merged[-1]["duration"] < min_section_sec:
        merged[-2]["end"] = merged[-1]["end"]
        merged[-2]["duration"] = merged[-2]["end"] - merged[-2]["start"]
        if merged[-1]["transcript"]:
            merged[-2]["transcript"] += " " + merged[-1]["transcript"]
        merged.pop()

    for i, s in enumerate(merged):
        s["index"] = i
        s["dir_name"] = f"{i:03d}"
        s["timestamp_range"] = [s["start"], s["end"]]
    return merged


def _split_and_downscale_chunk(
    video_path: Path,
    chunk: dict,
    output_dir: Path,
    downscale_height: int = 480,
) -> tuple[int, Path, float]:
    """Split a time range from the video and downscale for fast scene detection."""
    idx = chunk["index"]
    start = chunk["start"]
    end = chunk["end"]
    chunk_path = output_dir / f"chunk_{idx:03d}.mp4"

    cmd = [
        "ffmpeg", "-y",
        "-ss", str(start), "-to", str(end),
        "-i", str(video_path),
        "-vf", f"scale=-2:{downscale_height}",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "28",
        "-an",  # drop audio — not needed for scene detection
        "-loglevel", "error",
        str(chunk_path),
    ]
    duration = end - start
    # Timeout scales with chunk duration: 1s per 1s of video, minimum 120s
    encode_timeout = max(120, int(duration))
    logger.info("Splitting+downscaling chunk %d (%.1f-%.1fs -> %dp, timeout=%ds)", idx, start, end, downscale_height, encode_timeout)
    tracked_subprocess(cmd, check=True, capture_output=True, timeout=encode_timeout)
    return idx, chunk_path, start


def detect_scenes_parallel(
    video_path: Path,
    chunks: list[dict],
    threshold: float = 27.0,
    max_workers: int = 4,
    on_chunk_done: Callable[[int, list[tuple[float, float]]], None] | None = None,
) -> dict[int, list[tuple[float, float]]]:
    """Run scene detection on multiple time ranges in parallel.

    Splits *video_path* into temporary chunk files, downscales to 480p for
    speed, then runs :func:`detect_scenes` on each chunk concurrently.

    When *on_chunk_done* is provided, it is called immediately as each chunk
    finishes with ``(chunk_index, scenes)``.  This allows the caller to start
    downstream work (keyframe extraction, task spawning) without waiting for
    all chunks to complete.

    Returns a dict mapping chunk index to scene boundaries expressed as
    **absolute** timestamps in the original video.
    """
    results: dict[int, list[tuple[float, float]]] = {}

    with tempfile.TemporaryDirectory(prefix="visulize_chunks_") as tmp_dir:
        tmp_path = Path(tmp_dir)

        # Step 1: Split + downscale chunks in parallel (much faster than
        # sequential stream-copy since we re-encode to tiny 480p files)
        chunk_files: list[tuple[int, Path, float]] = []
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            split_futures = {
                pool.submit(_split_and_downscale_chunk, video_path, chunk, tmp_path): chunk
                for chunk in chunks
            }
            for future in as_completed(split_futures):
                idx, path, offset = future.result()
                chunk_files.append((idx, path, offset))
                logger.info("Chunk %d split+downscaled: %s", idx, path)

        # Step 2: Detect scenes on each chunk in parallel
        def _detect_chunk(args: tuple[int, Path, float]) -> tuple[int, list[tuple[float, float]]]:
            idx, path, offset = args
            scenes = detect_scenes(path, threshold=threshold)
            return idx, [(s + offset, e + offset) for s, e in scenes]

        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {pool.submit(_detect_chunk, cf): cf[0] for cf in chunk_files}
            for future in as_completed(futures):
                idx, scenes = future.result()
                results[idx] = scenes
                logger.info("Chunk %d: detected %d scenes", idx, len(scenes))
                if on_chunk_done is not None:
                    on_chunk_done(idx, scenes)

    return results
