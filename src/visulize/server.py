"""Visulize MCP server -- video-to-knowledge processing with process tracking."""

from __future__ import annotations

import atexit
import os
import sys
import logging
import concurrent.futures
import threading
import asyncio
from pathlib import Path

from mcp.server.fastmcp import FastMCP

from visulize.storage import Storage
from visulize.work.models import Job, JobStatus, TaskType, TaskStatus
from visulize.work.queue import WorkQueue
from visulize.work.executor import (
    BACKEND_NAMES,
    DEFAULT_CONCURRENCY,
    DEFAULT_TIMEOUT_SECONDS,
    JobAutoRunner,
    make_backend,
)
from visulize.pipeline.annotate import draw_annotations
from visulize.pipeline.ocr import extract_text
from visulize.export.summary import compile_summary
from visulize.export.instructions import compile_instructions
from visulize.export.skill import compile_skill
from visulize.process_registry import init_registry, get_registry

logging.basicConfig(level=logging.INFO, stream=sys.stderr)
logger = logging.getLogger("visulize")

mcp = FastMCP("visulize")
_max_workers = int(os.environ.get("VISULIZE_MAX_WORKERS", "8"))
_executor = concurrent.futures.ThreadPoolExecutor(max_workers=_max_workers)

DATA_DIR = Path(os.environ.get("VISULIZE_DATA_DIR", "./data"))

# Initialize process registry + recover stale jobs from previous crashes
_registry = init_registry(data_dir=DATA_DIR)
_startup_storage = Storage(data_dir=DATA_DIR)
_recovered = _registry.recover_stale_jobs(_startup_storage)
if _recovered:
    logger.info("Recovered %d stale jobs on startup: %s", len(_recovered), _recovered)
del _startup_storage, _recovered


def _get_storage() -> Storage:
    return Storage(data_dir=DATA_DIR)


def _validate_path_in_data_dir(path: str | Path) -> Path:
    """Resolve *path* and verify it lives inside DATA_DIR.

    Prevents path-traversal attacks where an agent (or prompt injection) passes
    an arbitrary filesystem path to a frame/file tool.  Symlinks are resolved
    before comparison, so a symlink pointing outside DATA_DIR is rejected.

    Raises
    ------
    ValueError
        If *path* resolves to a location outside DATA_DIR.
    """
    resolved = Path(path).resolve()
    data_dir_resolved = DATA_DIR.resolve()
    try:
        resolved.relative_to(data_dir_resolved)
    except ValueError:
        raise ValueError(
            f"Path {path!r} is outside the allowed data directory. "
            "Only paths within VISULIZE_DATA_DIR are permitted."
        )
    return resolved


def _auto_title(source: str, mode: str) -> str:
    """Generate a human-readable title from the source string."""
    if mode == "research":
        # Truncate long research topics
        title = source.strip()
        if len(title) > 80:
            title = title[:77] + "..."
        return title
    if mode == "video":
        # Use filename or last URL segment
        from pathlib import PurePosixPath
        if source.startswith(("http://", "https://")):
            path = PurePosixPath(source.split("?")[0].split("#")[0])
            return path.stem or source[:80]
        return Path(source).stem
    # direct mode: PDF/web/text
    if source.startswith(("http://", "https://")):
        from pathlib import PurePosixPath
        path = PurePosixPath(source.split("?")[0].split("#")[0])
        return path.stem or source[:80]
    return Path(source).stem


# --- Handler Logic (testable without MCP transport) ---


def _handle_get_job_status(job_id: str, storage: Storage) -> dict:
    job = storage.load_job(job_id)
    if job is None:
        return {"error": f"Job {job_id} not found"}
    queue = WorkQueue(storage)
    counts = queue.get_counts(job_id)
    result = {
        "job_id": job.id,
        "title": job.title,
        "status": str(job.status),
        "progress": job.progress,
        "error": job.error,
        "tasks": counts,
    }
    if job.highres_chunks is not None:
        result["highres_chunks"] = job.highres_chunks
    runner = _auto_runners.get(job_id)
    if runner is not None:
        result["auto_execute"] = runner.stats.to_dict()
    return result


# --- Built-in executor (server runs its own tasks) ---

_auto_runners: dict[str, JobAutoRunner] = {}
_auto_runners_lock = threading.Lock()


def _handle_start_auto_runner(
    job_id: str,
    storage: Storage,
    executor: str,
    model: str | None = None,
    concurrency: int | None = None,
    timeout: float | None = None,
    *,
    start_thread: bool = True,
) -> dict:
    """Start (or report) the in-process runner that executes this job's tasks."""
    job = storage.load_job(job_id)
    if job is None:
        return {"error": f"Job {job_id} not found"}
    with _auto_runners_lock:
        existing = _auto_runners.get(job_id)
        if existing is not None and existing.running:
            return {"job_id": job_id, "already_running": True, **existing.stats.to_dict()}
        try:
            backend = make_backend(executor, model)
        except ValueError as exc:
            return {"error": str(exc)}
        runner = JobAutoRunner(
            job_id,
            storage,
            backend,
            storage.job_lock(job_id),
            concurrency=concurrency or DEFAULT_CONCURRENCY,
            timeout=timeout or DEFAULT_TIMEOUT_SECONDS,
            pipeline_done=lambda: not _registry.is_pipeline_active(job_id),
            on_complete=lambda jid: _handle_export_artifacts(jid, storage).get("files"),
        )
        _auto_runners[job_id] = runner
    if start_thread:
        threading.Thread(target=runner.run, name=f"auto-runner-{job_id}", daemon=True).start()
    logger.info("Auto-execute started for job %s with %s (model=%s)", job_id, executor, model)
    return {"job_id": job_id, "already_running": False, **runner.stats.to_dict()}


def _handle_resume_job(job_id: str, storage: Storage) -> dict:
    """Run a failed or interrupted job's pipeline from where it stopped."""
    from visulize.pipeline.runner import resume_pipeline

    job = storage.load_job(job_id)
    if job is None:
        return {"error": f"Job {job_id} not found"}
    if _registry.is_pipeline_active(job_id):
        return {"error": f"Job {job_id} is still in its download/extract pipeline"}
    if job.status != JobStatus.ERROR:
        return {"error": f"Job {job_id} has not failed (status {job.status}); use run_job to run its tasks"}
    if job.options.get("mode", "video") != "video":
        return {"error": f"Job {job_id} is not a video job; submit it again"}
    future = _executor.submit(
        resume_pipeline, job_id, storage,
        on_started=lambda: _start_auto_runner_from_options(job_id, storage, job.options),
    )
    _registry.register_pipeline(job_id, future)
    return {"job_id": job_id, "status": "resuming", "previous_error": job.error}


def _handle_stop_auto_runner(job_id: str) -> dict:
    runner = _auto_runners.get(job_id)
    if runner is None:
        return {"job_id": job_id, "stopped": False, "reason": "no auto-runner for this job"}
    runner.stop()
    return {"job_id": job_id, "stopped": True, **runner.stats.to_dict()}


def _start_auto_runner_from_options(job_id: str, storage: Storage, options: dict) -> dict | None:
    executor = options.get("auto_execute")
    if not executor:
        return None
    return _handle_start_auto_runner(
        job_id, storage, executor,
        model=options.get("executor_model"),
        concurrency=options.get("executor_concurrency"),
        timeout=options.get("executor_timeout"),
    )


def _stop_all_auto_runners() -> None:
    for runner in list(_auto_runners.values()):
        runner.stop()


atexit.register(_stop_all_auto_runners)


def _handle_list_jobs(storage: Storage) -> list[dict]:
    jobs = storage.list_jobs()
    return [
        {
            "job_id": j.id,
            "title": j.title,
            "source": j.source,
            "status": str(j.status),
            "progress": j.progress,
        }
        for j in jobs
    ]


def _handle_poll_work(job_id: str, limit: int, storage: Storage, compact: bool = False, claim_timeout_minutes: float = 0) -> dict:
    with storage.job_lock(job_id):
        queue = WorkQueue(storage)
        tasks = queue.poll(job_id, limit=limit, claim_timeout_minutes=claim_timeout_minutes)

    if compact:
        task_list = [
            {"id": t.id, "type": t.type.value if hasattr(t.type, "value") else str(t.type),
             "section_index": t.section_index, "status": t.status.value}
            for t in tasks
        ]
    else:
        task_list = [t.to_dict() for t in tasks]

    # Build section-based groups
    groups: dict[str, list[str]] = {}
    for t in tasks:
        if t.section_index is not None:
            key = str(t.section_index)
            if key not in groups:
                groups[key] = []
            groups[key].append(t.id)

    return {"tasks": task_list, "groups": groups}


