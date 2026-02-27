"""Background pipeline orchestrator -- runs download/transcribe/segment/extract."""

from __future__ import annotations

import logging
from pathlib import Path

from visulize.storage import Storage
from visulize.work.models import JobStatus, Section, TaskType
from visulize.work.queue import WorkQueue
from visulize.work.scheduler import Scheduler
from visulize.pipeline.acquire import download_video, get_transcript, extract_video_id
from visulize.pipeline.segment import detect_scenes, build_sections, detect_scenes_parallel
from visulize.pipeline.extract import extract_keyframes

logger = logging.getLogger("visulize.runner")


def run_pipeline(job_id: str, storage: Storage) -> None:
    """Run the full acquisition pipeline in the current thread.

    Called from a background thread by the MCP server.
    Creates tasks for the agent to pick up via poll_work.
    """
    job = storage.load_job(job_id)
    if job is None:
        logger.error("Job %s not found", job_id)
        return

    queue = WorkQueue(storage)
    scheduler = Scheduler(queue, storage)

    try:
        job_dir = storage.get_job_dir(job_id)

        # Phase 1-2: Download + Transcribe (reuses shared ref_assets)
        job.update_status(JobStatus.DOWNLOADING, progress=0.0)
        storage.save_job(job)
        logger.info("[%s] Acquiring assets: %s", job_id, job.source)
        whisper_model = job.options.get("whisper_model", "base")
        video_path, info, transcript = _acquire_shared_assets(
            job.source, job_dir, storage, whisper_model=whisper_model,
        )
        storage.save_transcript(job_id, transcript)

        # Label the job directory with the video title
        title = info.get("title", "")
        if title:
            job_dir = storage.set_job_label(job_id, title)

        # Phase 3: Segment
        job.update_status(JobStatus.SEGMENTING, progress=0.5)
        storage.save_job(job)
        logger.info("[%s] Detecting scenes...", job_id)
        threshold = job.options.get("scene_threshold", 27.0)
        scenes = detect_scenes(video_path, threshold=threshold)
        sections = build_sections(scenes, transcript)

        # Phase 4: Extract frames and spawn tasks
        job.update_status(JobStatus.EXTRACTING, progress=0.6)
        storage.save_job(job)
        max_frames = job.options.get("max_frames", 3)
        section_dicts = []

        for i, section in enumerate(sections):
            section_dir = job_dir / "sections" / section["dir_name"] / "keyframes"
            logger.info(
                "[%s] Extracting frames for section %d/%d", job_id, i + 1, len(sections)
            )
            frames = extract_keyframes(
                video_path, section, section_dir, max_frames=max_frames
            )
            section["frame_paths"] = [f["path"] for f in frames]
            section_dicts.append(section)

            progress = 0.6 + 0.4 * ((i + 1) / len(sections))
            job.update_status(JobStatus.EXTRACTING, progress=progress)
            storage.save_job(job)

        # Save manifest
        section_models = [
            Section(
                index=s["index"],
                start=s["start"],
                end=s["end"],
                transcript=s["transcript"],
                keyframe_paths=s.get("frame_paths", []),
            )
            for s in section_dicts
        ]
        storage.save_manifest(
            job_id,
            section_models,
            {
                "title": info.get("title", ""),
                "url": job.source if job.source.startswith("http") else "",
                "duration": info.get("duration"),
                "total_sections": len(sections),
            },
        )

        # Spawn initial tasks
        scheduler.spawn_initial_tasks(job_id, section_dicts)

        # Done
        job.update_status(JobStatus.READY, progress=1.0)
        storage.save_job(job)
        logger.info(
            "[%s] Pipeline complete. %d sections, tasks ready.", job_id, len(sections)
        )

    except Exception as e:
        logger.exception("[%s] Pipeline failed: %s", job_id, e)
        job.update_status(JobStatus.ERROR)
        job.error = str(e)
        storage.save_job(job)


def _find_video(job_dir: Path, source: str, suffix: str = "") -> Path | None:
    """Find a video file in the job directory, optionally filtered by suffix."""
    for mp4 in job_dir.glob("*.mp4"):
        if suffix and suffix not in mp4.stem:
            continue
        if not suffix and "_lowres" in mp4.stem:
            continue
        return mp4
    if not suffix:
        local = Path(source)
        if local.exists():
            return local
    return None


