"""Work queue — task CRUD and state transitions.

All submit operations (submit_result, batch_submit_result) automatically
trigger cascade scheduling via the wired Scheduler.  This eliminates the
divergence between MCP tool calls and direct Python API usage.
"""

from __future__ import annotations

import functools
import inspect
import logging
from datetime import datetime, timezone

from visulize.storage import Storage
from visulize.work.models import Task, TaskType, TaskStatus
from visulize.work.schemas import get_schema

logger = logging.getLogger("visulize.queue")


def _hand_out(task: Task, agent_model: str | None) -> None:
    """Claim *task*, giving it the result schema its result will be validated against.

    The copy stored at creation goes stale when a schema changes while tasks are queued.
    """
    schema = get_schema(task.type)
    if schema is not None:
        task.context = {**task.context, "result_schema": schema}
    task.claim(agent_model=agent_model)


def _exclusive(method):
    """Run a WorkQueue method under the job's lock: each one loads, changes and saves the work log."""
    signature = inspect.signature(method)

    @functools.wraps(method)
    def locked(self, *args, **kwargs):
        job_id = signature.bind(self, *args, **kwargs).arguments["job_id"]
        with self._storage.job_lock(job_id):
            return method(self, *args, **kwargs)

    return locked


class WorkQueue:
    def __init__(self, storage: Storage):
        self._storage = storage
        self._scheduler = None  # wired via set_scheduler() or lazy-created

    def set_scheduler(self, scheduler) -> None:
        """Wire a Scheduler for automatic cascade evaluation on submit.

        Called by TaskOrchestrator.from_storage() to share its scheduler
        instance.  If not called, submit operations lazily create one.
        """
        self._scheduler = scheduler

    def _ensure_cascade(self, job_id: str, task: Task) -> list[Task]:
        """Run cascade scheduling after a task completes.

        Uses the wired scheduler if available, otherwise lazily creates one.
        This ensures every submit path — MCP, TaskOrchestrator, or direct
        WorkQueue usage — triggers downstream task spawning.
        """
        if self._scheduler is None:
            from visulize.work.scheduler import Scheduler
            self._scheduler = Scheduler(self, self._storage)
            logger.info(
                "Auto-created Scheduler for cascade evaluation "
                "(consider using TaskOrchestrator for richer return values)"
            )
        return self._scheduler.evaluate(job_id, task)

    @_exclusive
    def create_task(
        self,
        job_id: str,
        task_type: TaskType,
        context: dict,
        section_index: int | None = None,
        depends_on: list[str] | None = None,
        agent_model: str | None = None,
    ) -> Task:
        # Inject result schema into context so agents know what to return
        schema = get_schema(task_type)
        if schema is not None:
            context = {**context, "result_schema": schema}

        # Read max_retries from job options if available
        max_retries = 2
        job = self._storage.load_job(job_id)
        if job is not None:
            max_retries = job.options.get("max_retries", 2)

        task = Task.create(
            job_id=job_id,
            task_type=task_type,
            context=context,
            section_index=section_index,
            depends_on=depends_on,
            agent_model=agent_model,
            max_retries=max_retries,
        )
        tasks = self._storage.load_tasks(job_id)
        tasks.append(task)
        self._storage.save_tasks(job_id, tasks)
        return task

    @_exclusive
    def poll(self, job_id: str, limit: int = 5, claim_timeout_minutes: float = 0) -> list[Task]:
        tasks = self._storage.load_tasks(job_id)

        # Auto-expire stale claims
        if claim_timeout_minutes > 0:
            now = datetime.now(timezone.utc)
            dirty = False
            for t in tasks:
                if t.status == TaskStatus.CLAIMED and t.claimed_at:
                    try:
                        claimed = datetime.fromisoformat(t.claimed_at)
                        elapsed = (now - claimed).total_seconds() / 60.0
                        if elapsed > claim_timeout_minutes:
                            t.status = TaskStatus.PENDING
                            t.claimed_at = None
                            dirty = True
                    except (ValueError, TypeError):
                        pass
            if dirty:
                self._storage.save_tasks(job_id, tasks)

        completed_ids = {t.id for t in tasks if t.status == TaskStatus.COMPLETED}
        ready = []
        for t in tasks:
            if t.status != TaskStatus.PENDING:
                continue
            # Check all dependencies are completed
            if all(dep_id in completed_ids for dep_id in t.depends_on):
                ready.append(t)
            if len(ready) >= limit:
                break
        return ready

    @_exclusive
    def poll_and_claim(
        self, job_id: str, limit: int = 5, claim_timeout_minutes: float = 0,
        agent_model: str | None = None,
    ) -> list[Task]:
        """Atomically poll for ready tasks and claim them in one load/save cycle."""
        tasks = self._storage.load_tasks(job_id)

        # Auto-expire stale claims
        if claim_timeout_minutes > 0:
            now = datetime.now(timezone.utc)
            dirty = False
            for t in tasks:
                if t.status == TaskStatus.CLAIMED and t.claimed_at:
                    try:
                        claimed = datetime.fromisoformat(t.claimed_at)
                        elapsed = (now - claimed).total_seconds() / 60.0
                        if elapsed > claim_timeout_minutes:
                            t.status = TaskStatus.PENDING
                            t.claimed_at = None
                            dirty = True
                    except (ValueError, TypeError):
                        pass
            if dirty:
                self._storage.save_tasks(job_id, tasks)
                # Reload after save to avoid stale references
                tasks = self._storage.load_tasks(job_id)

        completed_ids = {t.id for t in tasks if t.status == TaskStatus.COMPLETED}
        ready: list[Task] = []
        for t in tasks:
            if t.status != TaskStatus.PENDING:
                continue
            if all(dep_id in completed_ids for dep_id in t.depends_on):
                ready.append(t)
            if len(ready) >= limit:
                break

        # Claim all ready tasks in one save
        for t in ready:
            _hand_out(t, agent_model)
        if ready:
            self._storage.save_tasks(job_id, tasks)
        return ready

    @_exclusive
    def claim(self, task_id: str, job_id: str, agent_model: str | None = None) -> Task:
        tasks = self._storage.load_tasks(job_id)
        for t in tasks:
            if t.id == task_id:
                _hand_out(t, agent_model)
                self._storage.save_tasks(job_id, tasks)
                return t
        raise ValueError(f"Task {task_id} not found")

    @_exclusive
    def batch_claim(self, task_ids: list[str], job_id: str, agent_model: str | None = None) -> list[Task]:
        """Claim multiple tasks atomically. Skips tasks that don't exist."""
        if not task_ids:
            return []
        tasks = self._storage.load_tasks(job_id)
        claimed = []
        id_set = set(task_ids)
        for t in tasks:
            if t.id in id_set:
                _hand_out(t, agent_model)
                claimed.append(t)
        self._storage.save_tasks(job_id, tasks)
        return claimed

    @_exclusive
    def unclaim(self, task_id: str, job_id: str) -> Task:
        """Revert a claimed task back to pending."""
        tasks = self._storage.load_tasks(job_id)
        for t in tasks:
            if t.id == task_id:
                if t.status != TaskStatus.CLAIMED:
                    raise ValueError(f"Task {task_id} is not claimed (status={t.status})")
                t.status = TaskStatus.PENDING
                t.claimed_at = None
                self._storage.save_tasks(job_id, tasks)
                return t
        raise ValueError(f"Task {task_id} not found")

    @_exclusive
    def batch_unclaim(self, task_ids: list[str], job_id: str) -> list[Task]:
        """Revert multiple claimed tasks to pending in one load/save cycle.

        Skips tasks that are not claimed (instead of raising). Returns the
        list of successfully unclaimed tasks.
        """
        if not task_ids:
            return []
        tasks = self._storage.load_tasks(job_id)
        id_set = set(task_ids)
        unclaimed: list[Task] = []
        for t in tasks:
            if t.id in id_set and t.status == TaskStatus.CLAIMED:
                t.status = TaskStatus.PENDING
                t.claimed_at = None
                unclaimed.append(t)
        if unclaimed:
            self._storage.save_tasks(job_id, tasks)
        return unclaimed

    @_exclusive
    def submit_result(self, task_id: str, job_id: str, result: dict) -> Task:
        tasks = self._storage.load_tasks(job_id)
        for t in tasks:
            if t.id == task_id:
                t.complete(result=result)
                self._storage.save_tasks(job_id, tasks)
                self._ensure_cascade(job_id, t)
                return t
        raise ValueError(f"Task {task_id} not found")

    @_exclusive
    def batch_submit_result(self, submissions: list[dict], job_id: str) -> list[Task]:
        """Submit results for multiple tasks in one load/save cycle.

        Each entry in *submissions* must have ``task_id`` and ``result`` keys.
        Returns the list of completed Task objects.

        Cascade scheduling runs for each completed task after the batch save,
        so downstream tasks from earlier submissions can influence later ones.
        """
        if not submissions:
            return []
        tasks = self._storage.load_tasks(job_id)
        id_map = {t.id: t for t in tasks}
        completed: list[Task] = []
        for sub in submissions:
            tid = sub["task_id"]
            t = id_map.get(tid)
            if t is None:
                raise ValueError(f"Task {tid} not found")
            t.complete(result=sub["result"])
            completed.append(t)
        self._storage.save_tasks(job_id, tasks)
        for task in completed:
            self._ensure_cascade(job_id, task)
        return completed

    @_exclusive
    def fail(self, task_id: str, job_id: str, reason: str, *, permanent: bool = False) -> Task:
        tasks = self._storage.load_tasks(job_id)
        for t in tasks:
            if t.id == task_id:
                t.fail(reason=reason, permanent=permanent)
                self._storage.save_tasks(job_id, tasks)
                if t.status == TaskStatus.PENDING:
                    logger.info(
                        "Task %s retried (%d/%d)",
                        task_id, t.retry_count, t.max_retries,
                    )
                else:
                    # A task given up on can still unblock stages that wait for it.
                    self._ensure_cascade(job_id, t)
                return t
        raise ValueError(f"Task {task_id} not found")

    @_exclusive
    def revert_task(self, task_id: str, job_id: str) -> Task:
        """Revert a completed/failed task to pending, clearing its result."""
        tasks = self._storage.load_tasks(job_id)
        task = next((t for t in tasks if t.id == task_id), None)
        if task is None:
            raise ValueError(f"Task {task_id} not found")
        task.status = TaskStatus.PENDING
        task.result = None
        task.completed_at = None
        task.claimed_at = None
        task.error = None
        task.retry_count = 0
        self._storage.save_tasks(job_id, tasks)
        return task

    def get_task(self, task_id: str, job_id: str) -> Task | None:
        tasks = self._storage.load_tasks(job_id)
        for t in tasks:
            if t.id == task_id:
                return t
        return None

    def get_counts(self, job_id: str) -> dict:
        tasks = self._storage.load_tasks(job_id)
        counts = {"pending": 0, "claimed": 0, "completed": 0, "failed": 0, "total": len(tasks)}
        by_type: dict[str, dict[str, int]] = {}
        for t in tasks:
            counts[t.status.value] = counts.get(t.status.value, 0) + 1
            tt = t.type.value if hasattr(t.type, "value") else str(t.type)
            if tt not in by_type:
                by_type[tt] = {"pending": 0, "claimed": 0, "completed": 0, "failed": 0, "total": 0}
            by_type[tt]["total"] += 1
            by_type[tt][t.status.value] = by_type[tt].get(t.status.value, 0) + 1
        counts["by_type"] = by_type
        return counts

    def search_tasks(
        self,
        job_id: str,
        status: str | None = None,
        task_type: str | None = None,
        section_index: int | None = None,
        compact: bool = False,
        task_id: str | None = None,
    ) -> list[dict]:
        """Search tasks by status, type, section_index, and/or task_id.

        When *task_id* is provided, returns only the matching task
        (short-circuits other filters).

        When *compact* is True, returns only id, type, section_index, and
        status (no context or result) to keep responses small.
        """
        tasks = self._storage.load_tasks(job_id)
        results = []
        for t in tasks:
            # task_id filter short-circuits all other filters
            if task_id is not None:
                if t.id != task_id:
                    continue
            else:
                if status and t.status.value != status:
                    continue
                tt_val = t.type.value if hasattr(t.type, "value") else str(t.type)
                if task_type and tt_val != task_type:
                    continue
                if section_index is not None and t.section_index != section_index:
                    continue
            tt = t.type.value if hasattr(t.type, "value") else str(t.type)
            if compact:
                results.append({
                    "id": t.id,
                    "type": tt,
                    "section_index": t.section_index,
                    "status": t.status.value,
                })
            else:
                results.append(t.to_dict())
        return results
