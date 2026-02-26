"""Tests for batch task claiming."""

from visulize.storage import Storage
from visulize.work.models import Job, TaskType, TaskStatus
from visulize.work.queue import WorkQueue


class TestBatchClaim:
    def test_batch_claim_multiple_tasks(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)

        t1 = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={"x": 1}, section_index=0)
        t2 = queue.create_task(job.id, TaskType.SUMMARIZE_TRANSCRIPT, context={"x": 2}, section_index=0)
        t3 = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={"x": 3}, section_index=1)

        claimed = queue.batch_claim([t1.id, t2.id, t3.id], job.id)
        assert len(claimed) == 3
        assert all(t.status == TaskStatus.CLAIMED for t in claimed)

        # Verify persisted state
        tasks = store.load_tasks(job.id)
        for t in tasks:
            assert t.status == TaskStatus.CLAIMED

    def test_batch_claim_partial_failure(self, tmp_path):
        """If one task doesn't exist, claim the rest and report the failure."""
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)

        t1 = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={}, section_index=0)

        claimed = queue.batch_claim([t1.id, "nonexistent"], job.id)
        assert len(claimed) == 1
        assert claimed[0].id == t1.id
        assert claimed[0].status == TaskStatus.CLAIMED

    def test_batch_claim_empty_list(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)

        claimed = queue.batch_claim([], job.id)
        assert claimed == []