def _acquire_shared_assets(
    source: str, job_dir: Path, storage: Storage, whisper_model: str = "base",
) -> tuple[Path, dict, dict]:
    """Download video and transcribe, reusing shared ref_assets when available.

    Returns ``(video_path, info_dict, transcript_dict)``.
    If the video was already downloaded for a previous job, the existing files
    are reused from ``data/ref_assets/<video_id>/``.
    """
    video_id = extract_video_id(source)

    if video_id is not None:
        ref_dir = storage.get_ref_dir(video_id)

        # Check for existing video
        if storage.has_ref_video(video_id):
            logger.info("Reusing shared video for %s", video_id)
            video_path = storage.get_ref_video_path(video_id)
            info = storage.get_ref_info(video_id) or {"title": "", "id": video_id}
        else:
            logger.info("Downloading to shared ref_assets/%s", video_id)
            info = download_video(source, ref_dir)
            video_path = _find_video(ref_dir, source)

        if video_path is None:
            raise FileNotFoundError(f"No video found in {ref_dir}")

        # Check for existing transcript
        transcript = storage.load_ref_transcript(video_id)
        if transcript is not None:
            logger.info("Reusing shared transcript for %s", video_id)
        else:
            logger.info("Transcribing (shared) for %s", video_id)
            transcript = get_transcript(ref_dir, video_path, whisper_model)
            storage.save_ref_transcript(video_id, transcript)

        return video_path, info, transcript

    # Local file — no sharing, download to job dir
    info = download_video(source, job_dir)
    video_path = _find_video(job_dir, source)
    if video_path is None:
        raise FileNotFoundError(f"No video found in {job_dir} or at {source}")
    transcript = get_transcript(job_dir, video_path, whisper_model)
    return video_path, info, transcript


def _build_time_chunks(transcript: dict, chunk_target: float = 600.0) -> list[dict]:
    """Build rough time-based chunks from transcript segments.

    Uses transcript segment boundaries to create chunks of approximately
    *chunk_target* seconds (default 10 minutes).  No scene detection needed.
    """
    segments = transcript.get("segments", [])
    if not segments:
        return []

    total_start = segments[0]["start"]
    total_end = segments[-1]["end"]

    chunks: list[dict] = []
    chunk_start = total_start
    chunk_text_parts: list[str] = []

    for seg in segments:
        chunk_text_parts.append(seg["text"].strip())
        if seg["end"] - chunk_start >= chunk_target:
            chunks.append({
                "index": len(chunks),
                "start": chunk_start,
                "end": seg["end"],
                "duration": seg["end"] - chunk_start,
                "transcript": " ".join(chunk_text_parts),
            })
            chunk_start = seg["end"]
            chunk_text_parts = []

    # Remaining tail
    if chunk_text_parts:
        chunks.append({
            "index": len(chunks),
            "start": chunk_start,
            "end": total_end,
            "duration": total_end - chunk_start,
            "transcript": " ".join(chunk_text_parts),
        })

    for i, s in enumerate(chunks):
        s["index"] = i
        s["dir_name"] = f"{i:03d}"
        s["timestamp_range"] = [s["start"], s["end"]]

    return chunks


