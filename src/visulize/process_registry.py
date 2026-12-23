"""Process registry for tracking pipeline futures and child subprocesses.

Prevents orphaned processes by:
- Tracking ``concurrent.futures.Future`` objects per job
- Recording child PIDs (ffmpeg, yt-dlp) and killing them on cancel/exit
- Writing a PID file so external tools can check if the server is alive
- Recovering jobs stuck in transient states after a server restart
"""

from __future__ import annotations

import atexit
import contextlib
import logging
import os
import signal
import subprocess
import threading
import time
from concurrent.futures import Future
from pathlib import Path
from typing import Any

try:
    import fcntl
except ImportError:  # not on Windows: pipelines are then never seen as claimed
    fcntl = None

logger = logging.getLogger("visulize.registry")


_PIPELINE_LOCK_NAME = ".pipeline.lock"


@contextlib.contextmanager
def pipeline_claim(job_dir: Path):
    """Hold a job's pipeline for as long as it runs; yields False when another run holds it.

    A file lock, because every client session starts its own server process on the
    same data directory. The system drops it when the process dies, so a job whose
    lock is free has no live pipeline.
    """
    if fcntl is None:
        yield True
        return
    with open(job_dir / _PIPELINE_LOCK_NAME, "a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        yield True


class ProcessRegistry:
    """Thread-safe registry of active pipeline work and child processes."""

    def __init__(self, data_dir: Path | None = None) -> None:
        self._lock = threading.Lock()
        self._futures: dict[str, Future] = {}
        self._children: dict[str, set[int]] = {}  # job_id -> set of child PIDs
        self._start_time = time.monotonic()
        self._data_dir = data_dir
        self._on_done_hooks: list = []  # list of callable(job_id: str)

    # -- Pipeline future tracking --

    def register_pipeline(self, job_id: str, future: Future) -> None:
        with self._lock:
            self._futures[job_id] = future
        # Outside the lock: on a future that is already done the callback runs right here.
        future.add_done_callback(lambda f: self._on_pipeline_done(job_id))

    def is_pipeline_active(self, job_id: str) -> bool:
        """True while the job's background pipeline future is still registered."""
        with self._lock:
            return job_id in self._futures

    def add_on_done_hook(self, hook) -> None:
        """Register a callback(job_id) invoked when a pipeline future completes."""
        self._on_done_hooks.append(hook)

    def _on_pipeline_done(self, job_id: str) -> None:
        with self._lock:
            self._futures.pop(job_id, None)
            self._children.pop(job_id, None)
        for hook in self._on_done_hooks:
            try:
                hook(job_id)
            except Exception:
                logger.warning("on_done hook failed for job %s", job_id, exc_info=True)

    # -- Child subprocess tracking --

    def register_child(self, job_id: str, pid: int) -> None:
        with self._lock:
            if job_id not in self._children:
                self._children[job_id] = set()
            self._children[job_id].add(pid)

    def unregister_child(self, job_id: str, pid: int) -> None:
        with self._lock:
            pids = self._children.get(job_id)
            if pids:
                pids.discard(pid)

    # -- Job cancellation --

    def cancel_job(self, job_id: str) -> dict:
        """Cancel a running pipeline and kill its child processes.

        Returns a summary dict with cancellation results.
        """
        with self._lock:
            future = self._futures.pop(job_id, None)
            children = self._children.pop(job_id, set())

        cancelled_future = False
        if future is not None:
            cancelled_future = future.cancel()

        killed_pids: list[int] = []
        for pid in children:
            try:
                os.kill(pid, signal.SIGTERM)
                killed_pids.append(pid)
                logger.info("Sent SIGTERM to child PID %d (job %s)", pid, job_id)
            except OSError:
                pass  # already dead

        logger.info(
            "Cancelled job %s: future=%s, killed %d children",
            job_id, cancelled_future, len(killed_pids),
        )
        return {
            "job_id": job_id,
            "future_cancelled": cancelled_future,
            "children_killed": killed_pids,
        }

    # -- Server lifecycle --

    def write_pid_file(self) -> None:
        if self._data_dir is None:
            return
        pid_file = self._data_dir / ".server.pid"
        pid_file.parent.mkdir(parents=True, exist_ok=True)
        pid_file.write_text(str(os.getpid()))
        logger.info("Wrote PID file: %s (pid=%d)", pid_file, os.getpid())

    def remove_pid_file(self) -> None:
        if self._data_dir is None:
            return
        pid_file = self._data_dir / ".server.pid"
        try:
            pid_file.unlink(missing_ok=True)
        except OSError:
            pass

    def cleanup_on_exit(self) -> None:
        """atexit handler: kill all tracked child processes and remove PID file."""
        with self._lock:
            all_children = set()
            for pids in self._children.values():
                all_children.update(pids)
            self._children.clear()
            self._futures.clear()

        for pid in all_children:
            try:
                os.kill(pid, signal.SIGTERM)
                logger.info("Exit cleanup: sent SIGTERM to PID %d", pid)
            except OSError:
                pass

        self.remove_pid_file()

    def get_health(self) -> dict:
        """Return server health summary."""
        with self._lock:
            active_jobs = list(self._futures.keys())
            child_count = sum(len(pids) for pids in self._children.values())

        return {
            "pid": os.getpid(),
            "uptime_seconds": round(time.monotonic() - self._start_time, 1),
            "active_pipelines": active_jobs,
            "tracked_children": child_count,
        }

    # -- Stale job recovery --

    @staticmethod
    def recover_stale_jobs(storage: Any) -> list[str]:
        """Mark jobs stuck in transient states as errored, so they can be resumed.

        Called on server startup. A job between submission and ready whose
        pipeline no process holds is a leftover from a server that stopped.
        """
        from visulize.work.models import JobStatus

        settled = {JobStatus.READY, JobStatus.ERROR}
        recovered: list[str] = []

        for job in storage.list_jobs():
            if job.status in settled:
                continue
            with pipeline_claim(storage.get_job_dir(job.id)) as claimed:
                if not claimed:
                    continue  # another server process is working on it
                job = storage.load_job(job.id)  # it may have finished since the listing
                if job is None or job.status in settled:
                    continue
                interrupted = job.status
                job.update_status(JobStatus.ERROR)
                job.error = "Server restarted — pipeline was interrupted"
                storage.save_job(job)
                recovered.append(job.id)
                logger.warning("Recovered stale job %s (was %s)", job.id, interrupted)

        if recovered:
            logger.info("Recovered %d stale jobs on startup", len(recovered))
        return recovered


def tracked_subprocess(
    cmd: list[str],
    **kwargs: Any,
) -> subprocess.CompletedProcess:
    """Run a subprocess while tracking its PID in the registry.

    Drop-in replacement for ``subprocess.run()``.  Automatically reads the
    current job ID from thread-local context (set by the pipeline runner)
    and registers the child PID with the global registry.
    """
    job_id = get_current_job()
    registry = _registry

    timeout = kwargs.pop("timeout", None)
    check = kwargs.pop("check", False)
    capture_output = kwargs.pop("capture_output", False)
    if capture_output:
        kwargs.setdefault("stdout", subprocess.PIPE)
        kwargs.setdefault("stderr", subprocess.PIPE)

    proc = subprocess.Popen(cmd, **kwargs)

    if registry is not None and job_id is not None:
        registry.register_child(job_id, proc.pid)

    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        if registry is not None and job_id is not None:
            registry.unregister_child(job_id, proc.pid)
        raise
    finally:
        if registry is not None and job_id is not None:
            registry.unregister_child(job_id, proc.pid)

    result = subprocess.CompletedProcess(
        args=cmd, returncode=proc.returncode,
        stdout=stdout, stderr=stderr,
    )
    if check and result.returncode != 0:
        raise subprocess.CalledProcessError(
            result.returncode, cmd,
            output=result.stdout, stderr=result.stderr,
        )
    return result


# Thread-local storage for implicit job context
_thread_local = threading.local()


def set_current_job(job_id: str) -> None:
    """Set the current job ID for this thread (used by tracked_subprocess)."""
    _thread_local.job_id = job_id


def get_current_job() -> str | None:
    """Get the current job ID for this thread, or None."""
    return getattr(_thread_local, "job_id", None)


# Module-level singleton — initialized by server.py
_registry: ProcessRegistry | None = None


def get_registry() -> ProcessRegistry:
    """Get the global ProcessRegistry. Raises if not initialized."""
    if _registry is None:
        raise RuntimeError("ProcessRegistry not initialized — call init_registry() first")
    return _registry


def init_registry(data_dir: Path | None = None) -> ProcessRegistry:
    """Create and configure the global ProcessRegistry."""
    global _registry
    _registry = ProcessRegistry(data_dir=data_dir)
    _registry.write_pid_file()
    atexit.register(_registry.cleanup_on_exit)
    return _registry
