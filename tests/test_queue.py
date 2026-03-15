"""Tests for work queue operations."""

from visulize.work.queue import WorkQueue
from visulize.work.models import Job, Task, TaskType, TaskStatus
from visulize.work.scheduler import Scheduler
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
        job = Job.create(source="test.mp4", options={"max_retries": 0})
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

    def test_claim_passes_agent_model(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        t = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={})
        claimed = queue.claim(t.id, job.id, agent_model="haiku")
        assert claimed.agent_model == "haiku"

    def test_claim_without_agent_model(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        t = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={})
        claimed = queue.claim(t.id, job.id)
        assert claimed.agent_model is None

    def test_batch_claim_passes_agent_model(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        t1 = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={})
        t2 = queue.create_task(job.id, TaskType.SUMMARIZE_TRANSCRIPT, context={})
        claimed = queue.batch_claim([t1.id, t2.id], job.id, agent_model="opus")
        assert all(t.agent_model == "opus" for t in claimed)

    def test_poll_and_claim_passes_agent_model(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={})
        claimed = queue.poll_and_claim(job.id, limit=5, agent_model="gemini")
        assert len(claimed) == 1
        assert claimed[0].agent_model == "gemini"

    def test_agent_model_persists_after_claim(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        t = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={})
        queue.claim(t.id, job.id, agent_model="sonnet")
        reloaded = queue.get_task(t.id, job.id)
        assert reloaded.agent_model == "sonnet"

    def test_handle_claim_task_passes_agent_model(self, tmp_path):
        """Verify _handle_claim_task passes agent_model through."""
        from visulize.server import _handle_claim_task
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        t = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={})
        result = _handle_claim_task(t.id, job.id, store, agent_model="haiku")
        assert result["agent_model"] == "haiku"

    def test_handle_batch_claim_passes_agent_model(self, tmp_path):
        """Verify _handle_batch_claim passes agent_model through."""
        from visulize.server import _handle_batch_claim
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        t = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={})
        result = _handle_batch_claim([t.id], job.id, store, agent_model="opus")
        assert result[0]["agent_model"] == "opus"

    def test_handle_poll_and_claim_passes_agent_model(self, tmp_path):
        """Verify _handle_poll_and_claim passes agent_model through."""
        from visulize.server import _handle_poll_and_claim
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={})
        result = _handle_poll_and_claim(job.id, 5, store, agent_model="sonnet")
        assert len(result["tasks"]) == 1
        assert result["tasks"][0]["agent_model"] == "sonnet"

    def test_create_task_with_agent_model(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)

        task = queue.create_task(
            job.id, TaskType.ANALYZE_VARIANT,
            context={"x": 1},
            agent_model="sonnet",
        )
        assert task.agent_model == "sonnet"

        # Verify persistence
        tasks = store.load_tasks(job.id)
        assert tasks[0].agent_model == "sonnet"

    def test_submit_result_auto_cascades_without_orchestrator(self, tmp_path):
        """WorkQueue.submit_result() must trigger cascade scheduling
        even when called directly (no TaskOrchestrator wrapper).

        This is the core regression test for the MCP vs Python API divergence
        bug: previously, WorkQueue.submit_result() did NOT trigger
        scheduler.evaluate(), causing downstream tasks to never spawn.
        """
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)

        # Use plain WorkQueue — NO TaskOrchestrator
        queue = WorkQueue(store)

        # Create both tasks needed to trigger annotate_section cascade
        t_analyze = queue.create_task(
            job.id, TaskType.ANALYZE_FRAMES,
            context={"frame_paths": ["/f.png"], "transcript": "hi",
                     "section_index": 0, "timestamp_range": [0, 10]},
            section_index=0,
        )
        t_summarize = queue.create_task(
            job.id, TaskType.SUMMARIZE_TRANSCRIPT,
            context={"transcript": "hi", "section_index": 0,
                     "timestamp_range": [0, 10]},
            section_index=0,
        )

        # Complete both — cascade should auto-spawn annotate_section
        queue.claim(t_analyze.id, job.id)
        queue.submit_result(t_analyze.id, job.id, result={
            "analysis": {"section_topic": "test", "frame_descriptions": []},
        })

        queue.claim(t_summarize.id, job.id)
        queue.submit_result(t_summarize.id, job.id, result={
            "summary": "test summary",
        })

        # Verify annotate_section was spawned by auto-cascade
        tasks = store.load_tasks(job.id)
        annotate = [t for t in tasks if t.type == TaskType.ANNOTATE_SECTION]
        assert len(annotate) == 1, (
            f"Expected 1 annotate_section task spawned by auto-cascade, "
            f"got {len(annotate)}. Types: {[t.type.value for t in tasks]}"
        )
        assert annotate[0].section_index == 0
        assert annotate[0].status == TaskStatus.PENDING

    def test_batch_submit_result_auto_cascades(self, tmp_path):
        """batch_submit_result() must also trigger cascade for each task."""
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)

        queue = WorkQueue(store)
        t_analyze = queue.create_task(
            job.id, TaskType.ANALYZE_FRAMES,
            context={"frame_paths": ["/f.png"], "transcript": "hi",
                     "section_index": 0, "timestamp_range": [0, 10]},
            section_index=0,
        )
        t_summarize = queue.create_task(
            job.id, TaskType.SUMMARIZE_TRANSCRIPT,
            context={"transcript": "hi", "section_index": 0,
                     "timestamp_range": [0, 10]},
            section_index=0,
        )

        queue.claim(t_analyze.id, job.id)
        queue.claim(t_summarize.id, job.id)

        # Submit both via batch — cascade should trigger for each
        queue.batch_submit_result([
            {"task_id": t_analyze.id, "result": {
                "analysis": {"section_topic": "test", "frame_descriptions": []},
            }},
            {"task_id": t_summarize.id, "result": {
                "summary": "batch summary",
            }},
        ], job.id)

        tasks = store.load_tasks(job.id)
        annotate = [t for t in tasks if t.type == TaskType.ANNOTATE_SECTION]
        assert len(annotate) == 1, (
            f"Expected 1 annotate_section from batch auto-cascade, "
            f"got {len(annotate)}"
        )

    def test_set_scheduler_prevents_lazy_creation(self, tmp_path):
        """When set_scheduler() is called, no lazy scheduler is created."""
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)

        queue = WorkQueue(store)
        scheduler = Scheduler(queue, store)
        queue.set_scheduler(scheduler)

        t = queue.create_task(
            job.id, TaskType.ANALYZE_FRAMES,
            context={"frame_paths": [], "section_index": 0},
            section_index=0,
        )
        queue.claim(t.id, job.id)
        queue.submit_result(t.id, job.id, result={"analysis": {}})

        # The wired scheduler should be the one used (not a lazy-created one)
        assert queue._scheduler is scheduler

    def test_fail_with_retry(self, tmp_path):
        """Task retries on fail until max_retries exhausted."""
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)

        t = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={})
        queue.claim(t.id, job.id)

        # First fail — retry 1/2
        failed = queue.fail(t.id, job.id, reason="crash 1")
        assert failed.status == TaskStatus.PENDING
        assert failed.retry_count == 1

        # Second fail — retry 2/2
        queue.claim(t.id, job.id)
        failed = queue.fail(t.id, job.id, reason="crash 2")
        assert failed.status == TaskStatus.PENDING
        assert failed.retry_count == 2

        # Third fail — exhausted
        queue.claim(t.id, job.id)
        failed = queue.fail(t.id, job.id, reason="crash 3")
        assert failed.status == TaskStatus.FAILED
        assert failed.error == "crash 3"

    def test_fail_retry_reads_job_max_retries(self, tmp_path):
        """Task inherits max_retries from job options."""
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4", options={"max_retries": 1})
        store.save_job(job)
        queue = WorkQueue(store)

        t = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={})
        assert t.max_retries == 1

        queue.claim(t.id, job.id)
        failed = queue.fail(t.id, job.id, reason="crash 1")
        assert failed.status == TaskStatus.PENDING
        assert failed.retry_count == 1

        queue.claim(t.id, job.id)
        failed = queue.fail(t.id, job.id, reason="crash 2")
        assert failed.status == TaskStatus.FAILED
        assert failed.error == "crash 2"

    def test_revert_resets_retry_count(self, tmp_path):
        """Reverting a task resets retry_count to 0."""
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)

        t = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={})
        queue.claim(t.id, job.id)

        # Fail once (retries)
        failed = queue.fail(t.id, job.id, reason="crash")
        assert failed.retry_count == 1

        # Revert should reset retry_count
        reverted = queue.revert_task(t.id, job.id)
        assert reverted.retry_count == 0
        assert reverted.status == TaskStatus.PENDING

    def test_strict_validation_rejects_missing_fields(self, tmp_path):
        """Orchestrator with strict_validation=True raises on missing required fields."""
        import pytest
        from visulize.work.orchestrator import TaskOrchestrator

        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4", options={"strict_validation": True})
        store.save_job(job)
        orchestrator = TaskOrchestrator.from_storage(store)

        # Create a task with a known schema (ANALYZE_FRAMES requires "analysis")
        t = orchestrator._queue.create_task(
            job.id, TaskType.ANALYZE_FRAMES, context={}, section_index=0,
        )
        orchestrator._queue.claim(t.id, job.id)

        # Submit result missing the required "analysis" key
        with pytest.raises(ValueError, match="Strict validation failed"):
            orchestrator.submit_result(t.id, job.id, result={"wrong_key": "data"})

    def test_strict_validation_allows_valid_result(self, tmp_path):
        """Orchestrator with strict_validation=True passes when all required fields present."""
        from visulize.work.orchestrator import TaskOrchestrator

        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4", options={"strict_validation": True})
        store.save_job(job)
        orchestrator = TaskOrchestrator.from_storage(store)

        t = orchestrator._queue.create_task(
            job.id, TaskType.COMPILE_SUMMARY, context={}, section_index=0,
        )
        orchestrator._queue.claim(t.id, job.id)

        # Submit with the required "compiled_summary" key
        result = orchestrator.submit_result(
            t.id, job.id, result={"compiled_summary": "A good summary."},
        )
        assert result["status"] == "completed"

    def test_export_includes_pipeline_timing(self, tmp_path):
        """Verify export_artifacts writes pipeline_timing to manifest."""
        import json
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)

        # Create manifest
        job_dir = store.get_job_dir(job.id)
        manifest = {"video_meta": {"title": "Test"}}
        (job_dir / "manifest.json").write_text(json.dumps(manifest))

        # Create a completed COMPILE_DOCUMENTS task with timing data
        queue = WorkQueue(store)
        t = queue.create_task(job.id, TaskType.COMPILE_DOCUMENTS, context={
            "sections": [], "skill": {}, "abstract": {},
        })
        queue.claim(t.id, job.id, agent_model="haiku")
        queue.submit_result(t.id, job.id, result={
            "knowledge": {"title": "Test", "sections": []},
            "skill": {"title": "Test", "sequences": []},
        })

        from visulize.server import _handle_export_artifacts
        _handle_export_artifacts(job.id, store)

        # Check manifest was updated with pipeline_timing
        updated_manifest = json.loads((job_dir / "manifest.json").read_text())
        assert "pipeline_timing" in updated_manifest
        assert "total_wall_seconds" in updated_manifest["pipeline_timing"]
        assert "by_task_type" in updated_manifest["pipeline_timing"]
        assert "by_model" in updated_manifest["pipeline_timing"]