def _handle_claim_task(task_id: str, job_id: str, storage: Storage, compact: bool = False, agent_model: str | None = None) -> dict:
    with storage.job_lock(job_id):
        queue = WorkQueue(storage)
        task = queue.claim(task_id, job_id, agent_model=agent_model)
        if compact:
            return {
                "id": task.id,
                "type": task.type.value if hasattr(task.type, "value") else str(task.type),
                "section_index": task.section_index,
                "status": task.status.value,
            }
        return task.to_dict()


def _handle_batch_claim(task_ids: list[str], job_id: str, storage: Storage, compact: bool = False, agent_model: str | None = None) -> list[dict]:
    with storage.job_lock(job_id):
        queue = WorkQueue(storage)
        claimed = queue.batch_claim(task_ids, job_id, agent_model=agent_model)
        if compact:
            return [
                {"id": t.id, "type": t.type.value if hasattr(t.type, "value") else str(t.type),
                 "section_index": t.section_index, "status": t.status.value}
                for t in claimed
            ]
        return [t.to_dict() for t in claimed]


def _handle_submit_result(
    task_id: str, job_id: str, result: dict, storage: Storage
) -> dict:
    with storage.job_lock(job_id):
        from visulize.work.orchestrator import TaskOrchestrator
        orchestrator = TaskOrchestrator.from_storage(storage)
        response = orchestrator.submit_result(task_id, job_id, result)
        if response.get("validation_warnings"):
            logger.warning(
                "Validation warnings for task %s: %s",
                task_id, response["validation_warnings"],
            )
        return response


def _handle_fail_task(
    task_id: str, job_id: str, reason: str, storage: Storage
) -> dict:
    queue = WorkQueue(storage)
    queue.fail(task_id, job_id, reason=reason)
    return {"status": "failed", "task_id": task_id}


def _handle_unclaim_task(task_id: str, job_id: str, storage: Storage) -> dict:
    queue = WorkQueue(storage)
    queue.unclaim(task_id, job_id)
    return {"status": "unclaimed", "task_id": task_id}


def _handle_batch_unclaim(task_ids: list[str], job_id: str, storage: Storage) -> dict:
    with storage.job_lock(job_id):
        queue = WorkQueue(storage)
        unclaimed = queue.batch_unclaim(task_ids, job_id)
        return {
            "unclaimed": len(unclaimed),
            "task_ids": [t.id for t in unclaimed],
        }


def _handle_batch_submit(
    submissions: list[dict], job_id: str, storage: Storage
) -> dict:
    with storage.job_lock(job_id):
        from visulize.work.orchestrator import TaskOrchestrator
        orchestrator = TaskOrchestrator.from_storage(storage)
        return orchestrator.batch_submit(submissions, job_id)


_MAX_POLL_RESPONSE_CHARS = 200_000


def _truncate_poll_response(response: dict, max_chars: int = _MAX_POLL_RESPONSE_CHARS) -> dict:
    """If response exceeds max_chars, progressively strip context from tasks."""
    import json
    serialized = json.dumps(response, default=str)
    if len(serialized) <= max_chars:
        return response

    # Phase 1: Strip context payloads, keep keys list
    for task in response.get("tasks", []):
        if "context" in task:
            ctx_keys = list(task["context"].keys()) if isinstance(task["context"], dict) else []
            task["context"] = {"_truncated": True, "keys": ctx_keys}

    serialized = json.dumps(response, default=str)
    if len(serialized) <= max_chars:
        return response

    # Phase 2: Remove context entirely
    for task in response.get("tasks", []):
        task.pop("context", None)

    return response


def _handle_poll_and_claim(
    job_id: str, limit: int, storage: Storage, compact: bool = False,
    claim_timeout_minutes: float = 0, agent_model: str | None = None,
) -> dict:
    with storage.job_lock(job_id):
        queue = WorkQueue(storage)
        claimed = queue.poll_and_claim(
            job_id, limit=limit, claim_timeout_minutes=claim_timeout_minutes,
            agent_model=agent_model,
        )

    if compact:
        task_list = [
            {"id": t.id, "type": t.type.value if hasattr(t.type, "value") else str(t.type),
             "section_index": t.section_index, "status": t.status.value}
            for t in claimed
        ]
    else:
        task_list = [t.to_dict() for t in claimed]

    groups: dict[str, list[str]] = {}
    for t in claimed:
        if t.section_index is not None:
            key = str(t.section_index)
            if key not in groups:
                groups[key] = []
            groups[key].append(t.id)

    return _truncate_poll_response({"tasks": task_list, "groups": groups})


def _handle_revert_task(
    task_id: str, job_id: str, cascade: bool, storage: Storage,
) -> dict:
    with storage.job_lock(job_id):
        queue = WorkQueue(storage)
        reverted = queue.revert_task(task_id, job_id)

        deleted_ids = []
        if cascade:
            tasks = storage.load_tasks(job_id)
            downstream = [t for t in tasks if task_id in (t.depends_on or [])]
            for dt in downstream:
                dt.status = TaskStatus.FAILED
                dt.error = f"Cascade-reverted: parent {task_id} was reverted"
                storage.update_task(job_id, dt)
                deleted_ids.append(dt.id)

        return {
            "status": "reverted",
            "task_id": task_id,
            "cascade_affected": deleted_ids,
        }


def _handle_rerun_stage(job_id: str, stage: str, storage: Storage) -> dict:
    """Replace a finished stage and everything built on it with freshly spawned tasks.

    Used after a prompt change: the old tasks go to superseded_tasks.json, the
    stage is spawned again from its (unchanged) inputs with the current schema,
    and downstream stages cascade from it as usual.
    """
    from visulize.work.scheduler import RERUNNABLE_STAGES, Scheduler, rerun_task_ids

    allowed = [s.value for s in RERUNNABLE_STAGES]
    try:
        task_type = TaskType(stage)
    except ValueError:
        return {"error": f"Unknown stage '{stage}'. Rerunnable stages: {allowed}"}
    if task_type not in RERUNNABLE_STAGES:
        return {"error": f"Stage '{stage}' cannot be rerun. Rerunnable stages: {allowed}"}
    if storage.load_job(job_id) is None:
        return {"error": f"Job {job_id} not found"}

    with storage.job_lock(job_id):
        tasks = storage.load_tasks(job_id)
        # Equations may never have been extracted at all; that is a reason to rerun them.
        if task_type != TaskType.EXTRACT_EQUATIONS and not any(t.type == task_type for t in tasks):
            return {"error": f"Job {job_id} has no {stage} task to rerun"}
        replaced_ids = rerun_task_ids(tasks, task_type)
        replaced = [t for t in tasks if t.id in replaced_ids]
        busy = [t.id for t in replaced if t.status == TaskStatus.CLAIMED]
        if busy:
            return {"error": f"Tasks still claimed, stop the runner first: {busy}"}
        storage.save_tasks(job_id, [t for t in tasks if t.id not in replaced_ids])
        queue = WorkQueue(storage)
        scheduler = Scheduler(queue, storage)
        queue.set_scheduler(scheduler)
        spawned = scheduler.respawn_stage(job_id, task_type)
        if not spawned:
            storage.save_tasks(job_id, tasks)
            return {
                "error": (
                    f"No new {stage} task could be spawned, so nothing was changed: its inputs "
                    "are incomplete, or this job takes another path (e.g. per-section "
                    "operations instead of extract_operations)."
                )
            }
        storage.archive_tasks(job_id, replaced, reason=f"rerun_stage {stage}")

    return {
        "job_id": job_id,
        "stage": stage,
        "replaced": [{"id": t.id, "type": t.type.value} for t in replaced],
        "spawned": [{"id": t.id, "type": t.type.value} for t in spawned],
    }


def _repair_blocked(job_id: str, storage: Storage) -> dict | None:
    """Why this job cannot be repaired now, or None."""
    if storage.load_job(job_id) is None:
        return {"error": f"Job {job_id} not found"}
    runner = _auto_runners.get(job_id)
    if runner is not None and runner.running:
        return {"error": f"Job {job_id} has a running executor, stop it first"}
    if _registry.is_pipeline_active(job_id):
        return {"error": f"Job {job_id} is still in its download/extract pipeline"}
    return None


