"""Work queue — task CRUD and state transitions."""

from __future__ import annotations

from visulize.storage import Storage
from visulize.work.models import Task, TaskType, TaskStatus


class WorkQueue:
    def __init__(self, storage: Storage):
        self._storage = storage

    def create_task(
        self,
        job_id: str,
        task_type: TaskType,
        context: dict,
        section_index: int | None = None,
        depends_on: list[str] | None = None,
    ) -> Task:
        task = Task.create(
            job_id=job_id,
            task_type=task_type,
            context=context,
            section_index=section_index,
            depends_on=depends_on,
        )
        tasks = self._storage.load_tasks(job_id)
        tasks.append(task)
        self._storage.save_tasks(job_id, tasks)
        return task

    def poll(self, job_id: str, limit: int = 5) -> list[Task]:
        tasks = self._storage.load_tasks(job_id)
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

    def claim(self, task_id: str, job_id: str) -> Task:
        tasks = self._storage.load_tasks(job_id)
        for t in tasks:
            if t.id == task_id:
                t.claim()
                self._storage.save_tasks(job_id, tasks)
                return t
        raise ValueError(f"Task {task_id} not found")

    def batch_claim(self, task_ids: list[str], job_id: str) -> list[Task]:
        """Claim multiple tasks atomically. Skips tasks that don't exist."""
        if not task_ids:
            return []
        tasks = self._storage.load_tasks(job_id)
        claimed = []
        id_set = set(task_ids)
        for t in tasks:
            if t.id in id_set:
                t.claim()
                claimed.append(t)
        self._storage.save_tasks(job_id, tasks)
        return claimed

    def submit_result(self, task_id: str, job_id: str, result: dict) -> Task:
        tasks = self._storage.load_tasks(job_id)
        for t in tasks:
            if t.id == task_id:
                t.complete(result=result)
                self._storage.save_tasks(job_id, tasks)
                return t
        raise ValueError(f"Task {task_id} not found")

    def fail(self, task_id: str, job_id: str, reason: str) -> Task:
        tasks = self._storage.load_tasks(job_id)
        for t in tasks:
            if t.id == task_id:
                t.fail(reason=reason)
                self._storage.save_tasks(job_id, tasks)
                return t
        raise ValueError(f"Task {task_id} not found")

    def get_task(self, task_id: str, job_id: str) -> Task | None:
        tasks = self._storage.load_tasks(job_id)
        for t in tasks:
            if t.id == task_id:
                return t
        return None

    def get_counts(self, job_id: str) -> dict:
        tasks = self._storage.load_tasks(job_id)
        counts = {"pending": 0, "claimed": 0, "completed": 0, "failed": 0, "total": len(tasks)}
        for t in tasks:
            counts[t.status.value] = counts.get(t.status.value, 0) + 1
        return counts
