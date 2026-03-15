"""Task orchestrator — adds validation/normalization on top of WorkQueue.

WorkQueue.submit_result() and batch_submit_result() now trigger cascade
scheduling automatically, so this class focuses on result normalization,
validation, and enriched return values (spawned task lists).

Both direct WorkQueue usage and TaskOrchestrator usage trigger the same
cascade behavior — there is no divergence between MCP and Python API paths.
"""

from __future__ import annotations

from visulize.storage import Storage
from visulize.work.queue import WorkQueue
from visulize.work.scheduler import Scheduler
from visulize.work.models import Task
from visulize.work.schemas import validate_result, validate_result_strict, normalize_result


class TaskOrchestrator:
    """Adds validation, normalization, and enriched responses to WorkQueue.

    Usage::

        storage = Storage(data_dir="./data")
        orchestrator = TaskOrchestrator.from_storage(storage)

        # Single submit — validates, normalizes, cascades, returns spawned info
        result = orchestrator.submit_result(task_id, job_id, data)

        # Batch submit — same guarantees for each task
        result = orchestrator.batch_submit(submissions, job_id)

    Note: Direct ``WorkQueue.submit_result()`` also triggers cascade
    scheduling.  Use TaskOrchestrator when you need validation/normalization
    or want the enriched response with spawned task IDs.
    """

    def __init__(self, queue: WorkQueue, scheduler: Scheduler, storage: Storage):
        self._queue = queue
        self._scheduler = scheduler
        self._storage = storage

    @classmethod
    def from_storage(cls, storage: Storage) -> "TaskOrchestrator":
        """Convenience constructor — builds queue + scheduler from storage."""
        queue = WorkQueue(storage)
        scheduler = Scheduler(queue, storage)
        queue.set_scheduler(scheduler)
        return cls(queue, scheduler, storage)

    def submit_result(
        self, task_id: str, job_id: str, result: dict,
        *, normalize: bool = True, validate: bool = True,
    ) -> dict:
        """Submit result with validation and return spawned task info.

        Normalizes and validates the result, then delegates to
        WorkQueue.submit_result() which handles both completion and
        cascade scheduling.
        """
        if normalize:
            result = normalize_result(result)

        validation_warnings: list[str] = []
        if validate:
            task_obj = self._queue.get_task(task_id, job_id)
            if task_obj is not None:
                warnings, errors = validate_result_strict(task_obj.type, result)
                validation_warnings = errors + warnings

                # Strict validation: reject results with missing required fields
                job = self._storage.load_job(job_id)
                if job is not None and job.options.get("strict_validation") and errors:
                    raise ValueError(
                        f"Strict validation failed: {'; '.join(errors)}"
                    )

        # Snapshot task IDs before submit to detect spawned tasks
        tasks_before = {t.id for t in self._storage.load_tasks(job_id)}

        task = self._queue.submit_result(task_id, job_id, result=result)

        # Find tasks spawned by cascade
        tasks_after = self._storage.load_tasks(job_id)
        new_tasks = [t for t in tasks_after if t.id not in tasks_before]

        return {
            "status": "completed",
            "task_id": task_id,
            "spawned_tasks": [t.id for t in new_tasks],
            "unlocked": [
                {
                    "id": t.id,
                    "type": t.type.value if hasattr(t.type, "value") else str(t.type),
                    "section_index": t.section_index,
                }
                for t in new_tasks
            ],
            "validation_warnings": validation_warnings,
        }

    def batch_submit(self, submissions: list[dict], job_id: str) -> dict:
        """Submit multiple results with cascade scheduling.

        WorkQueue.batch_submit_result() handles both completion and
        cascade evaluation for each task.
        """
        # Snapshot task IDs before batch submit
        tasks_before = {t.id for t in self._storage.load_tasks(job_id)}

        completed = self._queue.batch_submit_result(submissions, job_id)

        # Find all tasks spawned during batch cascade
        tasks_after = self._storage.load_tasks(job_id)
        new_tasks = [t for t in tasks_after if t.id not in tasks_before]

        return {
            "submitted": len(completed),
            "spawned_tasks": [t.id for t in new_tasks],
            "unlocked": [
                {
                    "id": t.id,
                    "type": t.type.value if hasattr(t.type, "value") else str(t.type),
                    "section_index": t.section_index,
                }
                for t in new_tasks
            ],
        }
