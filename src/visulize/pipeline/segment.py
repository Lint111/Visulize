"""Scene detection and transcript alignment into sections."""

from __future__ import annotations

import logging
import tempfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from visulize.process_registry import tracked_subprocess

logger = logging.getLogger("visulize.segment")


def detect_scenes(
    video_path: Path,
    threshold: float = 27.0,
    start_time: float | None = None,
    end_time: float | None = None,
    downscale: int = 0,
) -> list[tuple[float, float]]:
    """Detect scene boundaries using scenedetect CLI (subprocess).

    Runs as a tracked subprocess so it's killable on job cancel and
    bypasses the GIL for true parallelism across chunks.

    Parameters
    ----------
    start_time, end_time : float, optional
        Restrict detection to a time range (seconds).  Uses scenedetect's
        native ``time`` command — no intermediate file needed.
    downscale : int
        Integer downscale factor (e.g. 2 = half resolution).  0 = auto.
    """
    import csv
    import io

    label = f"{video_path.name}"
    if start_time is not None:
        label += f" [{start_time:.0f}-{end_time:.0f}s]"
    logger.info("Detecting scenes in %s (threshold=%.1f, downscale=%d)", label, threshold, downscale)

    with tempfile.TemporaryDirectory(prefix="visulize_scenes_") as tmp_dir:
        csv_prefix = Path(tmp_dir) / "scenes"
        cmd = [
            "scenedetect",
            "-i", str(video_path),
            "-b", "opencv",
        ]
        if downscale > 0:
            cmd += ["-d", str(downscale)]

        # Time range (must come before detector command)
        if start_time is not None or end_time is not None:
            cmd.append("time")
            if start_time is not None:
                cmd += ["--start", f"{start_time:.3f}"]
            if end_time is not None:
                cmd += ["--end", f"{end_time:.3f}"]

        cmd += [
            "detect-content", "-t", str(threshold),
            "list-scenes", "-o", tmp_dir, "-f", csv_prefix.name,
            "--no-output-file",
        ]

        duration = (end_time or 0) - (start_time or 0) if end_time else 0
        timeout = max(1800, int(duration * 2)) if duration > 0 else 1800
        tracked_subprocess(cmd, capture_output=True, text=True, timeout=timeout)

        csv_files = list(Path(tmp_dir).glob("*-Scenes.csv"))
        if not csv_files:
            logger.info("No scenes CSV generated for %s", label)
            return []

        scenes: list[tuple[float, float]] = []
        csv_text = csv_files[0].read_text()
        reader = csv.DictReader(io.StringIO(csv_text), skipinitialspace=True)
        for row in reader:
            start = float(row.get("Start Time (seconds)", 0))
            end = float(row.get("End Time (seconds)", 0))
            if end > start:
                scenes.append((start, end))

        logger.info("Detected %d scenes in %s", len(scenes), label)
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


def detect_scenes_parallel(
    video_path: Path,
    chunks: list[dict],
    threshold: float = 27.0,
    max_workers: int = 4,
    downscale: int = 4,
    on_chunk_done: Callable[[int, list[tuple[float, float]]], None] | None = None,
) -> dict[int, list[tuple[float, float]]]:
    """Run scene detection on multiple time ranges in parallel.

    Uses scenedetect's native ``time --start/--end`` and ``--downscale``
    options to process each chunk directly from the source video — no
    intermediate files or re-encoding needed.

    When *on_chunk_done* is provided, it is called immediately as each chunk
    finishes with ``(chunk_index, scenes)``.  This allows the caller to start
    downstream work (keyframe extraction, task spawning) without waiting for
    all chunks to complete.

    Returns a dict mapping chunk index to scene boundaries expressed as
    **absolute** timestamps in the original video.
    """
    results: dict[int, list[tuple[float, float]]] = {}

    def _detect_chunk(chunk: dict) -> tuple[int, list[tuple[float, float]]]:
        idx = chunk["index"]
        scenes = detect_scenes(
            video_path,
            threshold=threshold,
            start_time=chunk["start"],
            end_time=chunk["end"],
            downscale=downscale,
        )
        return idx, scenes

    logger.info(
        "Running parallel scene detection on %d chunks (%d workers, %dx downscale)",
        len(chunks), max_workers, downscale,
    )

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {pool.submit(_detect_chunk, c): c["index"] for c in chunks}
        for future in as_completed(futures):
            idx, scenes = future.result()
            results[idx] = scenes
            logger.info("Chunk %d: detected %d scenes", idx, len(scenes))
            if on_chunk_done is not None:
                on_chunk_done(idx, scenes)

    return results
