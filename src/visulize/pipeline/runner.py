"""Background pipeline orchestrator -- runs download/transcribe/segment/extract."""

from __future__ import annotations

import logging
import os
import warnings
from pathlib import Path

from visulize import __version__
from visulize.storage import Storage
from visulize.work.models import JobStatus, Section, TaskType
from visulize.work.queue import WorkQueue
from visulize.work.scheduler import Scheduler
from visulize.pipeline.acquire import (
    download_video, download_lowres, download_chunk, get_transcript, extract_video_id,
)
from visulize.pipeline.segment import detect_scenes, build_sections
from visulize.pipeline.extract import extract_keyframes
from visulize.process_registry import set_current_job

logger = logging.getLogger("visulize.runner")


def run_pipeline(job_id: str, storage: Storage) -> None:
    """Run the full acquisition pipeline in the current thread.

    .. deprecated::
        Use :func:`run_progressive_pipeline` instead. This function is retained
        only for backward compatibility with existing tests.
    """
    warnings.warn(
        "run_pipeline() is deprecated, use run_progressive_pipeline() instead",
        DeprecationWarning,
        stacklevel=2,
    )
    set_current_job(job_id)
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
        from visulize.config import DEFAULTS
        max_frames = job.options.get("max_frames", DEFAULTS["max_frames"])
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
                "pipeline_version": __version__,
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
    # os.path.exists: Path.exists raises when source is a long research topic
    if not suffix and os.path.exists(source):
        return Path(source)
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


