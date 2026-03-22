"""Research pipeline runners for topic-based and direct-normalize flows."""

from __future__ import annotations

import logging
import tempfile
from pathlib import Path

from visulize.storage import Storage
from visulize.work.models import JobStatus, Section, SourceRef, TaskType
from visulize.work.queue import WorkQueue
from visulize.work.scheduler import Scheduler

logger = logging.getLogger("visulize.research_runner")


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


def _normalize_url(url: str, output_dir: Path) -> tuple[list[Section], dict]:
    """Fetch and normalize a single URL into sections.

    Returns (sections, metadata). Downloads PDFs to a temp file first.
    """
    from visulize.pipeline.normalizers import detect_source_type

    detected = detect_source_type(url)

    if detected == "pdf":
        # Download PDF to temp file, then normalize
        import urllib.request
        suffix = ".pdf"
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
            tmp_path = Path(tmp.name)
        try:
            urllib.request.urlretrieve(url, str(tmp_path))
            from visulize.pipeline.normalizers.pdf_normalizer import normalize_pdf
            result = normalize_pdf(str(tmp_path), output_dir=output_dir / "figures")
            # Override source_ref URLs since the PDF was downloaded from a URL
            for section in result.sections:
                if section.source_ref:
                    section.source_ref.url = url
            return result.sections, result.metadata
        finally:
            tmp_path.unlink(missing_ok=True)
    else:
        # Treat as web page (articles, docs, blog posts)
        from visulize.pipeline.normalizers.web_normalizer import normalize_web
        result = normalize_web(url, output_dir=output_dir / "images")
        return result.sections, result.metadata


def process_triaged_sources(
    job_id: str,
    storage: Storage,
    prioritized: list[dict],
    deferred: list[dict],
) -> int:
    """Fetch, normalize, and spawn pipeline tasks for triaged research sources.

    For each prioritized source URL:
    1. Fetch the actual content (PDF download or web scrape)
    2. Normalize into sections with real text and images
    3. Spawn SUMMARIZE_TRANSCRIPT (+ ANALYZE_FRAMES if images) tasks

    Returns the total number of tasks spawned.
    """
    queue = WorkQueue(storage)
    scheduler = Scheduler(queue, storage)
    queue.set_scheduler(scheduler)

    # Save deferred sources on job for "Further Exploration" output
    job = storage.load_job(job_id)
    if job:
        job.deferred_sources = deferred
        storage.save_job(job)

    job_dir = storage.get_job_dir(job_id)
    all_sections: list[Section] = []
    failed_sources: list[dict] = []
    section_offset = 0

    for i, source in enumerate(prioritized):
        url = source.get("url", "")
        title = source.get("title", f"Source {i}")
        source_type = source.get("source_type", "article")

        logger.info(
            "Fetching source %d/%d: %s (%s)",
            i + 1, len(prioritized), title, url,
        )

        try:
            source_dir = job_dir / f"source_{i}"
            source_dir.mkdir(parents=True, exist_ok=True)
            sections, metadata = _normalize_url(url, source_dir)

            if not sections:
                logger.warning("No sections extracted from %s", url)
                failed_sources.append({**source, "error": "no sections extracted"})
                continue

            # Re-index sections with global offset and attach source_ref
            for section in sections:
                section.index = section_offset + section.index
                if not section.source_ref:
                    section.source_ref = SourceRef(
                        source_id=url,
                        source_type=source_type,
                        title=title,
                        url=url,
                        location=f"section {section.index}",
                    )
                else:
                    # Preserve the normalizer's source_ref but ensure title/url
                    section.source_ref.title = title
                    if not section.source_ref.url:
                        section.source_ref.url = url

            all_sections.extend(sections)
            section_offset += len(sections)

            logger.info(
                "Source %d: %d sections extracted (%d with images)",
                i + 1, len(sections),
                sum(1 for s in sections if s.keyframe_paths),
            )

        except Exception as e:
            logger.error("Failed to normalize %s: %s", url, e)
            failed_sources.append({**source, "error": str(e)})

    if not all_sections:
        logger.error("No sections from any source for job %s", job_id)
        return 0

    # Save manifest with all sections
    storage.save_manifest(
        job_id,
        all_sections,
        {
            "title": job.source if job else "Research",
            "source_type": "research",
            "total_sections": len(all_sections),
            "sources_processed": len(prioritized) - len(failed_sources),
            "sources_failed": len(failed_sources),
            "pipeline_version": "research-v1",
        },
    )

    # Split sections into large (needs refinement) and small (direct pipeline)
    # Threshold: sections over 3000 chars get REFINE_SCENES to break into sub-sections
    REFINE_THRESHOLD = 3000
    large_sections = [s for s in all_sections if len(s.transcript) > REFINE_THRESHOLD]
    small_sections = [s for s in all_sections if len(s.transcript) <= REFINE_THRESHOLD]

    created = []

    # Large sections → REFINE_SCENES (agent will break them into sub-sections)
    for section in large_sections:
        task = queue.create_task(
            job_id,
            TaskType.REFINE_SCENES,
            section_index=section.index,
            context={
                "chunk_index": section.index,
                "frame_paths": section.keyframe_paths,
                "transcript": section.transcript,
                "timestamp_range": [section.start, section.end],
            },
        )
        created.append(task)

    # Small sections → direct SUMMARIZE_TRANSCRIPT (+ ANALYZE_FRAMES if images)
    if small_sections:
        small_dicts = [
            {
                "index": s.index,
                "frame_paths": s.keyframe_paths,
                "transcript": s.transcript,
                "timestamp_range": [s.start, s.end],
            }
            for s in small_sections
        ]
        has_images = any(s.keyframe_paths for s in small_sections)
        created.extend(
            scheduler.spawn_initial_tasks(
                job_id, small_dicts, text_only=not has_images,
            )
        )

    logger.info(
        "Research job %s: %d sections (%d refine, %d direct) from %d sources, "
        "%d tasks spawned, %d sources failed",
        job_id, len(all_sections), len(large_sections), len(small_sections),
        len(prioritized), len(created), len(failed_sources),
    )

    return len(created)