def _replace_job_stages(job_id: str, storage: Storage, section_indices, respawn, reason: str) -> dict:
    """Replace the job-wide stages, and these sections' frame-built tasks, by what *respawn* creates.

    *respawn* gets a Scheduler. When it creates nothing the job is left as it was.
    Returns the replaced and spawned tasks, or an error.
    """
    from visulize.work.scheduler import Scheduler, frame_rerun_task_ids

    with storage.job_lock(job_id):
        tasks = storage.load_tasks(job_id)
        replaced_ids = frame_rerun_task_ids(tasks, section_indices)
        replaced = [t for t in tasks if t.id in replaced_ids]
        busy = [t.id for t in replaced if t.status == TaskStatus.CLAIMED]
        if busy:
            return {"error": f"Tasks still claimed, stop the runner first: {busy}"}
        storage.save_tasks(job_id, [t for t in tasks if t.id not in replaced_ids])
        queue = WorkQueue(storage)
        scheduler = Scheduler(queue, storage)
        queue.set_scheduler(scheduler)
        spawned = respawn(scheduler)
        if not spawned:
            storage.save_tasks(job_id, tasks)
            return {"replaced": [], "spawned": []}
        storage.archive_tasks(job_id, replaced, reason=reason)
    return {"replaced": replaced, "spawned": spawned}


def _repair_report(job_id: str, sections, outcome: dict) -> dict:
    return {
        "job_id": job_id,
        "repaired_sections": sorted(sections),
        "replaced": len(outcome["replaced"]),
        "spawned": [
            {"id": t.id, "type": t.type.value, "section_index": t.section_index} for t in outcome["spawned"]
        ],
    }


def _handle_repair_keyframes(job_id: str, storage: Storage) -> dict:
    """Extract missing keyframes again and redo everything built on those sections.

    For jobs whose sections have empty keyframe folders. Each repaired section
    gets a new analyze_frames task; its frame-built tasks and every job-wide
    stage are replaced (kept in superseded_tasks.json) and cascade again.
    """
    from visulize.pipeline.runner import reextract_missing_keyframes

    blocked = _repair_blocked(job_id, storage)
    if blocked:
        return blocked
    frames = reextract_missing_keyframes(job_id, storage)
    if not frames:
        return {"job_id": job_id, "repaired_sections": [], "note": "No section was missing keyframes."}
    outcome = _replace_job_stages(
        job_id, storage, frames.keys(), lambda s: s.respawn_visual_sections(job_id, frames), "repair_keyframes",
    )
    if "error" in outcome:
        return outcome
    if not outcome["spawned"]:
        return {"error": "No analyze_frames task could be spawned, so nothing was changed."}
    return {**_repair_report(job_id, frames, outcome), "frames": sum(len(v) for v in frames.values())}


def _handle_repair_sections(job_id: str, storage: Storage) -> dict:
    """Create the section tasks a job lost, and redo the job-wide stages with them.

    For jobs where a section has its inputs but no summary, annotation or
    operations task, so the documents were compiled without it.
    """
    blocked = _repair_blocked(job_id, storage)
    if blocked:
        return blocked
    outcome = _replace_job_stages(
        job_id, storage, (), lambda s: s.respawn_lost_section_tasks(job_id), "repair_sections",
    )
    if "error" in outcome:
        return outcome
    if not outcome["spawned"]:
        return {"job_id": job_id, "repaired_sections": [], "note": "No section was missing a task."}
    sections = {t.section_index for t in outcome["spawned"] if t.section_index is not None}
    return _repair_report(job_id, sections, outcome)


def _handle_release_task(
    task_id: str, job_id: str, storage: Storage,
    permanent: bool = False, reason: str = "",
) -> dict:
    queue = WorkQueue(storage)
    if permanent:
        queue.fail(task_id, job_id, reason=reason or "Released permanently", permanent=True)
        return {"status": "failed", "task_id": task_id}
    else:
        queue.unclaim(task_id, job_id)
        return {"status": "unclaimed", "task_id": task_id}


def _select_fields(task_dict: dict, fields: list[str]) -> dict:
    """Return a task dict with only the requested context fields."""
    result = {
        k: task_dict[k]
        for k in ("id", "type", "section_index", "status", "result_schema", "result")
        if k in task_dict
    }
    ctx = task_dict.get("context", {})
    if not isinstance(ctx, dict):
        result["context"] = ctx
        return result
    filtered_ctx: dict = {}
    for field in fields:
        if "." in field:
            parent, child = field.split(".", 1)
            if parent in ctx and isinstance(ctx[parent], dict):
                filtered_ctx.setdefault(parent, {})[child] = ctx[parent].get(child)
        elif field in ctx:
            filtered_ctx[field] = ctx[field]
    result["context"] = filtered_ctx
    return result


def _handle_get_task(
    task_id: str, job_id: str, storage: Storage,
    compact: bool = False, fields: list[str] | None = None,
) -> dict:
    queue = WorkQueue(storage)
    task = queue.get_task(task_id, job_id)
    if task is None:
        return {"error": f"Task {task_id} not found"}
    if compact:
        return {
            "id": task.id,
            "type": task.type.value if hasattr(task.type, "value") else str(task.type),
            "section_index": task.section_index,
            "status": task.status.value,
        }
    task_dict = task.to_dict()
    if fields:
        return _select_fields(task_dict, fields)
    return task_dict


def _handle_search_tasks(
    job_id: str,
    storage: Storage,
    status: str | None = None,
    task_type: str | None = None,
    section_index: int | None = None,
    compact: bool = False,
    task_id: str | None = None,
) -> list[dict]:
    queue = WorkQueue(storage)
    return queue.search_tasks(
        job_id, status=status, task_type=task_type,
        section_index=section_index, compact=compact,
        task_id=task_id,
    )


def _handle_get_manifest(job_id: str, storage: Storage) -> dict:
    manifest = storage.load_manifest(job_id)
    if manifest is None:
        return {"error": f"Manifest for job {job_id} not found"}
    return manifest