def _build_time_chunks(transcript: dict, chunk_target: float = 240.0) -> list[dict]:
    """Build rough time-based chunks from transcript segments.

    Uses transcript segment boundaries to create chunks of approximately
    *chunk_target* seconds (default 4 minutes).  No scene detection needed.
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

    .. deprecated::
        Use :func:`run_progressive_pipeline` instead. This function is retained
        only for backward compatibility with existing tests.
    """
    warnings.warn(
        "run_streaming_pipeline() is deprecated, use run_progressive_pipeline() instead",
        DeprecationWarning,
        stacklevel=2,
    )
    import threading

    set_current_job(job_id)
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

        title = info.get("title", "")
        if title:
            job_dir = storage.set_job_label(job_id, title)

        # Phase 3: Hierarchical chunking with streaming dispatch
        job.update_status(JobStatus.SEGMENTING, progress=0.4)
        storage.save_job(job)

        # Step 3a: Build axiomatic time chunks from transcript
        from visulize.config import DEFAULTS
        chunk_target = job.options.get("chunk_seconds", DEFAULTS["chunk_seconds"])
        time_chunks = _build_time_chunks(transcript, chunk_target=chunk_target)
        if not time_chunks:
            time_chunks = build_sections([], transcript)
        logger.info(
            "[%s] Created %d time-based chunks (%.0fs target)",
            job_id, len(time_chunks), chunk_target,
        )

        # Build a lookup from chunk index -> chunk dict
        chunk_by_index = {c["index"]: c for c in time_chunks}
        total_chunks = len(time_chunks)
        max_frames = job.options.get("max_frames", DEFAULTS["max_frames"])

        # Shared state for streaming dispatch (protected by lock)
        lock = threading.Lock()
        section_counter = [0]  # mutable counter for global section indexing
        chunks_done = [0]
        all_sections: list[dict] = []  # accumulated section data for manifest

        def _on_chunk_done(chunk_idx: int, scenes: list[tuple[float, float]]) -> None:
            """Called from scene detection thread as each chunk completes.

            Immediately builds sections, extracts keyframes, and spawns
            REFINE_SCENES tasks -- no waiting for other chunks.
            """
            chunk = chunk_by_index[chunk_idx]

            # Build sections for this chunk
            if scenes:
                chunk_transcript = {"segments": [
                    seg for seg in transcript.get("segments", [])
                    if seg["end"] > chunk["start"] and seg["start"] < chunk["end"]
                ]}
                chunk_sections = build_sections(scenes, chunk_transcript)
            else:
                chunk_sections = [chunk]

            # Extract keyframes and spawn tasks for each section
            for section in chunk_sections:
                with lock:
                    idx = section_counter[0]
                    section_counter[0] += 1

                section["index"] = idx
                section["dir_name"] = f"{idx:03d}"
                section["timestamp_range"] = [section["start"], section["end"]]

                section_dir = job_dir / "sections" / section["dir_name"] / "keyframes"
                logger.info(
                    "[%s] Chunk %d done -> extracting frames for section %d",
                    job_id, chunk_idx, idx,
                )
                frames = extract_keyframes(
                    video_path, section, section_dir, max_frames=max_frames,
                )
                frame_paths = [f["path"] for f in frames]

                queue.create_task(
                    job_id, TaskType.REFINE_SCENES,
                    section_index=idx,
                    context={
                        "chunk_index": chunk_idx,
                        "frame_paths": frame_paths,
                        "transcript": section["transcript"],
                        "timestamp_range": section["timestamp_range"],
                    },
                )
                with lock:
                    all_sections.append({
                        "index": idx,
                        "start": section["start"],
                        "end": section["end"],
                        "transcript": section["transcript"],
                        "keyframe_paths": frame_paths,
                    })
                logger.info("[%s] Spawned REFINE_SCENES for section %d (chunk %d)", job_id, idx, chunk_idx)

            # Update progress: 0.4 -> 1.0 as chunks complete
            with lock:
                chunks_done[0] += 1
                progress = 0.4 + 0.6 * (chunks_done[0] / total_chunks)
                job.update_status(JobStatus.SEGMENTING, progress=progress)
                storage.save_job(job)
                logger.info(
                    "[%s] Progress %.0f%% (%d/%d chunks)",
                    job_id, progress * 100, chunks_done[0], total_chunks,
                )

        # Step 3b: Dispatch each chunk directly — scene detection is
        # deferred to the REFINE_SCENES agent task which can do smarter
        # analysis using frames + transcript context.
        logger.info(
            "[%s] Dispatching %d heuristic chunks (%.0fs each) for agent refinement",
            job_id, len(time_chunks), chunk_target,
        )
        for chunk in time_chunks:
            _on_chunk_done(chunk["index"], [])

        # Save manifest with all sections that were created
        # Sort by start time (chunks complete out of order) and reassign indices
        all_sections.sort(key=lambda s: s["start"])
        total_sections = len(all_sections)
        section_models = [
            Section(
                index=i, start=s["start"], end=s["end"],
                transcript=s["transcript"], keyframe_paths=s["keyframe_paths"],
            )
            for i, s in enumerate(all_sections)
        ]

        storage.save_manifest(
            job_id, section_models,
            {
                "title": info.get("title", ""),
                "url": job.source if job.source.startswith("http") else "",
                "duration": info.get("duration"),
                "total_sections": total_sections,
                "time_chunks": len(time_chunks),
                "streaming": True,
                "pipeline_version": __version__,
            },
        )

        job.update_status(JobStatus.READY, progress=1.0)
        storage.save_job(job)
        logger.info(
            "[%s] Streaming pipeline complete. %d sections from %d chunks.",
            job_id, total_sections, len(time_chunks),
        )

    except Exception as e:
        logger.exception("[%s] Streaming pipeline failed: %s", job_id, e)
        job.update_status(JobStatus.ERROR)
        job.error = str(e)
        storage.save_job(job)


def _download_to_ref_assets(source: str, job_dir: Path, storage: Storage) -> Path | None:
    """Download full-res video to ref_assets for sharing across jobs.

    Falls back to job-local fullres/ directory for local files.
    Returns the video path, or None if download failed.
    """
    video_id = extract_video_id(source)
    if video_id is not None:
        ref_dir = storage.get_ref_dir(video_id)
        if not storage.has_ref_video(video_id):
            logger.info("Downloading full-res to shared ref_assets/%s", video_id)
            download_video(source, ref_dir)
        if storage.has_ref_video(video_id):
            return storage.get_ref_video_path(video_id)

    # Local file or ref_assets failed — download to job dir
    full_dir = job_dir / "fullres"
    download_video(source, full_dir)
    video_files = list(full_dir.glob("*.mp4"))
    return video_files[0] if video_files else None


def _extract_and_spawn_all(
    job_id: str,
    storage: Storage,
    video_path: Path,
    sections: list[dict],
    chunk_boundaries: list[tuple],
    queue,
    scheduler,
    max_frames: int,
) -> None:
    """Extract keyframes from a full video for all sections and spawn visual tasks."""
    job_dir = storage.get_job_dir(job_id)
    for chunk_idx, chunk_start, chunk_end in chunk_boundaries:
        sec = next(
            (s for s in sections if s.get("index", s.get("section_index")) == chunk_idx),
            None,
        )
        if sec is None:
            continue
        sec_dir = job_dir / "sections" / f"{chunk_idx:03d}" / "keyframes"
        sec_dir.mkdir(parents=True, exist_ok=True)
        frames = extract_keyframes(video_path, sec, sec_dir, max_frames=max_frames)
        sec_data = {
            "index": chunk_idx,
            "keyframe_paths": [f["path"] for f in frames],
            "transcript": sec.get("transcript", ""),
            "timestamp_range": [chunk_start, chunk_end],
        }
        scheduler.spawn_visual_tasks(job_id, [sec_data])