def run_streaming_pipeline(job_id: str, storage: Storage) -> None:
    """Streaming pipeline -- hierarchical chunking with parallel scene detection.

    Designed for long videos (1h+) where full-file scene detection is too slow.

    Architecture:  2h video -> n x 15m time chunks -> parallel scene detection
    per chunk -> m rough sections -> REFINE_SCENES per section -> refined segments.

    1. Download video
    2. Transcribe
    3. Build ~15-minute axiomatic time chunks from transcript boundaries
    4. Run scene detection on each chunk in parallel (ffmpeg split + threads)
    5. Build rough sections from per-chunk scene boundaries
    6. For each rough section: extract keyframes -> spawn REFINE_SCENES
    """
    job = storage.load_job(job_id)
    if job is None:
        logger.error("Job %s not found", job_id)
        return

    queue = WorkQueue(storage)

    try:
        job_dir = storage.get_job_dir(job_id)

        # Phase 1-2: Download + Transcribe (reuses shared ref_assets)
        job.update_status(JobStatus.DOWNLOADING, progress=0.0)
        storage.save_job(job)
        logger.info("[%s] Acquiring assets: %s", job_id, job.source)
        whisper_model = job.options.get("whisper_model", "base")
        video_path, info, transcript = _acquire_shared_assets(
            job.source, job_dir, storage, whisper_model=whisper_model,
        )
        storage.save_transcript(job_id, transcript)

        title = info.get("title", "")
        if title:
            job_dir = storage.set_job_label(job_id, title)

        # Phase 3: Hierarchical chunking
        job.update_status(JobStatus.SEGMENTING, progress=0.4)
        storage.save_job(job)

        # Step 3a: Build ~15-minute axiomatic chunks from transcript
        chunk_target = job.options.get("chunk_seconds", 900.0)
        time_chunks = _build_time_chunks(transcript, chunk_target=chunk_target)
        if not time_chunks:
            time_chunks = build_sections([], transcript)
        logger.info(
            "[%s] Created %d time-based chunks (%.0fs target)",
            job_id, len(time_chunks), chunk_target,
        )

        # Step 3b: Parallel scene detection on each chunk
        threshold = job.options.get("scene_threshold", 27.0)
        max_workers = job.options.get("scene_workers", 4)
        logger.info(
            "[%s] Running parallel scene detection on %d chunks (%d workers)...",
            job_id, len(time_chunks), max_workers,
        )
        chunk_scenes = detect_scenes_parallel(
            video_path, time_chunks, threshold=threshold, max_workers=max_workers,
        )

        # Step 3c: Build rough sections from per-chunk scenes
        rough_sections: list[dict] = []
        for chunk in time_chunks:
            scenes = chunk_scenes.get(chunk["index"], [])
            if scenes:
                chunk_transcript = {"segments": [
                    seg for seg in transcript.get("segments", [])
                    if seg["end"] > chunk["start"] and seg["start"] < chunk["end"]
                ]}
                chunk_sections = build_sections(scenes, chunk_transcript)
                rough_sections.extend(chunk_sections)
            else:
                # No scenes detected — keep entire chunk as one section
                rough_sections.append(chunk)

        # Re-index globally
        for i, s in enumerate(rough_sections):
            s["index"] = i
            s["dir_name"] = f"{i:03d}"
            s["timestamp_range"] = [s["start"], s["end"]]

        logger.info(
            "[%s] %d time chunks -> %d rough sections",
            job_id, len(time_chunks), len(rough_sections),
        )

        # Save manifest
        section_models = [
            Section(
                index=s["index"], start=s["start"], end=s["end"],
                transcript=s["transcript"], keyframe_paths=[],
            )
            for s in rough_sections
        ]
        storage.save_manifest(
            job_id, section_models,
            {
                "title": info.get("title", ""),
                "url": job.source if job.source.startswith("http") else "",
                "duration": info.get("duration"),
                "total_sections": len(rough_sections),
                "time_chunks": len(time_chunks),
                "streaming": True,
            },
        )

        # Phase 4: Extract keyframes and spawn REFINE_SCENES per section
        job.update_status(JobStatus.EXTRACTING, progress=0.6)
        storage.save_job(job)
        max_frames = job.options.get("max_frames", 3)

        for i, section in enumerate(rough_sections):
            section_dir = job_dir / "sections" / section["dir_name"] / "keyframes"
            logger.info(
                "[%s] Extracting frames for section %d/%d",
                job_id, i + 1, len(rough_sections),
            )
            frames = extract_keyframes(
                video_path, section, section_dir, max_frames=max_frames,
            )
            frame_paths = [f["path"] for f in frames]

            queue.create_task(
                job_id, TaskType.REFINE_SCENES,
                section_index=i,
                context={
                    "chunk_index": i,
                    "frame_paths": frame_paths,
                    "transcript": section["transcript"],
                    "timestamp_range": section.get(
                        "timestamp_range", [section["start"], section["end"]],
                    ),
                },
            )
            logger.info("[%s] Spawned REFINE_SCENES for section %d", job_id, i)

            progress = 0.6 + 0.4 * ((i + 1) / len(rough_sections))
            job.update_status(JobStatus.EXTRACTING, progress=progress)
            storage.save_job(job)

        job.update_status(JobStatus.READY, progress=1.0)
        storage.save_job(job)
        logger.info(
            "[%s] Streaming pipeline complete. %d sections, %d REFINE_SCENES tasks.",
            job_id, len(rough_sections), len(rough_sections),
        )

    except Exception as e:
        logger.exception("[%s] Streaming pipeline failed: %s", job_id, e)
        job.update_status(JobStatus.ERROR)
        job.error = str(e)
        storage.save_job(job)