def _handle_export_artifacts(job_id: str, storage: Storage) -> dict:
    job_dir = storage.get_job_dir(job_id)
    output_dir = job_dir / "output"
    output_dir.mkdir(exist_ok=True)

    tasks = storage.load_tasks(job_id)

    # Prefer COMPILE_DOCUMENTS if available (new cascade)
    compile_docs_task = next(
        (t for t in tasks if t.type == TaskType.COMPILE_DOCUMENTS and t.status == TaskStatus.COMPLETED),
        None,
    )
    if compile_docs_task:
        from visulize.export.documents import compile_knowledge_doc, compile_skill_doc, _normalize_compile_documents_result
        ctx = compile_docs_task.context
        # Try using the agent's synthesized result first
        if compile_docs_task.result:
            result_ctx = _normalize_compile_documents_result(
                compile_docs_task.result, ctx
            )
            if result_ctx is not None:
                ctx = result_ctx

        # Reconstruct sections for export when pyramid path omitted them
        if not ctx.get("sections"):
            annotate_tasks = [
                t for t in tasks
                if t.type == TaskType.ANNOTATE_SECTION
                and t.status == TaskStatus.COMPLETED
            ]
            if annotate_tasks:
                sections_data = []
                for at in sorted(annotate_tasks, key=lambda t: t.section_index or 0):
                    sections_data.append({
                        "section_index": at.section_index,
                        "keyframe_paths": at.context.get("frame_paths", []),
                        "analysis": at.context.get("analysis"),
                        "summary": at.context.get("summary"),
                        "annotations": at.result,
                    })
                ctx["sections"] = sections_data

        # Load topic index for canonical technique mapping
        topic_idx = storage.load_topic_index(job_id)
        if topic_idx is not None:
            ctx["topic_index"] = topic_idx.to_dict()

        # Inject node graph diagrams from completed analyze_node_graph tasks
        node_graph_tasks = [
            t for t in tasks
            if t.type == TaskType.ANALYZE_NODE_GRAPH
            and t.status == TaskStatus.COMPLETED
            and t.result
        ]
        if node_graph_tasks:
            ctx["node_graphs"] = {
                t.section_index: t.result
                for t in node_graph_tasks
            }

        # Inject code blocks from completed extract_code_blocks tasks
        code_block_tasks = [
            t for t in tasks
            if t.type == TaskType.EXTRACT_CODE_BLOCKS
            and t.status == TaskStatus.COMPLETED
            and t.result
        ]
        if code_block_tasks:
            ctx["code_blocks"] = {
                t.section_index: t.result
                for t in code_block_tasks
            }

        # Inject equations from completed extract_equations tasks (on-screen and
        # transcript extractions of a section merged into one entry)
        from visulize.work.scheduler import equations_by_section
        equations = equations_by_section(tasks)
        if equations:
            ctx["equations"] = equations

        # Inject shader math from completed derive_shader_math tasks
        shader_math_tasks = [
            t for t in tasks
            if t.type == TaskType.DERIVE_SHADER_MATH
            and t.status == TaskStatus.COMPLETED
            and t.result
        ]
        if shader_math_tasks:
            ctx["shader_math"] = {
                t.section_index: t.result
                for t in shader_math_tasks
            }

        knowledge_path = compile_knowledge_doc(ctx, output_dir)
        skill_path = compile_skill_doc(ctx, output_dir)

        # Build search index sidecar
        from visulize.export.search_index import build_search_index
        topic_idx_data = ctx.get("topic_index", {})
        video_title = ctx.get("video_meta", {}).get("title", "") or ctx.get("title", "") or ""
        build_search_index(job_dir, job_id, video_title, topic_idx_data)

        files = {
            "summary": str(knowledge_path),
            "instructions": str(knowledge_path),
            "skill": str(skill_path),
            "search_index": str(output_dir / "search_index.json"),
        }

        # Include operations.json — prefer CONSOLIDATE_OPERATIONS (new per-section path),
        # fall back to legacy global EXTRACT_OPERATIONS.
        co_task = next(
            (t for t in tasks if t.type == TaskType.CONSOLIDATE_OPERATIONS and t.status == TaskStatus.COMPLETED),
            None,
        )
        eo_task = next(
            (t for t in tasks if t.type == TaskType.EXTRACT_OPERATIONS and t.status == TaskStatus.COMPLETED),
            None,
        )
        ops_source = co_task if (co_task and co_task.result) else eo_task
        if ops_source and ops_source.result:
            from visulize.export.operations import compile_operations
            ops_path = compile_operations(ops_source.result, output_dir)
            files["operations"] = str(ops_path)

        # Compute and save pipeline timing to manifest
        from visulize.pipeline.timing import compute_pipeline_timing
        import json as _json
        timing = compute_pipeline_timing(tasks)
        manifest = storage.load_manifest(job_id) or {}
        manifest["pipeline_timing"] = timing
        (job_dir / "manifest.json").write_text(_json.dumps(manifest, indent=2, default=str))

        return {"files": files}

    # Fallback: legacy export from compile_summary
    manifest = storage.load_manifest(job_id) or {}
    video_meta = manifest.get("video_meta", {})

    compile_task = next(
        (t for t in tasks if t.type == TaskType.COMPILE_SUMMARY and t.status == TaskStatus.COMPLETED),
        None,
    )
    sections_data = compile_task.context.get("sections", []) if compile_task else []
    summary_text = ""
    if compile_task and compile_task.result:
        summary_text = compile_task.result.get("compiled_summary", "")

    summary_path = compile_summary(sections_data, video_meta, output_dir / "summary.md")
    instructions_path = compile_instructions(sections_data, video_meta, output_dir / "instructions.md")
    skill_path = compile_skill(sections_data, video_meta, summary_text, output_dir / "skill.md")

    # Compute and save pipeline timing to manifest
    from visulize.pipeline.timing import compute_pipeline_timing
    import json as _json
    timing = compute_pipeline_timing(tasks)
    manifest["pipeline_timing"] = timing
    (job_dir / "manifest.json").write_text(_json.dumps(manifest, indent=2, default=str))

    return {
        "files": {
            "summary": str(summary_path),
            "instructions": str(instructions_path),
            "skill": str(skill_path),
        }
    }


def _build_synthesis_search_index(storage: Storage, slug: str, topic: str) -> None:
    """Build search_index.json for a synthesis document."""
    from visulize.export.search_index import build_search_index
    import shutil

    syn_dir = storage.synthesis_dir / slug
    tmp_output = syn_dir / "output"
    tmp_output.mkdir(exist_ok=True)

    # The index builder expects knowledge.md in output/
    doc_path = syn_dir / "synthesis.md"
    if doc_path.exists():
        shutil.copy2(doc_path, tmp_output / "knowledge.md")

    build_search_index(syn_dir, f"synthesis:{slug}", f"Synthesis: {topic}", {})

    # Move index to topic dir root (synthesis layout)
    idx_src = tmp_output / "search_index.json"
    if idx_src.exists():
        shutil.move(str(idx_src), str(syn_dir / "search_index.json"))

    # Clean up temp output dir
    for f in tmp_output.iterdir():
        f.unlink()
    tmp_output.rmdir()


# --- MCP Tool Definitions ---


def _video_key(source: str) -> str:
    """What makes two submissions the same video: its id, whatever form the URL takes."""
    from urllib.parse import urlparse
    from visulize.pipeline.acquire import extract_video_id
    from visulize.pipeline.normalizers import YOUTUBE_HOSTS

    video_id = extract_video_id(source)
    if video_id is None:
        return str(Path(source).resolve())
    host = urlparse(source).hostname or ""
    return f"{'youtube' if host in YOUTUBE_HOSTS else host}:{video_id}"


def _find_video_job(source: str, storage: Storage) -> Job | None:
    """The existing job for this video: a finished one first, then an active, then a failed one."""
    key = _video_key(source)
    jobs = [
        j for j in storage.list_jobs()
        if j.options.get("mode", "video") == "video" and _video_key(j.source) == key
    ]
    rank = {JobStatus.READY: 2, JobStatus.ERROR: 0}
    return max(jobs, key=lambda j: (rank.get(j.status, 1), j.updated_at), default=None)


def _handle_submit(
    source: str, mode: str, options: dict, title: str | None, storage: Storage, *, force_new: bool = False,
) -> dict:
    """Create a job and start its pipeline: the only place that does.

    A video that already has a job is not processed again unless *force_new*: the
    existing job is reported, whatever its state, and nothing is started.
    """
    from visulize.pipeline.research_runner import run_direct_normalize, start_research_pipeline
    from visulize.pipeline.runner import run_progressive_pipeline

    if mode == "video" and not force_new:
        existing = _find_video_job(source, storage)
        if existing is not None:
            return {
                **_handle_get_job_status(existing.id, storage),
                "existing_job": True,
                "note": (
                    "This video already has a job, so no new one was started. Continue a failed job with "
                    "resume_job, run open tasks with run_job, or pass force_new=true to process it again."
                ),
            }

    title = title or _auto_title(source, mode)
    job = Job.create(source=source, options=options, title=title)
    storage.save_job(job)
    storage.set_job_label(job.id, title)  # readable directory name
    pipeline = {"video": run_progressive_pipeline, "research": start_research_pipeline}.get(mode, run_direct_normalize)
    _registry.register_pipeline(job.id, _executor.submit(pipeline, job.id, storage))
    logger.info("Submitted %s job %s (%s): %s", mode, job.id, title, source)
    response = {"job_id": job.id, "title": title, "mode": mode, "status": str(job.status), "existing_job": False}
    auto = _start_auto_runner_from_options(job.id, storage, options)
    if auto is not None:
        response["auto_execute"] = auto
    return response


@mcp.tool()
async def submit_video(
    url_or_path: str,
    options: dict | None = None,
    preset: str | None = None,
    force_new: bool = False,
) -> dict:
    """Start background video processing, unless this video already has a job.

    Videos are matched by video id, so every URL form of one video counts as the
    same. When a job exists, finished, running or failed, its id and status come
    back with existing_job=true and nothing is started.

    Args:
        url_or_path: YouTube URL or local video file path.
        options: Optional dict with whisper_model, max_frames, chunk_seconds,
                 scene_threshold.  Overrides preset and env defaults.
                 Set auto_execute="claude"|"codex" to have the server run every
                 task itself (optional executor_model, executor_concurrency,
                 executor_timeout); then only get_job_status/export_artifacts
                 are needed.  Env: VISULIZE_AUTO_EXECUTE.
        preset: Named quality preset — "fast", "default", "detailed", or "ultra".
                Merged on top of environment defaults, overridden by explicit options.
        force_new: Process the video again in a new job although one exists.
    """
    from visulize.config import resolve_options

    return _handle_submit(
        url_or_path, "video", resolve_options(options, preset), None, _get_storage(), force_new=force_new,
    )