def resume_pipeline(
    job_id: str,
    storage: Storage,
    process_registry=None,
) -> dict:
    """Resume a failed pipeline from the last completed stage.

    Inspects which artifacts already exist for *job_id* and restarts the
    progressive pipeline from the appropriate point.  Only jobs in ERROR
    state can be resumed.

    Returns a dict describing what was resumed::

        {"resumed_from": "<stage>", "job_id": "...", "new_status": "..."}
    """
    job = storage.load_job(job_id)
    if job is None:
        raise ValueError(f"Job {job_id} not found")
    if job.status != JobStatus.ERROR:
        raise ValueError(f"Job {job_id} is not in ERROR state (status={job.status})")

    # Detect last completed stage by checking existing artifacts
    transcript = storage.load_transcript(job_id)
    manifest = storage.load_manifest(job_id)

    # Also check ref_assets for cached transcript (progressive pipeline stores
    # transcripts there rather than in the job directory).
    if transcript is None:
        video_id = extract_video_id(job.source)
        if video_id is not None:
            transcript = storage.load_ref_transcript(video_id)

    resumed_from = "unknown"

    if transcript is None:
        # Need to redo transcription (and everything after)
        resumed_from = "transcription"
        job.update_status(JobStatus.TRANSCRIBING)
        job.error = None
        storage.save_job(job)
        # Re-run the full progressive pipeline from scratch
        set_current_job(job_id)
        try:
            _run_progressive_phase1(job_id, storage)
            _run_progressive_phase2(job_id, storage)
        except Exception as e:
            logger.exception("[%s] Resume failed at %s: %s", job_id, resumed_from, e)
            job = storage.load_job(job_id)
            job.update_status(JobStatus.ERROR)
            job.error = str(e)
            storage.save_job(job)

    elif manifest is None:
        # Have transcript, need segmentation + everything after
        resumed_from = "segmentation"
        job.update_status(JobStatus.SEGMENTING)
        job.error = None
        storage.save_job(job)
        # Phase 1 handles segmentation and spawning text tasks;
        # since transcript is cached it will skip download+transcribe.
        set_current_job(job_id)
        try:
            _run_progressive_phase1(job_id, storage)
            _run_progressive_phase2(job_id, storage)
        except Exception as e:
            logger.exception("[%s] Resume failed at %s: %s", job_id, resumed_from, e)
            job = storage.load_job(job_id)
            job.update_status(JobStatus.ERROR)
            job.error = str(e)
            storage.save_job(job)

    elif job.highres_chunks and not all(
        idx in (job.highres_chunks.get("ready") or [])
        for idx in range(job.highres_chunks.get("total", 0))
    ):
        # Progressive pipeline Phase 2 incomplete — resume chunk downloads
        resumed_from = "chunk_downloads"
        job.update_status(JobStatus.DOWNLOADING_CHUNKS)
        job.error = None
        storage.save_job(job)
        set_current_job(job_id)
        try:
            _run_progressive_phase2(job_id, storage)
        except Exception as e:
            logger.exception("[%s] Resume failed at %s: %s", job_id, resumed_from, e)
            job = storage.load_job(job_id)
            job.update_status(JobStatus.ERROR)
            job.error = str(e)
            storage.save_job(job)

    else:
        # All pipeline stages complete, just need to clear error state
        resumed_from = "task_processing"
        job.update_status(
            JobStatus.READY if manifest else JobStatus.PARTIAL_READY,
        )
        job.error = None
        storage.save_job(job)

    job = storage.load_job(job_id)
    return {"resumed_from": resumed_from, "job_id": job_id, "new_status": str(job.status)}


