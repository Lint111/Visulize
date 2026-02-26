"""Background pipeline orchestrator -- runs download/transcribe/segment/extract."""

from __future__ import annotations

import logging
from pathlib import Path

from visulize.storage import Storage
from visulize.work.models import JobStatus, Section
from visulize.work.queue import WorkQueue
from visulize.work.scheduler import Scheduler
from visulize.pipeline.acquire import download_video, get_transcript
from visulize.pipeline.segment import detect_scenes, build_sections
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

        # Phase 1: Download
        job.update_status(JobStatus.DOWNLOADING, progress=0.0)
        storage.save_job(job)
        logger.info("[%s] Downloading: %s", job_id, job.source)
        info = download_video(job.source, job_dir)

        # Find video file
        video_path = _find_video(job_dir, job.source)

        # Phase 2: Transcribe
        job.update_status(JobStatus.TRANSCRIBING, progress=0.2)
        storage.save_job(job)
        logger.info("[%s] Transcribing...", job_id)
        whisper_model = job.options.get("whisper_model", "base")
        transcript = get_transcript(job_dir, video_path, whisper_model)
        storage.save_transcript(job_id, transcript)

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


def _find_video(job_dir: Path, source: str) -> Path:
    """Find the video file in the job directory."""
    mp4s = list(job_dir.glob("*.mp4"))
    if mp4s:
        return mp4s[0]
    local = Path(source)
    if local.exists():
        return local
    raise FileNotFoundError(f"No video found in {job_dir} or at {source}")