@mcp.tool()
async def submit_job(
    source: str,
    mode: str = "auto",
    budget: int = 10,
    options: dict | None = None,
    preset: str | None = None,
    title: str | None = None,
    force_new: bool = False,
) -> dict:
    """Start processing any source -- video, PDF, web page, text, or research topic.

    A video that already has a job is not processed again: that job's id and
    status come back with existing_job=true (see submit_video).

    Args:
        source: URL, file path, or topic string for research mode.
        mode: "auto" (detect), "video", "research". Auto: URLs/files normalize, plain strings -> research.
        budget: For research -- max sources to process (default 10).
        options: Optional whisper_model, max_frames, chunk_seconds, scene_threshold.
                 auto_execute="claude"|"codex" makes the server run every task itself.
        preset: Quality preset -- "fast", "default", "detailed", "ultra".
        title: Human-readable job name. Auto-generated from source if omitted.
        force_new: Process a video again in a new job although one exists.
    """
    from visulize.config import resolve_options
    from visulize.pipeline.normalizers import detect_source_type

    if mode == "auto":
        source_type = detect_source_type(source)
        if source_type == "topic":
            mode = "research"
        elif source_type == "video":
            mode = "video"
        else:
            mode = "direct"
    resolved = resolve_options(options, preset)
    resolved["mode"] = mode
    resolved["budget"] = budget

    return _handle_submit(source, mode, resolved, title, _get_storage(), force_new=force_new)