def run_progressive_pipeline(job_id: str, storage: Storage) -> None:
    """Two-phase progressive pipeline: fast low-res start + chunked high-res.

    Phase 1: Download low-res video, transcribe, build time chunks, spawn
    text-based tasks (SUMMARIZE_TRANSCRIPT). Agents can start working within
    ~3 minutes.

    Phase 2: Download high-res video chunks in sequence, extract keyframes,
    and progressively spawn ANALYZE_FRAMES tasks as chunks complete.
    """
    set_current_job(job_id)
    job = storage.load_job(job_id)
    if job is None:
        logger.error("Job %s not found", job_id)
        return

    try:
        _run_progressive_phase1(job_id, storage)
        _run_progressive_phase2(job_id, storage)
    except Exception as e:
        logger.exception("[%s] Progressive pipeline failed: %s", job_id, e)
        job = storage.load_job(job_id)
        job.update_status(JobStatus.ERROR)
        job.error = str(e)
        storage.save_job(job)
        raise


def _run_progressive_phase1(job_id: str, storage: Storage) -> None:
    """Phase 1: Low-res download, transcribe, build chunks, spawn text tasks.

    Reuses cached assets from ``ref_assets/<video_id>/`` when available:
    - Cached transcript → skip low-res download + Whisper entirely
    - Cached info.json → reuse title/duration metadata
    """
    job = storage.load_job(job_id)
    job_dir = storage.get_job_dir(job_id)
    video_id = extract_video_id(job.source)
    whisper_model = job.options.get("whisper_model", "base")

    # Check ref_assets cache for transcript (most expensive to produce)
    transcript = None
    info = {}
    if video_id is not None:
        transcript = storage.load_ref_transcript(video_id)
        if transcript is not None:
            logger.info("[%s] Phase 1: reusing cached transcript for %s", job_id, video_id)
            info = storage.get_ref_info(video_id) or {"title": job.title or "", "id": video_id}

    if transcript is None:
        # No cached transcript — download low-res and transcribe
        job.update_status(JobStatus.DOWNLOADING, progress=0.0)
        storage.save_job(job)
        logger.info("[%s] Phase 1: downloading low-res", job_id)
        lowres_dir = job_dir / "lowres"
        info = download_lowres(job.source, lowres_dir)

        # Label the job directory with the video title
        title = info.get("title", "")
        if title:
            job_dir = storage.set_job_label(job_id, title)
            lowres_dir = job_dir / "lowres"  # update after rename

        # Find the low-res video file
        video_path = _find_video(lowres_dir, job.source, suffix="_lowres")
        if video_path is None:
            video_path = _find_video(lowres_dir, job.source)
        if video_path is None:
            raise RuntimeError(f"Low-res download produced no video file in {lowres_dir}")

        # Transcribe
        job.update_status(JobStatus.TRANSCRIBING, progress=0.1)
        storage.save_job(job)
        logger.info("[%s] Phase 1: transcribing", job_id)
        transcript = get_transcript(lowres_dir, video_path, whisper_model)

        # Cache transcript (and the info that carries the title) in ref_assets for future reuse
        if video_id is not None:
            storage.save_ref_transcript(video_id, transcript)
            if info.get("title") and storage.get_ref_info(video_id) is None:
                storage.save_ref_info(video_id, info)
    else:
        # Label the job directory with cached title
        title = info.get("title", "")
        if title:
            job_dir = storage.set_job_label(job_id, title)

    # Build time-based chunks from transcript
    job.update_status(JobStatus.SEGMENTING, progress=0.2)
    storage.save_job(job)
    from visulize.config import DEFAULTS
    chunk_target = job.options.get("chunk_seconds", DEFAULTS["chunk_seconds"])
    time_chunks = _build_time_chunks(transcript, chunk_target=chunk_target)
    if not time_chunks:
        time_chunks = [{"index": 0, "start": 0, "end": 1, "transcript": "", "dir_name": "000", "timestamp_range": [0, 1]}]
    logger.info("[%s] Phase 1: %d time chunks", job_id, len(time_chunks))

    # Save manifest (no keyframe_paths yet — those come in Phase 2)
    section_models = [
        Section(
            index=c["index"],
            start=c["start"],
            end=c["end"],
            transcript=c.get("transcript", ""),
            keyframe_paths=[],
        )
        for c in time_chunks
    ]
    storage.save_manifest(
        job_id, section_models,
        {
            "title": info.get("title", ""),
            "url": job.source if job.source.startswith("http") else "",
            "duration": info.get("duration"),
            "total_sections": len(time_chunks),
            "progressive": True,
            "pipeline_version": __version__,
        },
    )

    # Spawn text-only tasks (SUMMARIZE_TRANSCRIPT but not ANALYZE_FRAMES)
    queue = WorkQueue(storage)
    scheduler = Scheduler(queue, storage)
    queue.set_scheduler(scheduler)

    # Build section dicts for scheduler
    section_dicts = []
    for c in time_chunks:
        section_dicts.append({
            "index": c["index"],
            "frame_paths": [],
            "transcript": c.get("transcript", ""),
            "timestamp_range": c.get("timestamp_range", [c["start"], c["end"]]),
        })
    scheduler.spawn_initial_tasks(job_id, section_dicts, text_only=True)

    # Mark partial ready
    job = storage.load_job(job_id)
    job.update_status(JobStatus.PARTIAL_READY, progress=0.3)
    job.highres_chunks = {"ready": [], "total": len(time_chunks), "method": None}
    storage.save_job(job)
    logger.info(
        "[%s] Phase 1 complete: PARTIAL_READY, %d text tasks spawned",
        job_id, len(section_dicts),
    )


