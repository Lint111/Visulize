"""Research pipeline runners for topic-based and direct-normalize flows."""

from __future__ import annotations

from visulize.storage import Storage
from visulize.work.models import JobStatus, TaskType
from visulize.work.queue import WorkQueue
from visulize.work.scheduler import Scheduler


def start_research_pipeline(job_id: str, storage: Storage) -> None:
    """Start a research pipeline by creating a SEARCH_SOURCES task."""
    job = storage.load_job(job_id)
    if job is None:
        return
    queue = WorkQueue(storage)
    scheduler = Scheduler(queue, storage)
    queue.set_scheduler(scheduler)
    topic = job.source
    budget = job.options.get("budget", 10)
    queue.create_task(
        job_id,
        TaskType.SEARCH_SOURCES,
        context={"topic": topic, "budget": budget, "existing_topics": []},
    )
    job.update_status(JobStatus.READY, progress=0.1)
    storage.save_job(job)


def run_direct_normalize(job_id: str, storage: Storage) -> None:
    """Normalize a non-video source and spawn pipeline tasks."""
    job = storage.load_job(job_id)
    if job is None:
        return
    queue = WorkQueue(storage)
    scheduler = Scheduler(queue, storage)
    queue.set_scheduler(scheduler)
    source = job.source
    try:
        from visulize.pipeline.normalizers import detect_source_type

        detected = detect_source_type(source)
        if detected == "pdf":
            from visulize.pipeline.normalizers.pdf_normalizer import normalize_pdf

            job_dir = storage.get_job_dir(job_id)
            result = normalize_pdf(source, output_dir=job_dir / "figures")
        elif detected == "web":
            from visulize.pipeline.normalizers.web_normalizer import normalize_web

            job_dir = storage.get_job_dir(job_id)
            result = normalize_web(source, output_dir=job_dir / "images")
        elif detected == "text":
            from visulize.pipeline.normalizers.text_normalizer import normalize_text

            result = normalize_text(source)
        else:
            raise ValueError(f"Unsupported: {detected}")

        # Build section dicts for scheduler
        section_dicts = [
            {
                "index": s.index,
                "frame_paths": s.keyframe_paths,
                "transcript": s.transcript,
                "timestamp_range": [s.start, s.end],
            }
            for s in result.sections
        ]

        # Save manifest
        storage.save_manifest(
            job_id,
            result.sections,
            {
                "title": result.metadata.get("title", ""),
                "source_type": result.metadata.get("source_type", detected),
                "total_sections": len(result.sections),
                "pipeline_version": "research-v1",
            },
        )

        # Store references as deferred sources
        if result.references:
            job = storage.load_job(job_id)
            job.deferred_sources = [ref.to_dict() for ref in result.references]
            storage.save_job(job)

        # Spawn tasks
        has_images = any(s.keyframe_paths for s in result.sections)
        scheduler.spawn_initial_tasks(job_id, section_dicts, text_only=not has_images)

        job = storage.load_job(job_id)
        job.update_status(JobStatus.READY, progress=1.0)
        storage.save_job(job)
    except Exception as e:
        job = storage.load_job(job_id)
        job.update_status(JobStatus.ERROR)
        job.error = str(e)
        storage.save_job(job)