@mcp.tool()
async def run_job(
    job_id: str,
    executor: str = "claude",
    model: str = "",
    concurrency: int = DEFAULT_CONCURRENCY,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> dict:
    """Have the server execute this job's tasks itself, without an outside agent.

    Each ready task is sent to a headless CLI (claude -p or codex exec) with its
    schema prompt and context; the JSON result is validated and submitted, and
    the cascade spawns the next stage.  Runs in the background until the job is
    finished; check progress with get_job_status (field auto_execute).  Use it
    to resume an existing job or one submitted without auto_execute.

    Args:
        job_id: Job to run.
        executor: "claude" or "codex".
        model: Model override for the CLI (job option models.<task_type> still wins).
        concurrency: Tasks run in parallel.
        timeout_seconds: Per-task CLI timeout.
    """
    if executor not in BACKEND_NAMES:
        return {"error": f"Unknown executor {executor!r}. Available: {', '.join(BACKEND_NAMES)}"}
    return _handle_start_auto_runner(
        job_id, _get_storage(), executor, model or None, concurrency, timeout_seconds,
    )


@mcp.tool()
async def resume_job(job_id: str) -> dict:
    """Resume a video job whose download/extract pipeline failed or was interrupted.

    Continues from the last finished step: cached transcripts, finished chunks and
    completed tasks are kept. If the job was submitted with auto_execute, its
    tasks run again too; otherwise use run_job or poll_work. Check get_job_status.

    Args:
        job_id: Job in status "error".
    """
    return _handle_resume_job(job_id, _get_storage())


@mcp.tool()
async def rerun_stage(
    job_id: str,
    stage: str,
    executor: str = "",
    model: str = "",
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> dict:
    """Regenerate one stage of a finished job, and every stage built on it.

    Use after a prompt or schema change. Rerunnable stages: extract_equations
    (on-screen and transcript, for every section), extract_knowledge,
    extract_operations, consolidate_operations, compile_documents. The replaced
    tasks are kept in superseded_tasks.json. Downstream stages cascade from the
    new task, and the job's artifacts are re-exported when it completes.

    Args:
        job_id: Job to update.
        stage: Stage to rerun (see above).
        executor: "claude" or "codex" to run the new tasks now; empty leaves them
            for an agent or a later run_job.
        model: Model override for the executor.
        timeout_seconds: Per-task CLI timeout for the executor.
    """
    if executor and executor not in BACKEND_NAMES:
        return {"error": f"Unknown executor {executor!r}. Available: {', '.join(BACKEND_NAMES)}"}
    storage = _get_storage()
    result = _handle_rerun_stage(job_id, stage, storage)
    if executor and "error" not in result:
        result["auto_execute"] = _handle_start_auto_runner(
            job_id, storage, executor, model or None, None, timeout_seconds,
        )
    return result


@mcp.tool()
async def repair_keyframes(
    job_id: str,
    executor: str = "",
    model: str = "",
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> dict:
    """Re-extract keyframes for sections that have none, and redo their analysis.

    For jobs whose sections have empty keyframe folders (chunked downloads made
    before the chunk-offset fix). Each such section gets new frames and a new
    analyze_frames task; its annotations, equations and operations and every
    job-wide stage are regenerated. Replaced tasks are kept in
    superseded_tasks.json, and the artifacts are re-exported on completion.

    Args:
        job_id: Job to repair.
        executor: "claude" or "codex" to run the new tasks now; empty leaves them
            for an agent or a later run_job.
        model: Model override for the executor.
        timeout_seconds: Per-task CLI timeout for the executor.
    """
    if executor and executor not in BACKEND_NAMES:
        return {"error": f"Unknown executor {executor!r}. Available: {', '.join(BACKEND_NAMES)}"}
    storage = _get_storage()
    result = await asyncio.to_thread(_handle_repair_keyframes, job_id, storage)
    if executor and "error" not in result and result.get("repaired_sections"):
        result["auto_execute"] = _handle_start_auto_runner(
            job_id, storage, executor, model or None, None, timeout_seconds,
        )
    return result


@mcp.tool()
async def repair_sections(
    job_id: str,
    executor: str = "",
    model: str = "",
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> dict:
    """Add section results a finished job is missing, and rebuild its documents with them.

    For jobs that lost tasks: an analyzed section without a summary, a section
    without annotation, or an annotation without operations. Only the missing
    section tasks are created; every job-wide stage is regenerated. Replaced tasks
    are kept in superseded_tasks.json, and the artifacts are re-exported on completion.

    Args:
        job_id: Job to repair.
        executor: "claude" or "codex" to run the new tasks now; empty leaves them
            for an agent or a later run_job.
        model: Model override for the executor.
        timeout_seconds: Per-task CLI timeout for the executor.
    """
    if executor and executor not in BACKEND_NAMES:
        return {"error": f"Unknown executor {executor!r}. Available: {', '.join(BACKEND_NAMES)}"}
    storage = _get_storage()
    result = _handle_repair_sections(job_id, storage)
    if executor and result.get("repaired_sections"):
        result["auto_execute"] = _handle_start_auto_runner(
            job_id, storage, executor, model or None, None, timeout_seconds,
        )
    return result


@mcp.tool()
async def stop_run(job_id: str) -> dict:
    """Stop the server's built-in executor for a job; running CLI calls are killed
    and their tasks return to pending so an agent (or run_job) can pick them up."""
    return _handle_stop_auto_runner(job_id)


@mcp.tool()
async def get_job_status(job_id: str) -> dict:
    """Check video processing progress.

    Args:
        job_id: The job ID returned by submit_video.
    """
    return _handle_get_job_status(job_id, _get_storage())


@mcp.tool()
async def list_jobs() -> list[dict]:
    """List all tracked video processing jobs with status."""
    return _handle_list_jobs(_get_storage())


@mcp.tool()
async def poll_work(job_id: str, limit: int = 5, compact: bool = False, claim_timeout_minutes: float = 30) -> dict:
    """Get pending tasks ready for the agent to work on.

    Returns tasks whose dependencies are satisfied. Does NOT auto-claim.
    Stale claims older than claim_timeout_minutes are auto-reverted to pending.

    Args:
        job_id: The job ID.
        limit: Max number of tasks to return (default 5).
        compact: If true, return only id/type/section_index/status (no context payloads).
        claim_timeout_minutes: Auto-expire claims older than this (minutes). Default 30. Set 0 to disable.
    """
    return _handle_poll_work(job_id, limit, _get_storage(), compact=compact, claim_timeout_minutes=claim_timeout_minutes)


@mcp.tool()
async def claim_task(task_id: str, job_id: str, compact: bool = False, agent_model: str = "") -> dict:
    """Claim a pending task. Returns full task payload with context.

    Args:
        task_id: The task ID to claim.
        job_id: The job this task belongs to.
        compact: If true, return only id/type/section_index/status (no context payloads).
        agent_model: Optional model identifier (e.g., "haiku", "sonnet", "opus", "gemini").
    """
    return _handle_claim_task(task_id, job_id, _get_storage(), compact=compact, agent_model=agent_model or None)


@mcp.tool()
async def batch_claim_tasks(task_ids: list[str], job_id: str, compact: bool = False, agent_model: str = "") -> list[dict]:
    """Claim multiple pending tasks atomically. Returns claimed task payloads.

    Use for batch processing -- claim several tasks at once, then dispatch
    sub-agents to process them in parallel.

    Args:
        task_ids: List of task IDs to claim.
        job_id: The job these tasks belong to.
        compact: If true, return only id/type/section_index/status (no context payloads).
        agent_model: Optional model identifier (e.g., "haiku", "sonnet", "opus", "gemini").
    """
    return _handle_batch_claim(task_ids, job_id, _get_storage(), compact=compact, agent_model=agent_model or None)


@mcp.tool()
async def unclaim_task(task_id: str, job_id: str) -> dict:
    """Manually unclaim a stuck task, reverting it to pending.

    Use when an orchestrator session died and left tasks claimed forever.

    Args:
        task_id: The task ID to unclaim.
        job_id: The job this task belongs to.
    """
    return _handle_unclaim_task(task_id, job_id, _get_storage())


@mcp.tool()
async def batch_unclaim_tasks(task_ids: list[str], job_id: str) -> dict:
    """Unclaim multiple stuck tasks in one call, reverting them to pending.

    Skips tasks that are not currently claimed (no error raised).

    Args:
        task_ids: List of task IDs to unclaim.
        job_id: The job these tasks belong to.
    """
    return _handle_batch_unclaim(task_ids, job_id, _get_storage())


@mcp.tool()
async def revert_task(task_id: str, job_id: str, cascade: bool = False) -> dict:
    """Revert a completed task to pending, clearing its result.

    Args:
        task_id: The task to revert.
        job_id: The job ID.
        cascade: If true, also mark tasks spawned by this one as failed.
    """
    return _handle_revert_task(task_id, job_id, cascade, _get_storage())


@mcp.tool()
async def batch_submit(submissions: list[dict], job_id: str) -> dict:
    """Submit results for multiple tasks in one call. Order matters for dependency chains.

    Each submission triggers scheduler evaluation sequentially, so downstream tasks
    from earlier submissions can be spawned before later ones are processed.

    Args:
        submissions: List of dicts, each with "task_id" and "result" keys.
        job_id: The job ID.
    """
    return _handle_batch_submit(submissions, job_id, _get_storage())


def _parse_batch_file(file_path: str) -> list[dict]:
    """Parse a batch results file. Supports dict {task_id: result} or list [{task_id, result}].

    The file must reside inside DATA_DIR to prevent path-traversal attacks.
    """
    import json
    safe_path = _validate_path_in_data_dir(file_path)
    if not safe_path.exists():
        raise FileNotFoundError(f"Batch file not found: {file_path}")
    data = json.loads(safe_path.read_text())
    if isinstance(data, dict):
        return [{"task_id": tid, "result": result} for tid, result in data.items()]
    elif isinstance(data, list):
        return data
    raise ValueError(f"Unexpected batch file format: {type(data)}")


@mcp.tool()
async def batch_submit_from_file(file_path: str, job_id: str) -> dict:
    """Submit multiple task results from a local JSON file inside the data directory.

    Args:
        file_path: Path to JSON file with results. Must be inside VISULIZE_DATA_DIR.
        job_id: The job ID.
    """
    storage = _get_storage()
    submissions = _parse_batch_file(file_path)
    return _handle_batch_submit(submissions, job_id, storage)


@mcp.tool()
async def poll_and_claim(job_id: str, limit: int = 5, compact: bool = False, claim_timeout_minutes: float = 30, agent_model: str = "") -> dict:
    """Atomically poll for ready tasks and claim them in one call.

    Combines poll_work + claim into a single operation. Returns already-claimed tasks.
    Stale claims older than claim_timeout_minutes are auto-reverted to pending first.

    Args:
        job_id: The job ID.
        limit: Max number of tasks to poll and claim (default 5).
        compact: If true, return only id/type/section_index/status.
        claim_timeout_minutes: Auto-expire claims older than this (minutes). Default 30.
        agent_model: Optional model identifier (e.g., "haiku", "sonnet", "opus", "gemini").
    """
    return _handle_poll_and_claim(job_id, limit, _get_storage(), compact=compact, claim_timeout_minutes=claim_timeout_minutes, agent_model=agent_model or None)


@mcp.tool()
async def release_task(task_id: str, job_id: str, permanent: bool = False, reason: str = "") -> dict:
    """Release a task you can't complete. Reverts to pending or marks as permanently failed.

    Args:
        task_id: The task ID.
        job_id: The job ID.
        permanent: If true, marks the task as failed (terminal). If false (default), reverts to pending.
        reason: Why the task is being released (used when permanent=true).
    """
    return _handle_release_task(task_id, job_id, _get_storage(), permanent=permanent, reason=reason)


@mcp.tool()
async def submit_result(task_id: str, job_id: str, result: dict) -> dict:
    """Submit completed work for a claimed task. May spawn downstream tasks.

    Args:
        task_id: The task ID.
        job_id: The job ID.
        result: The agent's output -- structure depends on task type.
    """
    return _handle_submit_result(task_id, job_id, result, _get_storage())


@mcp.tool()
async def fail_task(task_id: str, job_id: str, reason: str) -> dict:
    """Report that a claimed task could not be completed.

    Args:
        task_id: The task ID.
        job_id: The job ID.
        reason: Why the task failed.
    """
    return _handle_fail_task(task_id, job_id, reason, _get_storage())


@mcp.tool()
async def get_task(task_id: str, job_id: str, compact: bool = False, fields: str = "") -> dict:
    """Get full details of a specific task. Use fields param for selective context retrieval.

    Args:
        task_id: The task ID.
        job_id: The job ID.
        compact: If true, return only id/type/section_index/status (no context/result payloads).
        fields: Comma-separated context field names (e.g. "summary,annotations.key_techniques").
                When provided, only those context fields are returned (reduces payload size).
    """
    parsed_fields = [f.strip() for f in fields.split(",") if f.strip()] if fields else None
    return _handle_get_task(task_id, job_id, _get_storage(), compact=compact, fields=parsed_fields)


@mcp.tool()
async def search_tasks(
    job_id: str,
    status: str | None = None,
    task_type: str | None = None,
    section_index: int | None = None,
    compact: bool = False,
    task_id: str | None = None,
) -> list[dict]:
    """Search tasks by status, type, section index, and/or task ID.

    Use compact=true to get only task IDs/types/status (no large payloads).
    When task_id is provided, returns only the matching task (ignores other filters).

    Args:
        job_id: The job ID.
        status: Filter by status (pending, claimed, completed, failed).
        task_type: Filter by task type (e.g., annotate_section).
        section_index: Filter by section index.
        compact: If true, return only id/type/status/section_index (no context/result).
        task_id: Filter by exact task ID (short-circuits other filters).
    """
    return _handle_search_tasks(
        job_id, _get_storage(),
        status=status, task_type=task_type,
        section_index=section_index, compact=compact,
        task_id=task_id,
    )


@mcp.tool()
async def get_manifest(job_id: str) -> dict:
    """Get the video manifest -- sections, timestamps, frame paths.

    Args:
        job_id: The job ID.
    """
    return _handle_get_manifest(job_id, _get_storage())


@mcp.tool()
async def annotate_frame(frame_path: str, annotations: list[dict]) -> dict:
    """Draw bounding boxes, arrows, highlights, and labels on a frame.

    Args:
        frame_path: Path to the frame image (must be inside VISULIZE_DATA_DIR).
        annotations: List of annotation dicts. Each has "type" (box/arrow/highlight), coordinates, optional "label" and "color".
    """
    safe_path = _validate_path_in_data_dir(frame_path)
    output = draw_annotations(safe_path, annotations)
    return {"annotated_path": str(output)}


@mcp.tool()
async def crop_frame(frame_path: str, x: int, y: int, w: int, h: int) -> dict:
    """Crop a rectangular region from a frame at full resolution.

    Use this to isolate specific areas like node editor regions,
    parameter panels, or individual node clusters.

    Args:
        frame_path: Path to the frame image (must be inside VISULIZE_DATA_DIR).
        x: Left edge of the crop region (pixels).
        y: Top edge of the crop region (pixels).
        w: Width of the crop region (pixels).
        h: Height of the crop region (pixels).
    """
    import cv2
    from visulize.pipeline.frame_ops import crop

    safe_path = _validate_path_in_data_dir(frame_path)
    output = crop(safe_path, x=x, y=y, w=w, h=h)
    img = cv2.imread(str(output))
    dims = [img.shape[1], img.shape[0]] if img is not None else [w, h]
    return {"cropped_path": str(output), "dimensions": dims}


@mcp.tool()
async def grid_split_frame(frame_path: str, rows: int = 2, cols: int = 2) -> dict:
    """Split a frame into a grid of tiles for detailed inspection.

    Useful for dense node graphs where the full frame is too
    information-dense to read labels and parameter values.

    Args:
        frame_path: Path to the frame image (must be inside VISULIZE_DATA_DIR).
        rows: Number of rows in the grid (default 2).
        cols: Number of columns in the grid (default 2).
    """
    from visulize.pipeline.frame_ops import grid_split

    safe_path = _validate_path_in_data_dir(frame_path)
    tiles = grid_split(safe_path, rows=rows, cols=cols)
    return {"tiles": tiles}


@mcp.tool()
async def composite_frame(frame_path: str, operations: list[dict]) -> dict:
    """Apply a chain of visual operations to a frame.

    Each operation is applied in sequence -- the output of one feeds
    into the next.  Use this to produce explanation figures:
    crop a region, then add numbered callouts, then label it.

    Supported operation types:
    - crop: {"type": "crop", "x": int, "y": int, "w": int, "h": int}
    - annotate: {"type": "annotate", "annotations": [{"type": "box", "x": ..., ...}]}
    - numbered_callout: {"type": "numbered_callout", "points": [{"x": int, "y": int, "label": str}]}

    Args:
        frame_path: Path to the source frame (must be inside VISULIZE_DATA_DIR).
        operations: List of operation dicts to apply in sequence.
    """
    from visulize.pipeline.frame_ops import composite as _composite

    safe_path = _validate_path_in_data_dir(frame_path)
    output = _composite(safe_path, operations)
    return {"output_path": str(output), "operations_applied": len(operations)}


@mcp.tool()
async def run_ocr(frame_path: str) -> dict:
    """Run OCR on a video frame to extract visible text.

    Args:
        frame_path: Path to the frame image (must be inside VISULIZE_DATA_DIR).
    """
    safe_path = _validate_path_in_data_dir(frame_path)
    regions = extract_text(safe_path)
    return {"regions": regions}


@mcp.tool()
async def export_artifacts(job_id: str) -> dict:
    """Compile all completed results into summary.md, instructions.md, and skill.md.

    Args:
        job_id: The job ID.
    """
    return _handle_export_artifacts(job_id, _get_storage())


@mcp.tool()
async def search_knowledge(
    query: str,
    corpus: list[str] | None = None,
    job_id: str | None = None,
    verbose: bool = False,
    page: int = 1,
    page_size: int = 10,
) -> dict:
    """Search completed knowledge bases for techniques, skills, and operations.

    Uses four-tier resolution: synthesis documents (Tier 0) → structured topic
    index → tag fuzzy match → full-text keyword search. Synthesis docs are living
    documents refined by agent feedback and ranked above raw job data.

    If a matching synthesis document has accumulated enough unprocessed feedback,
    returns a rewrite_requested response instead of search results. The calling
    agent should rewrite the document, call submit_synthesis(), then re-search.

    Results include a source_type field: "synthesis" for synthesis docs, "job"
    for static job artifacts.

    Args:
        query: Search terms (e.g. "leaf shading", "noise node", "UV unwrapping").
        corpus: Which artifact types to search. Defaults to ["knowledge", "skill"].
            Options: "knowledge" (knowledge.md), "skill" (skill.md), "operations" (operations.json).
        job_id: Search within a specific job. If omitted, searches all completed jobs.
        verbose: If True, include full chunk content in results. Default False returns
            references only (heading, line range, preview, images).
        page: Page number, 1-indexed. Default 1.
        page_size: Results per page. Default 10.
    """
    from visulize.search.engine import search_knowledge as _search

    storage = _get_storage()

    if job_id is not None:
        job_dir = storage.get_job_dir(job_id)
        job_dirs = [job_dir]
    else:
        job_dirs = storage.list_completed_job_dirs()

    if not job_dirs:
        return {"total": 0, "page": page, "page_size": page_size, "results": [],
                "note": "No completed jobs found with exported artifacts."}

    result = _search(
        query,
        job_dirs=job_dirs,
        corpus=corpus,
        verbose=verbose,
        page=page,
        page_size=page_size,
        synthesis_dir=storage.synthesis_dir,
    )

    # Inject agent guidance into normal search responses (not rewrite_requested)
    if "rewrite_requested" not in result:
        has_synthesis = any(
            r.get("source_type") == "synthesis" for r in result.get("results", [])
        )
        result["_agent_guidance"] = {
            "tiers": (
                "Results are ranked by tier: synthesis (4.0, consolidated + corrected) → "
                "structured (3.0, topic index match) → tag_fuzzy (2.0) → fulltext (1.0). "
                "Prefer synthesis-tier results — they incorporate corrections from prior usage."
            ),
            "after_use": (
                "After completing your task using this knowledge, call submit_feedback() "
                "with your original query, which chunks were useful (relevance), "
                "any errors or outdated info you found (corrections), and new insights "
                "from combining sources (synthesis). This improves results for future queries."
            ),
            "verbose_hint": (
                "Set verbose=true to get full chunk content inline. "
                "Without verbose, use file + start_line/end_line to read content directly."
                if not verbose else None
            ),
            "has_synthesis": has_synthesis,
        }

    return result


@mcp.tool()
async def rebuild_search_index(job_id: str) -> dict:
    """Regenerate search_index.json for a completed job without re-exporting.

    Use this to index existing completed jobs that were exported before search
    indexing was added.

    Args:
        job_id: The job ID to rebuild the index for.
    """
    from visulize.export.search_index import build_search_index

    storage = _get_storage()
    job_dir = storage.get_job_dir(job_id)
    if not (job_dir / "output" / "knowledge.md").exists():
        return {"error": f"Job {job_id} has no exported artifacts. Run export_artifacts first."}

    topic_idx = storage.load_topic_index(job_id)
    topic_idx_data = topic_idx.to_dict() if topic_idx is not None else {}

    job = storage.load_job(job_id)
    source = ""
    if job:
        manifest = storage.load_manifest(job_id) or {}
        source = manifest.get("video_meta", {}).get("title", "") or job.source or ""

    index_path = build_search_index(job_dir, job_id, source, topic_idx_data)
    return {"status": "rebuilt", "job_id": job_id, "index_path": str(index_path)}


@mcp.tool()
async def submit_feedback(
    query: str,
    relevance: dict | None = None,
    corrections: str | None = None,
    synthesis: str | None = None,
) -> dict:
    """Submit feedback after using knowledge from search_knowledge.

    Call this after completing a task that used search results. Feedback
    refines synthesis documents over time — corrections fix errors,
    synthesis contributions capture what you learned combining sources.

    Args:
        query: The original search query you used.
        relevance: Map of {chunk_id: true/false} — which results were useful.
        corrections: What was wrong or outdated in the knowledge.
        synthesis: What you learned combining sources for your task.
    """
    from datetime import datetime, timezone
    from visulize.search.topic_matcher import find_matching_topic, should_merge, slugify

    storage = _get_storage()

    feedback_entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "query": query,
        "relevance": relevance,
        "corrections": corrections,
        "synthesis": synthesis,
        "processed": False,
    }

    _feedback_guidance = (
        "Good feedback: mark which chunks you actually used (relevance), "
        "flag outdated info like deprecated APIs or renamed tools (corrections), "
        "and share insights from combining multiple sources (synthesis). "
        "Even partial feedback helps — any field is better than none."
    )

    # Find matching synthesis doc
    existing_topics = storage.list_synthesis_topics()
    match = find_matching_topic(query, existing_topics)

    if match is not None:
        slug = match["slug"]
        storage.append_synthesis_feedback(slug, feedback_entry)
        meta = storage.load_synthesis_meta(slug)
        if meta:
            meta["pending_feedback_count"] = meta.get("pending_feedback_count", 0) + 1
            meta["total_feedbacks"] = meta.get("total_feedbacks", 0) + 1
            if query not in meta.get("source_queries", []):
                meta.setdefault("source_queries", []).append(query)
            storage.save_synthesis_meta(slug, meta)
        return {
            "status": "feedback_recorded", "topic_slug": slug,
            "topic": match.get("topic", ""),
            "_agent_guidance": _feedback_guidance,
        }

    # Check merge candidate
    merge_target = should_merge(query, existing_topics)
    if merge_target is not None:
        slug = merge_target["slug"]
        storage.append_synthesis_feedback(slug, feedback_entry)
        meta = storage.load_synthesis_meta(slug)
        if meta:
            meta["pending_feedback_count"] = meta.get("pending_feedback_count", 0) + 1
            meta["total_feedbacks"] = meta.get("total_feedbacks", 0) + 1
            if query not in meta.get("source_queries", []):
                meta.setdefault("source_queries", []).append(query)
            storage.save_synthesis_meta(slug, meta)
        return {
            "status": "feedback_merged", "topic_slug": slug,
            "topic": merge_target.get("topic", ""),
            "_agent_guidance": _feedback_guidance,
        }

    # No match — create new synthesis topic
    slug = slugify(query)
    from visulize.search.engine import search_knowledge as _search
    job_dirs = storage.list_completed_job_dirs()
    top_results = _search(query, job_dirs=job_dirs, page_size=10, verbose=True) if job_dirs else {"results": []}
    source_jobs = list({r["job_id"] for r in top_results.get("results", [])})

    previews = "\n\n".join(
        f"### {r.get('heading', 'Untitled')} ({r.get('source', '')})\n\n{r.get('content_preview', '')}"
        for r in top_results.get("results", [])[:5]
    )
    stub_doc = (
        f"---\ntopic: {query}\nsources: {source_jobs}\nconfidence: 0.0\n"
        f"last_rewrite: null\nrewrite_count: 0\n---\n\n"
        f"## Overview\n\n*Stub — will be rewritten on first threshold trigger.*\n\n"
        f"## Source Material\n\n{previews}\n"
    )

    meta = {
        "topic": query, "slug": slug,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "last_rewrite": None, "source_jobs": source_jobs,
        "source_queries": [query], "pending_feedback_count": 1,
        "rewrite_threshold": 3, "total_feedbacks": 1,
        "total_reads": 0, "rewrite_count": 0,
    }

    storage.save_synthesis_meta(slug, meta)
    storage.save_synthesis_doc(slug, stub_doc)
    storage.append_synthesis_feedback(slug, feedback_entry)

    # Build search index for the stub
    _build_synthesis_search_index(storage, slug, query)

    return {
        "status": "topic_created", "topic_slug": slug, "topic": query,
        "_agent_guidance": _feedback_guidance,
    }


@mcp.tool()
async def submit_synthesis(topic_slug: str, updated_doc: str) -> dict:
    """Submit a rewritten synthesis document after a rewrite_requested response.

    Call this after rewriting a synthesis doc that search_knowledge flagged
    for rewrite. The updated document replaces the current synthesis.md.

    Args:
        topic_slug: The topic slug from the rewrite_requested response.
        updated_doc: The full rewritten markdown content.
    """
    from datetime import datetime, timezone

    storage = _get_storage()

    meta = storage.load_synthesis_meta(topic_slug)
    if meta is None:
        return {"error": f"Synthesis topic '{topic_slug}' not found."}

    storage.save_synthesis_doc(topic_slug, updated_doc)
    storage.mark_synthesis_feedback_processed(topic_slug)

    meta["pending_feedback_count"] = 0
    meta["rewrite_count"] = meta.get("rewrite_count", 0) + 1
    meta["last_rewrite"] = datetime.now(timezone.utc).isoformat()
    storage.save_synthesis_meta(topic_slug, meta)

    # Rebuild search index
    _build_synthesis_search_index(storage, topic_slug, meta.get("topic", ""))

    return {
        "status": "synthesis_updated",
        "topic_slug": topic_slug,
        "rewrite_count": meta["rewrite_count"],
    }


@mcp.tool()
async def cancel_job(job_id: str) -> dict:
    """Cancel a running pipeline and kill its child processes.

    Stops the background pipeline thread and terminates any ffmpeg/yt-dlp
    subprocesses associated with the job. The job is marked as errored.

    Args:
        job_id: The job ID to cancel.
    """
    result = _registry.cancel_job(job_id)
    result["auto_execute"] = _handle_stop_auto_runner(job_id)
    # Mark the job as errored
    storage = _get_storage()
    job = storage.load_job(job_id)
    if job is not None and job.status not in (JobStatus.READY, JobStatus.ERROR):
        job.update_status(JobStatus.ERROR)
        job.error = "Cancelled by user"
        storage.save_job(job)
        result["job_status"] = "error"
    return result


@mcp.tool()
async def server_health() -> dict:
    """Check server health: active pipelines, tracked child processes, uptime."""
    return _registry.get_health()


def _handle_distill_collection(
    job_ids: list[str],
    goal: str,
    storage: Storage,
    *,
    slug: str = "",
    executor: str = "claude",
    model: str | None = None,
    reuse_catalog: bool = False,
    start_thread: bool = True,
) -> dict:
    from visulize.distill import _slug, distill_collection

    if not job_ids:
        return {"error": "job_ids is empty"}
    if not goal.strip():
        return {"error": "goal is empty: say what the skill is for"}
    missing = [j for j in job_ids if storage.load_job(j) is None]
    if missing:
        return {"error": f"Jobs not found: {missing}"}
    try:
        backend = make_backend(executor, model)
    except ValueError as exc:
        return {"error": str(exc)}
    slug = _slug(slug or goal)
    current = storage.load_synthesis_meta(slug) or {}
    if current.get("kind") == "distillation" and current.get("state") == "running":
        return {"error": f"Distillation '{slug}' is already running"}

    def run() -> None:
        try:
            distill_collection(
                storage, job_ids, goal, backend, slug=slug, model=model, reuse_catalog=reuse_catalog,
            )
        except Exception:
            logger.exception("Distillation %s failed", slug)

    if start_thread:
        threading.Thread(target=run, name=f"distill-{slug}", daemon=True).start()
    return {"status": "started", "slug": slug, "sources": len(job_ids), "executor": executor}


@mcp.tool()
async def distill_collection(
    job_ids: list[str],
    goal: str,
    slug: str = "",
    executor: str = "claude",
    model: str = "",
    reuse_catalog: bool = False,
) -> dict:
    """Distill several finished jobs into one focused agent skill.

    Merges the per-video principles, patterns and examples into a catalog that
    cites its sources, then composes a skill (SKILL.md with a workflow, rules,
    checklists and pitfalls, plus references/) for the goal. Runs in the
    background; check get_distillation(slug). Output goes to
    synthesis/<slug>/skill/ and the reference is served by search_knowledge.

    Args:
        job_ids: Finished jobs to distill (each needs a completed extract_knowledge).
        goal: What the skill is for, in a sentence; it shapes the workflow and gaps.
        slug: Output folder name; defaults to one made from the goal.
        executor: "claude" or "codex".
        model: Model override for the executor.
        reuse_catalog: Recompose from the saved catalog instead of rebuilding it.
    """
    return _handle_distill_collection(
        job_ids, goal, _get_storage(), slug=slug, executor=executor, model=model or None,
        reuse_catalog=reuse_catalog,
    )


@mcp.tool()
async def get_distillation(slug: str) -> dict:
    """Status and output paths of a distillation started with distill_collection."""
    meta = _get_storage().load_synthesis_meta(slug)
    if meta is None or meta.get("kind") != "distillation":
        return {"error": f"No distillation named '{slug}'"}
    return meta


def main():
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