def _run_progressive_phase2(job_id: str, storage: Storage) -> None:
    """Phase 2: Download high-res chunks, extract keyframes, unlock visual tasks.

    Checks ``ref_assets/<video_id>/`` for a cached full-res video first.
    If found, uses it directly (no chunk downloads needed). Otherwise
    tries chunked download, falling back to full download.
    """
    job = storage.load_job(job_id)
    job.update_status(JobStatus.DOWNLOADING_CHUNKS, progress=0.3)
    storage.save_job(job)

    job_dir = storage.get_job_dir(job_id)
    manifest = storage.load_manifest(job_id)
    sections = manifest.get("sections", [])
    chunks_info = job.highres_chunks or {"ready": [], "total": 0, "method": None}
    total_chunks = chunks_info["total"]

    if total_chunks == 0:
        job.update_status(JobStatus.READY, progress=1.0)
        storage.save_job(job)
        return

    # Rebuild chunk boundaries from sections
    chunk_boundaries = []
    for sec in sections:
        start = sec.get("start", sec.get("timestamp_range", [0])[0] if sec.get("timestamp_range") else 0)
        end = sec.get("end", sec.get("timestamp_range", [0, 0])[1] if sec.get("timestamp_range") else 0)
        idx = sec.get("index", sec.get("section_index", len(chunk_boundaries)))
        chunk_boundaries.append((idx, start, end))

    queue = WorkQueue(storage)
    scheduler = Scheduler(queue, storage)
    queue.set_scheduler(scheduler)

    from visulize.config import DEFAULTS
    max_frames = job.options.get("max_frames", DEFAULTS["max_frames"])

    # Check ref_assets for cached full-res video
    video_id = extract_video_id(job.source)
    cached_video = None
    if video_id is not None and storage.has_ref_video(video_id):
        cached_video = storage.get_ref_video_path(video_id)
        logger.info("[%s] Phase 2: reusing cached full-res video from ref_assets/%s", job_id, video_id)

    if cached_video is not None:
        # Use cached video — extract keyframes for all sections directly
        _extract_and_spawn_all(
            job_id, storage, cached_video, sections, chunk_boundaries,
            queue, scheduler, max_frames,
        )
        job = storage.load_job(job_id)
        all_indices = [ci for ci, _, _ in chunk_boundaries]
        job.highres_chunks = {"ready": all_indices, "total": total_chunks, "method": "ref_assets_cache"}
        job.update_status(JobStatus.READY, progress=1.0)
        storage.save_job(job)
        logger.info("[%s] Phase 2 complete (cached ref_assets)", job_id)
        return

    chunks_dir = job_dir / "highres_chunks"
    method_used = None

    for chunk_idx, chunk_start, chunk_end in chunk_boundaries:
        chunk_path = download_chunk(
            source=job.source,
            chunk_index=chunk_idx,
            start=chunk_start,
            end=chunk_end,
            output_dir=chunks_dir,
        )

        if chunk_path is None:
            # All chunk methods failed — fall back to full download
            logger.warning("[%s] Chunk %d failed, falling back to full download", job_id, chunk_idx)
            video_path = _download_to_ref_assets(job.source, job_dir, storage)
            if video_path is None:
                raise RuntimeError("Full video download also failed")
            method_used = "full_download"
            # Extract keyframes for ALL remaining sections from full video
            _extract_and_spawn_all(
                job_id, storage, video_path, sections, chunk_boundaries,
                queue, scheduler, max_frames,
            )
            # Update progress for full-download fallback
            job = storage.load_job(job_id)
            all_indices = [ci for ci, _, _ in chunk_boundaries]
            job.highres_chunks = {
                "ready": all_indices,
                "total": total_chunks,
                "method": method_used,
            }
            job.update_status(JobStatus.DOWNLOADING_CHUNKS, progress=0.95)
            storage.save_job(job)
            break

        if method_used is None:
            method_used = "download_sections"

        # Extract keyframes for sections within this chunk's time range
        chunk_section = next(
            (s for s in sections if s.get("index", s.get("section_index")) == chunk_idx),
            None,
        )
        if chunk_section is not None:
            sec_dir = job_dir / "sections" / f"{chunk_idx:03d}" / "keyframes"
            sec_dir.mkdir(parents=True, exist_ok=True)
            # A downloaded chunk starts at its own zero, not at chunk_start.
            frames = extract_keyframes(
                chunk_path, chunk_section, sec_dir, max_frames=max_frames,
                source_offset=chunk_start,
            )
            frame_paths = [f["path"] for f in frames]

            # Spawn visual tasks for this section
            sec_data = {
                "index": chunk_idx,
                "keyframe_paths": frame_paths,
                "transcript": chunk_section.get("transcript", ""),
                "timestamp_range": [chunk_start, chunk_end],
            }
            scheduler.spawn_visual_tasks(job_id, [sec_data])

        # Update job progress
        job = storage.load_job(job_id)
        ready_chunks = list(job.highres_chunks.get("ready", []))
        ready_chunks.append(chunk_idx)
        job.highres_chunks = {
            "ready": ready_chunks,
            "total": total_chunks,
            "method": method_used,
        }
        progress = 0.3 + 0.7 * (len(ready_chunks) / total_chunks)
        job.update_status(JobStatus.DOWNLOADING_CHUNKS, progress=progress)
        storage.save_job(job)
        logger.info(
            "[%s] Phase 2: chunk %d done (%d/%d)",
            job_id, chunk_idx, len(ready_chunks), total_chunks,
        )

    # All chunks done — mark READY
    job = storage.load_job(job_id)
    job.update_status(JobStatus.READY, progress=1.0)
    storage.save_job(job)
    logger.info("[%s] Progressive pipeline complete", job_id)


