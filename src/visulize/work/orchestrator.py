"""Task orchestrator — coordinates WorkQueue state transitions with Scheduler evaluation.

This is the correct entry point for any code path (MCP or Python API) that
submits task results and expects downstream tasks to be spawned.  Using
``WorkQueue.submit_result()`` directly will mark the task complete but will
**not** trigger the scheduler — use this class instead.
"""

from __future__ import annotations

from visulize.storage import Storage
from visulize.work.queue import WorkQueue
from visulize.work.scheduler import Scheduler
from visulize.work.models import Task
from visulize.work.schemas import validate_result, normalize_result


class TaskOrchestrator:
    """Coordinates task state management with dependency scheduling.

    Usage::

        storage = Storage(data_dir="./data")
        queue = WorkQueue(storage)
        scheduler = Scheduler(queue, storage)
        orchestrator = TaskOrchestrator(queue, scheduler, storage)

        # Single submit — always triggers scheduler
        result = orchestrator.submit_result(task_id, job_id, data)

        # Batch submit — triggers scheduler for each completed task
        result = orchestrator.batch_submit(submissions, job_id)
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
        return cls(queue, scheduler, storage)

    def submit_result(
        self, task_id: str, job_id: str, result: dict,
        *, normalize: bool = True, validate: bool = True,
    ) -> dict:
        """Submit result, trigger scheduler, return spawned tasks.

        This is the equivalent of the MCP ``submit_result`` handler — it
        normalizes, validates, completes the task, and evaluates downstream
        dependencies in one call.
        """
        if normalize:
            result = normalize_result(result)

        validation_warnings: list[str] = []
        if validate:
            task_obj = self._queue.get_task(task_id, job_id)
            if task_obj is not None:
                validation_warnings = validate_result(task_obj.type, result)

        task = self._queue.submit_result(task_id, job_id, result=result)
        new_tasks = self._scheduler.evaluate(job_id, task)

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
        """Submit multiple results and trigger scheduling for each.

        This is the equivalent of the MCP ``batch_submit`` handler.
        """
        completed = self._queue.batch_submit_result(submissions, job_id)
        all_spawned: list[str] = []
        all_unlocked: list[dict] = []
        for task in completed:
            new_tasks = self._scheduler.evaluate(job_id, task)
            for t in new_tasks:
                all_spawned.append(t.id)
                all_unlocked.append({
                    "id": t.id,
                    "type": t.type.value if hasattr(t.type, "value") else str(t.type),
                    "section_index": t.section_index,
                })
        return {
            "submitted": len(completed),
            "spawned_tasks": all_spawned,
            "unlocked": all_unlocked,
        }
