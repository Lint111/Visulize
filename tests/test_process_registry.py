"""Tests for ProcessRegistry -- PID tracking, cancellation, cleanup."""

from __future__ import annotations

import os
import signal
import subprocess
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch, MagicMock

import pytest

from visulize.process_registry import (
    ProcessRegistry,
    tracked_subprocess,
    set_current_job,
    get_current_job,
    init_registry,
    get_registry,
    _registry,
)


class TestProcessRegistry:
    def test_register_and_cancel_pipeline(self):
        reg = ProcessRegistry()
        future = Future()
        reg.register_pipeline("job-1", future)

        result = reg.cancel_job("job-1")
        assert result["job_id"] == "job-1"
        assert result["future_cancelled"] is True

    def test_cancel_nonexistent_job(self):
        reg = ProcessRegistry()
        result = reg.cancel_job("no-such-job")
        assert result["future_cancelled"] is False
        assert result["children_killed"] == []

    def test_register_and_kill_children(self):
        reg = ProcessRegistry()
        # Start a real subprocess that sleeps
        proc = subprocess.Popen(["sleep", "60"])
        reg.register_child("job-1", proc.pid)

        result = reg.cancel_job("job-1")
        assert proc.pid in result["children_killed"]

        # Process should be dead
        proc.wait(timeout=5)
        assert proc.returncode is not None

    def test_unregister_child(self):
        reg = ProcessRegistry()
        reg.register_child("job-1", 99999)
        reg.unregister_child("job-1", 99999)
        result = reg.cancel_job("job-1")
        assert result["children_killed"] == []

    def test_pipeline_done_callback_cleans_up(self):
        reg = ProcessRegistry()
        future = Future()
        reg.register_pipeline("job-1", future)

        assert "job-1" in reg.get_health()["active_pipelines"]

        # Simulate completion — triggers the done callback
        future.set_result("done")

        # Callback runs synchronously on set_result, so it's immediate
        health = reg.get_health()
        assert "job-1" not in health["active_pipelines"]

    def test_cleanup_on_exit_kills_children(self):
        reg = ProcessRegistry()
        proc = subprocess.Popen(["sleep", "60"])
        reg.register_child("job-1", proc.pid)

        reg.cleanup_on_exit()

        proc.wait(timeout=5)
        assert proc.returncode is not None

        # Registry should be empty after cleanup
        health = reg.get_health()
        assert health["tracked_children"] == 0

    def test_health_report(self):
        reg = ProcessRegistry()
        future = Future()
        reg.register_pipeline("job-1", future)
        reg.register_child("job-1", 12345)
        reg.register_child("job-2", 67890)

        health = reg.get_health()
        assert health["pid"] == os.getpid()
        assert "job-1" in health["active_pipelines"]
        assert health["tracked_children"] == 2
        assert health["uptime_seconds"] >= 0

    def test_pid_file(self, tmp_path):
        reg = ProcessRegistry(data_dir=tmp_path)
        reg.write_pid_file()

        pid_file = tmp_path / ".server.pid"
        assert pid_file.exists()
        assert pid_file.read_text() == str(os.getpid())

        reg.remove_pid_file()
        assert not pid_file.exists()


class TestRecoverStaleJobs:
    def test_recovers_stuck_jobs(self, tmp_path):
        from visulize.storage import Storage
        from visulize.work.models import Job, JobStatus

        storage = Storage(data_dir=tmp_path)

        # Create a job stuck in SEGMENTING (simulating a crash)
        job = Job.create(source="https://example.com/video")
        job.update_status(JobStatus.SEGMENTING, progress=0.4)
        storage.save_job(job)

        # Create a normal READY job (should not be touched)
        ready_job = Job.create(source="https://example.com/other")
        ready_job.update_status(JobStatus.READY, progress=1.0)
        storage.save_job(ready_job)

        recovered = ProcessRegistry.recover_stale_jobs(storage)
        assert job.id in recovered
        assert ready_job.id not in recovered

        reloaded = storage.load_job(job.id)
        assert reloaded.status == JobStatus.ERROR
        assert "Server restarted" in reloaded.error

    @pytest.mark.parametrize("status", ["transcribing", "partial_ready", "downloading_chunks"])
    def test_every_unfinished_status_is_recovered_unless_its_pipeline_is_alive(self, tmp_path, status):
        from visulize.process_registry import pipeline_claim
        from visulize.storage import Storage
        from visulize.work.models import Job, JobStatus

        storage = Storage(data_dir=tmp_path)
        job = Job.create(source="https://example.com/video")
        job.update_status(JobStatus(status))
        storage.save_job(job)

        with pipeline_claim(storage.get_job_dir(job.id)):  # another server is running it
            assert ProcessRegistry.recover_stale_jobs(storage) == []
        assert ProcessRegistry.recover_stale_jobs(storage) == [job.id]
        assert storage.load_job(job.id).status == JobStatus.ERROR

    def test_no_stale_jobs(self, tmp_path):
        from visulize.storage import Storage

        storage = Storage(data_dir=tmp_path)
        recovered = ProcessRegistry.recover_stale_jobs(storage)
        assert recovered == []


class TestTrackedSubprocess:
    def test_tracks_pid_during_execution(self):
        import visulize.process_registry as mod

        reg = ProcessRegistry()
        old_registry = mod._registry
        mod._registry = reg
        set_current_job("test-job")

        try:
            tracked_subprocess(
                ["echo", "hello"],
                capture_output=True, check=True,
            )
        finally:
            mod._registry = old_registry

        # After completion, child should be unregistered
        health = reg.get_health()
        assert health["tracked_children"] == 0

    def test_works_without_registry(self):
        """tracked_subprocess works as plain subprocess.run when no registry."""
        import visulize.process_registry as mod

        old_registry = mod._registry
        mod._registry = None

        try:
            result = tracked_subprocess(
                ["echo", "hello"],
                capture_output=True, check=True,
            )
            assert result.returncode == 0
            assert b"hello" in result.stdout
        finally:
            mod._registry = old_registry

    def test_raises_on_nonzero_exit(self):
        import visulize.process_registry as mod
        old_registry = mod._registry
        mod._registry = None

        try:
            with pytest.raises(subprocess.CalledProcessError):
                tracked_subprocess(["false"], check=True)
        finally:
            mod._registry = old_registry

    def test_timeout_kills_and_unregisters(self):
        import visulize.process_registry as mod

        reg = ProcessRegistry()
        old_registry = mod._registry
        mod._registry = reg
        set_current_job("timeout-job")

        try:
            with pytest.raises(subprocess.TimeoutExpired):
                tracked_subprocess(
                    ["sleep", "60"],
                    timeout=0.1,
                )
        finally:
            mod._registry = old_registry

        # Should be cleaned up after timeout
        health = reg.get_health()
        assert health["tracked_children"] == 0


class TestThreadLocalContext:
    def test_set_and_get_job(self):
        set_current_job("my-job")
        assert get_current_job() == "my-job"

    def test_different_threads_have_different_context(self):
        results = {}

        def worker(job_id):
            set_current_job(job_id)
            results[job_id] = get_current_job()

        t1 = threading.Thread(target=worker, args=("job-a",))
        t2 = threading.Thread(target=worker, args=("job-b",))
        t1.start()
        t2.start()
        t1.join()
        t2.join()

        assert results["job-a"] == "job-a"
        assert results["job-b"] == "job-b"