def reextract_missing_keyframes(job_id: str, storage: Storage) -> dict[int, list[str]]:
    """Extract keyframes again for sections whose keyframe folder has no frames.

    Repairs jobs whose chunked download wrote no frames past the first section
    (keyframes were seeked at source time inside chunks that start at zero).
    Uses the job's high-res chunk for the section, or the cached full video.
    Section times come from each section's summarize_transcript task.
    Returns the new frame paths by section index, for sections that got frames.
    """
    from visulize.config import DEFAULTS
    from visulize.work.models import TaskStatus

    job = storage.load_job(job_id)
    if job is None:
        return {}
    job_dir = storage.get_job_dir(job_id)
    max_frames = job.options.get("max_frames", DEFAULTS["max_frames"])
    video_id = extract_video_id(job.source)
    full_video = storage.get_ref_video_path(video_id) if video_id and storage.has_ref_video(video_id) else None

    ranges = {
        t.section_index: t.context.get("timestamp_range") or []
        for t in storage.load_tasks(job_id)
        if t.type == TaskType.SUMMARIZE_TRANSCRIPT and t.status == TaskStatus.COMPLETED
    }
    repaired: dict[int, list[str]] = {}
    for idx, ts_range in sorted(ranges.items()):
        if idx is None or len(ts_range) != 2:
            continue
        sec_dir = job_dir / "sections" / f"{idx:03d}" / "keyframes"
        if any(sec_dir.glob("frame_*.png")):
            continue
        start, end = float(ts_range[0]), float(ts_range[1])
        chunk = job_dir / "highres_chunks" / f"chunk_{idx:03d}.mp4"
        if chunk.exists():
            video, offset = chunk, start
        elif full_video is not None:
            video, offset = full_video, 0.0
        else:
            logger.warning("[%s] Section %d has no frames and no video to extract them from", job_id, idx)
            continue
        frames = extract_keyframes(
            video, {"start": start, "end": end}, sec_dir,
            max_frames=max_frames, source_offset=offset,
        )
        if frames:
            repaired[idx] = [f["path"] for f in frames]
    logger.info("[%s] Re-extracted keyframes for sections %s", job_id, sorted(repaired))
    return repaired
