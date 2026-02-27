"""Tests for work queue operations."""

from visulize.work.queue import WorkQueue
from visulize.work.models import Job, Task, TaskType, TaskStatus
from visulize.storage import Storage


class TestWorkQueue:
    def test_create_task(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        task = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={"x": 1}, section_index=0)
        assert task.status == TaskStatus.PENDING
        assert task.job_id == job.id

    def test_poll_returns_pending_tasks(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={}, section_index=0)
        queue.create_task(job.id, TaskType.SUMMARIZE_TRANSCRIPT, context={}, section_index=0)
        tasks = queue.poll(job.id, limit=5)
        assert len(tasks) == 2
        assert all(t.status == TaskStatus.PENDING for t in tasks)

    def test_poll_excludes_blocked_tasks(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        t1 = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={}, section_index=0)
        t2 = queue.create_task(job.id, TaskType.ANNOTATE_SECTION, context={}, section_index=0, depends_on=[t1.id])
        tasks = queue.poll(job.id, limit=5)
        assert len(tasks) == 1
        assert tasks[0].id == t1.id

    def test_claim_task(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        t = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={})
        claimed = queue.claim(t.id, job.id)
        assert claimed.status == TaskStatus.CLAIMED

    def test_submit_result(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        t = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={})
        queue.claim(t.id, job.id)
        completed = queue.submit_result(t.id, job.id, result={"analysis": "done"})
        assert completed.status == TaskStatus.COMPLETED
        assert completed.result == {"analysis": "done"}

    def test_fail_task(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        t = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={})
        queue.claim(t.id, job.id)
        failed = queue.fail(t.id, job.id, reason="crashed")
        assert failed.status == TaskStatus.FAILED
        assert failed.error == "crashed"

    def test_get_task_counts(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        t1 = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={})
        t2 = queue.create_task(job.id, TaskType.SUMMARIZE_TRANSCRIPT, context={})
        queue.claim(t1.id, job.id)
        queue.submit_result(t1.id, job.id, result={})
        counts = queue.get_counts(job.id)
        assert counts["pending"] == 1
        assert counts["completed"] == 1
        assert counts["total"] == 2

    def test_revert_task_resets_to_pending(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        t = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={"x": 1}, section_index=0)
        queue.claim(t.id, job.id)
        queue.submit_result(t.id, job.id, result={"analysis": {"section_topic": "test"}})

        reverted = queue.revert_task(t.id, job.id)
        assert reverted.status == TaskStatus.PENDING
        assert reverted.result is None
        assert reverted.completed_at is None
        assert reverted.claimed_at is None
        assert reverted.error is None
