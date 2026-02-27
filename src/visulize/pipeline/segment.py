"""Scene detection and transcript alignment into sections."""

from __future__ import annotations

import logging
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

logger = logging.getLogger("visulize.segment")


def detect_scenes(video_path: Path, threshold: float = 27.0) -> list[tuple[float, float]]:
    from scenedetect import open_video, SceneManager
    from scenedetect.detectors import ContentDetector
    logger.info("Detecting scenes in %s (threshold=%.1f)", video_path, threshold)
    video = open_video(str(video_path))
    sm = SceneManager()
    sm.add_detector(ContentDetector(threshold=threshold))
    sm.detect_scenes(video)
    return [(s[0].get_seconds(), s[1].get_seconds()) for s in sm.get_scene_list()]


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


def detect_scenes_parallel(
    video_path: Path,
    chunks: list[dict],
    threshold: float = 27.0,
    max_workers: int = 4,
) -> dict[int, list[tuple[float, float]]]:
    """Run scene detection on multiple time ranges in parallel.

    Splits *video_path* into temporary chunk files using ``ffmpeg -c copy``
    (stream-copy, very fast), then runs :func:`detect_scenes` on each chunk
    concurrently via :class:`~concurrent.futures.ThreadPoolExecutor`.

    Returns a dict mapping chunk index to scene boundaries expressed as
    **absolute** timestamps in the original video.
    """
    results: dict[int, list[tuple[float, float]]] = {}

    with tempfile.TemporaryDirectory(prefix="visulize_chunks_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        chunk_files: list[tuple[int, Path, float]] = []

        # Step 1: Split video into chunk files (stream copy = very fast)
        for chunk in chunks:
            idx = chunk["index"]
            start = chunk["start"]
            end = chunk["end"]
            chunk_path = tmp_path / f"chunk_{idx:03d}.mp4"

            cmd = [
                "ffmpeg", "-y",
                "-ss", str(start), "-to", str(end),
                "-i", str(video_path),
                "-c", "copy", "-loglevel", "error",
                str(chunk_path),
            ]
            logger.info("Splitting chunk %d (%.1f-%.1fs)", idx, start, end)
            subprocess.run(cmd, check=True, capture_output=True, timeout=120)
            chunk_files.append((idx, chunk_path, start))

        # Step 2: Detect scenes on each chunk in parallel
        def _detect_chunk(args: tuple[int, Path, float]) -> tuple[int, list[tuple[float, float]]]:
            idx, path, offset = args
            scenes = detect_scenes(path, threshold=threshold)
            # Map scene boundaries back to absolute timestamps
            return idx, [(s + offset, e + offset) for s, e in scenes]

        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {pool.submit(_detect_chunk, cf): cf[0] for cf in chunk_files}
            for future in as_completed(futures):
                idx, scenes = future.result()
                results[idx] = scenes
                logger.info("Chunk %d: detected %d scenes", idx, len(scenes))

    return results
