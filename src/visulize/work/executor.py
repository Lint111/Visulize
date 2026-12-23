"""Built-in task executor -- the server runs its own queued tasks.

Without this module every task waits for an outside agent to poll, claim,
process and submit it.  With ``auto_execute`` set on a job, a
:class:`JobAutoRunner` drives the same poll/claim/submit cycle in-process:
each ready task is turned into a prompt (schema ``_prompt`` + context),
dispatched to a headless LLM CLI (``claude -p`` or ``codex exec``), and the
parsed JSON result is submitted through :class:`TaskOrchestrator`, whose
cascade spawns the next stage.  The loop ends when the job is ready, its
pipeline has finished, and no task is left to run.

Backends are pluggable: anything with ``name`` and ``run(ExecRequest) -> dict``.
"""

from __future__ import annotations

import concurrent.futures
import json
import logging
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol

from visulize.storage import Storage
from visulize.work.models import JobStatus, Task, TaskStatus, TaskType
from visulize.work.orchestrator import TaskOrchestrator
from visulize.work.queue import WorkQueue
from visulize.work.schemas import normalize_result, validate_result_strict

logger = logging.getLogger("visulize.executor")

IMAGE_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"})
WEB_TASK_TYPES = frozenset({TaskType.SEARCH_SOURCES})
BACKEND_NAMES = ("claude", "codex")

DEFAULT_CONCURRENCY = 4
DEFAULT_TIMEOUT_SECONDS = 900.0
DEFAULT_POLL_INTERVAL_SECONDS = 2.0
STALE_CLAIM_MINUTES = 30.0  # claims older than this (e.g. a crashed outside agent) return to pending

_JSON_TYPES = {str: "string", bool: "boolean", int: "number", float: "number", list: "array", dict: "object"}


class ExecutorError(RuntimeError):
    """A backend could not produce a usable result for a task."""


class ExecutorQuotaError(ExecutorError):
    """The backend account is out of usage: every call fails the same way until it resets."""


_QUOTA_RE = re.compile(r"usage limit|hit your limit|quota exceeded|credit balance is too low", re.IGNORECASE)


def raise_if_quota(*outputs: str | None) -> None:
    """Raise ExecutorQuotaError with the backend's own line when its output reports exhaustion."""
    for text in outputs:
        for line in (text or "").splitlines():
            if _QUOTA_RE.search(line):
                raise ExecutorQuotaError(line.strip()[:300])


# ---------------------------------------------------------------------------
# Prompt construction
# ---------------------------------------------------------------------------


def collect_image_paths(value: object) -> list[str]:
    """Return existing image files referenced anywhere in *value*, in order, deduplicated.

    Paths come back absolute: the CLIs run in the job directory, so a path relative
    to the server's working directory (the default ``./data``) would not resolve there.
    """
    found: list[str] = []
    seen: set[str] = set()

    def walk(node: object) -> None:
        if isinstance(node, dict):
            for child in node.values():
                walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)
        elif isinstance(node, str) and Path(node).suffix.lower() in IMAGE_SUFFIXES:
            path = Path(node)
            if os.path.isfile(path):  # Path.is_file raises on text too long to be a path
                resolved = str(path.resolve())
                if resolved not in seen:
                    seen.add(resolved)
                    found.append(resolved)

    walk(value)
    return found


def result_json_schema(template: dict | None) -> dict:
    """Derive a loose JSON Schema from an example-shaped result template.

    Only the top level is constrained (required keys and their JSON types);
    nested shapes stay free because the templates use placeholder strings
    such as ``"box|arrow|highlight"`` that are not literal types.
    """
    if not template:
        return {"type": "object"}
    properties: dict[str, dict] = {}
    for key, example in template.items():
        if key.startswith("_"):
            continue
        json_type = _JSON_TYPES.get(type(example))
        properties[key] = {"type": json_type} if json_type else {}
    return {"type": "object", "properties": properties, "required": list(properties)}


def build_prompt(task: Task, image_paths: list[str]) -> str:
    """Render the instructions an outside worker agent would have assembled itself."""
    context = dict(task.context)
    template = context.pop("result_schema", None) or {}
    instructions = template.get("_prompt", "")
    description = template.get("_description", "")
    output_shape = {k: v for k, v in template.items() if not k.startswith("_")}
    task_type = task.type.value if hasattr(task.type, "value") else str(task.type)

    parts = [
        f"You are processing one Visulize task of type '{task_type}'.",
        description,
        instructions,
        "## Task context\n```json\n" + json.dumps(context, indent=2, ensure_ascii=False, default=str) + "\n```",
    ]
    if image_paths:
        listing = "\n".join(f"- [{i}] {p}" for i, p in enumerate(image_paths))
        parts.append(
            "## Images\nLook at every image below before answering; frame_index values refer "
            f"to this order.\n{listing}"
        )
    parts.append(
        "## Output\nReturn ONLY one JSON object with this shape (values are examples or "
        "allowed options separated by '|'). No prose, no code fences.\n```json\n"
        + json.dumps(output_shape, indent=2, ensure_ascii=False)
        + "\n```"
    )
    return "\n\n".join(p for p in parts if p)


def parse_json_output(text: str) -> dict:
    """Extract one JSON object from model output, tolerating fences and surrounding prose."""
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = stripped.split("\n", 1)[1] if "\n" in stripped else ""
        stripped = stripped.rsplit("```", 1)[0]
    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError:
        start, end = stripped.find("{"), stripped.rfind("}")
        if start < 0 or end <= start:
            raise ExecutorError(f"No JSON object in output: {text[:200]!r}") from None
        try:
            parsed = json.loads(stripped[start : end + 1])
        except json.JSONDecodeError as exc:
            raise ExecutorError(f"Unparseable JSON in output: {exc}") from None
    if not isinstance(parsed, dict):
        raise ExecutorError(f"Expected a JSON object, got {type(parsed).__name__}")
    return parsed


# ---------------------------------------------------------------------------
# Backends
# ---------------------------------------------------------------------------


@dataclass
class ExecRequest:
    task_type: str
    prompt: str
    image_paths: list[str]
    json_schema: dict
    workdir: Path
    timeout: float
    model: str | None = None
    allow_web: bool = False
    on_spawn: Callable[[int], None] | None = None
    on_exit: Callable[[int], None] | None = None


class Backend(Protocol):
    name: str

    def run(self, request: ExecRequest) -> dict: ...


def run_process(cmd: list[str], stdin_text: str, request: ExecRequest) -> subprocess.CompletedProcess:
    """Run *cmd* with a timeout, reporting its PID so the server can kill it on cancel."""
    binary = shutil.which(cmd[0])
    if binary is None:
        raise ExecutorError(f"Executor binary '{cmd[0]}' not found on PATH")
    proc = subprocess.Popen(
        [binary, *cmd[1:]],
        cwd=request.workdir,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if request.on_spawn:
        request.on_spawn(proc.pid)
    try:
        stdout, stderr = proc.communicate(stdin_text, timeout=request.timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        raise ExecutorError(f"{cmd[0]} timed out after {request.timeout:.0f}s") from None
    finally:
        if request.on_exit:
            request.on_exit(proc.pid)
    return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)


@dataclass
class ClaudeBackend:
    """Headless Claude Code: ``claude -p`` with structured JSON output.

    Runs with no user settings (so no hooks or plugins), no MCP servers, and
    only the Read tool (plus web tools for search tasks) so it can open frames.
    """

    model: str | None = None
    binary: str = "claude"
    runner: Callable[[list[str], str, ExecRequest], subprocess.CompletedProcess] = run_process
    name: str = field(default="claude", init=False)

    def build_command(self, request: ExecRequest) -> list[str]:
        tools = "Read,WebSearch,WebFetch" if request.allow_web else "Read"
        cmd = [
            self.binary, "-p",
            "--output-format", "json",
            "--json-schema", json.dumps(request.json_schema),
            "--tools", tools,
            "--allowedTools", tools,
            "--setting-sources", "project",
            "--strict-mcp-config",
            "--no-session-persistence",
        ]
        extra_dirs = sorted({
            str(Path(p).parent) for p in request.image_paths
            if not Path(p).resolve().is_relative_to(request.workdir.resolve())
        })
        for directory in extra_dirs:
            cmd += ["--add-dir", directory]
        model = request.model or self.model
        if model:
            cmd += ["--model", model]
        return cmd

    def run(self, request: ExecRequest) -> dict:
        cmd = self.build_command(request)
        completed = self.runner(cmd, request.prompt, request)
        if completed.returncode != 0 and not completed.stdout.strip():
            raise_if_quota(completed.stderr)
            raise ExecutorError(f"claude exited {completed.returncode}: {completed.stderr.strip()[:500]}")
        envelope = parse_json_output(completed.stdout)
        if envelope.get("is_error"):
            raise_if_quota(str(envelope.get("result")))
            raise ExecutorError(f"claude reported an error: {str(envelope.get('result'))[:500]}")
        structured = envelope.get("structured_output")
        if isinstance(structured, dict):
            return structured
        result_text = envelope.get("result")
        if not isinstance(result_text, str):
            raise ExecutorError("claude output has neither structured_output nor a result string")
        return parse_json_output(result_text)


@dataclass
class CodexBackend:
    """Headless Codex: ``codex exec`` in a read-only sandbox, frames attached as images."""

    model: str | None = None
    binary: str = "codex"
    runner: Callable[[list[str], str, ExecRequest], subprocess.CompletedProcess] = run_process
    name: str = field(default="codex", init=False)

    def build_command(self, request: ExecRequest, output_file: Path) -> list[str]:
        cmd = [
            self.binary, "exec",
            "--skip-git-repo-check",
            "--ephemeral",
            "--sandbox", "read-only",
            "--cd", str(request.workdir),
            "--output-last-message", str(output_file),
        ]
        model = request.model or self.model
        if model:
            cmd += ["--model", model]
        cmd += [f"--image={p}" for p in request.image_paths]
        cmd.append("-")  # prompt from stdin
        return cmd

    def run(self, request: ExecRequest) -> dict:
        with tempfile.TemporaryDirectory(prefix="visulize-codex-") as tmp:
            output_file = Path(tmp) / "last-message.txt"
            cmd = self.build_command(request, output_file)
            completed = self.runner(cmd, request.prompt, request)
            text = output_file.read_text(encoding="utf-8") if output_file.is_file() else ""
            if not text.strip():
                raise_if_quota(completed.stderr, completed.stdout)
                raise ExecutorError(
                    f"codex exited {completed.returncode} with no final message: "
                    f"{completed.stderr.strip()[-500:]}"
                )
            return parse_json_output(text)


def make_backend(name: str, model: str | None = None) -> Backend:
    if name == "claude":
        return ClaudeBackend(model=model or None)
    if name == "codex":
        return CodexBackend(model=model or None)
    raise ValueError(f"Unknown executor {name!r}. Available: {', '.join(BACKEND_NAMES)}")


# ---------------------------------------------------------------------------
# Job driver
# ---------------------------------------------------------------------------


@dataclass
class RunnerStats:
    state: str = "starting"
    backend: str = ""
    executed: int = 0
    failed_attempts: int = 0
    in_flight: int = 0
    last_error: str | None = None
    stuck_tasks: list[str] = field(default_factory=list)
    artifacts: dict | None = None

    def to_dict(self) -> dict:
        return {
            "state": self.state,
            "backend": self.backend,
            "executed": self.executed,
            "failed_attempts": self.failed_attempts,
            "in_flight": self.in_flight,
            "last_error": self.last_error,
            "stuck_tasks": self.stuck_tasks,
            "artifacts": self.artifacts,
        }


class JobAutoRunner:
    """Runs every task of one job through a backend until nothing is left to do.

    All queue mutations happen under *lock*, the same per-job lock the MCP
    handlers use, so an outside agent can still claim tasks alongside it.
    """

    def __init__(
        self,
        job_id: str,
        storage: Storage,
        backend: Backend,
        lock: threading.Lock,
        *,
        concurrency: int = DEFAULT_CONCURRENCY,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        poll_interval: float = DEFAULT_POLL_INTERVAL_SECONDS,
        pipeline_done: Callable[[], bool] = lambda: True,
        on_complete: Callable[[str], dict | None] | None = None,
    ):
        self.job_id = job_id
        self._storage = storage
        self._backend = backend
        self._lock = lock
        self._concurrency = max(1, concurrency)
        self._timeout = timeout
        # Never let our own poll expire a claim whose backend call is still inside its timeout.
        self._stale_claim_minutes = max(STALE_CLAIM_MINUTES, 2 * timeout / 60.0)
        self._poll_interval = poll_interval
        self._pipeline_done = pipeline_done
        self._on_complete = on_complete
        self._stop = threading.Event()
        self._live_pids: set[int] = set()
        self._pids_lock = threading.Lock()
        self.stats = RunnerStats(backend=backend.name)

    def stop(self) -> None:
        """Stop claiming, kill running backend processes; claims are handed back by run()."""
        self._stop.set()
        with self._pids_lock:
            pids = list(self._live_pids)
        for pid in pids:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass  # already exited

    @property
    def running(self) -> bool:
        return self.stats.state in ("starting", "running")

    def _track_pid(self, pid: int) -> None:
        with self._pids_lock:
            self._live_pids.add(pid)

    def _untrack_pid(self, pid: int) -> None:
        with self._pids_lock:
            self._live_pids.discard(pid)

    @property
    def agent_label(self) -> str:
        return f"auto:{self._backend.name}"

    # -- single task --

    def _execute(self, task: Task) -> dict:
        image_paths = collect_image_paths(task.context)
        template = task.context.get("result_schema")
        request = ExecRequest(
            task_type=str(task.type),
            prompt=build_prompt(task, image_paths),
            image_paths=image_paths,
            json_schema=result_json_schema(template),
            workdir=self._storage.get_job_dir(self.job_id).resolve(),
            timeout=self._timeout,
            model=self._model_for(task),
            allow_web=task.type in WEB_TASK_TYPES,
            on_spawn=self._track_pid,
            on_exit=self._untrack_pid,
        )
        result = normalize_result(self._backend.run(request))
        _, errors = validate_result_strict(task.type, result)
        if errors:
            raise ExecutorError("; ".join(errors))
        return result

    def _model_for(self, task: Task) -> str | None:
        """Per-type model from job options ``models`` wins over the backend default."""
        if task.agent_model and not task.agent_model.startswith("auto:"):
            return task.agent_model
        job = self._storage.load_job(self.job_id)
        models = (job.options.get("models") or {}) if job else {}
        return models.get(str(task.type))

    def _finish(self, task: Task, future: concurrent.futures.Future) -> None:
        try:
            result = future.result()
        except ExecutorQuotaError as exc:
            # Not the task's fault, and every other call will fail the same way: give the
            # task back without spending an attempt and stop until the account resets.
            logger.error("Auto-runner for job %s out of backend usage: %s", self.job_id, exc)
            self.stats.last_error = f"quota: {exc}"
            self.stats.state = "quota_exhausted"
            with self._lock:
                WorkQueue(self._storage).batch_unclaim([task.id], self.job_id)
            self.stop()
            return
        except Exception as exc:  # backend, parse or validation failure -> retry via queue
            reason = f"{type(exc).__name__}: {exc}"
            logger.warning("Auto-execute failed for task %s (%s): %s", task.id, task.type, reason)
            self.stats.failed_attempts += 1
            self.stats.last_error = reason
            with self._lock:
                self._fail_task(task, reason)
            return
        with self._lock:
            current = WorkQueue(self._storage).get_task(task.id, self.job_id)
            if current is None or current.status != TaskStatus.CLAIMED:
                logger.info("Task %s changed state while executing; dropping auto result", task.id)
                return
            try:
                TaskOrchestrator.from_storage(self._storage).submit_result(task.id, self.job_id, result)
            except Exception as exc:
                # The backend did its part; storing the result or spawning the next stage broke,
                # and asking the backend again would not fix that. The result stays on the task.
                reason = f"submit failed: {type(exc).__name__}: {exc}"
                logger.exception("Submitting task %s (%s) failed", task.id, task.type)
                self.stats.failed_attempts += 1
                self.stats.last_error = reason
                self._fail_task(task, reason, permanent=True)
                return
        self.stats.executed += 1

    def _fail_task(self, task: Task, reason: str, *, permanent: bool = False) -> None:
        """Fail *task*; an error in the cascade that follows must not end the whole job."""
        try:
            WorkQueue(self._storage).fail(task.id, self.job_id, reason=reason, permanent=permanent)
        except Exception as exc:
            logger.exception("Failing task %s (%s) broke", task.id, task.type)
            self.stats.last_error = f"{type(exc).__name__}: {exc}"

    # -- loop --

    def _job_settled(self) -> bool:
        job = self._storage.load_job(self.job_id)
        return job is not None and job.status == JobStatus.READY and self._pipeline_done()

    def _job_errored(self) -> bool:
        job = self._storage.load_job(self.job_id)
        return job is None or job.status == JobStatus.ERROR

    def run(self) -> dict:
        self.stats.state = "running"
        in_flight: dict[concurrent.futures.Future, Task] = {}
        pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=self._concurrency, thread_name_prefix=f"auto-{self.job_id}",
        )
        try:
            while True:
                if self._stop.is_set():
                    if self.stats.state == "running":
                        self.stats.state = "stopped"
                    break
                if self._job_errored():
                    self.stats.state = "job_error"
                    break

                free = self._concurrency - len(in_flight)
                claimed: list[Task] = []
                if free > 0:
                    with self._lock:
                        claimed = WorkQueue(self._storage).poll_and_claim(
                            self.job_id, limit=free, agent_model=self.agent_label,
                            claim_timeout_minutes=self._stale_claim_minutes,
                        )
                for task in claimed:
                    in_flight[pool.submit(self._execute, task)] = task
                self.stats.in_flight = len(in_flight)

                if in_flight:
                    done, _ = concurrent.futures.wait(
                        in_flight, timeout=self._poll_interval,
                        return_when=concurrent.futures.FIRST_COMPLETED,
                    )
                    for future in done:
                        self._finish(in_flight.pop(future), future)
                    self.stats.in_flight = len(in_flight)
                    continue

                if not claimed and self._job_settled():
                    counts = WorkQueue(self._storage).get_counts(self.job_id)
                    if counts.get("claimed", 0) == 0:
                        self.stats.stuck_tasks = [
                            t.id for t in self._storage.load_tasks(self.job_id)
                            if t.status in (TaskStatus.PENDING, TaskStatus.FAILED)
                        ]
                        self.stats.state = "stalled" if self.stats.stuck_tasks else "completed"
                        break
                time.sleep(self._poll_interval)
        except Exception as exc:
            logger.exception("Auto-runner for job %s crashed", self.job_id)
            self.stats.state = "crashed"
            self.stats.last_error = f"{type(exc).__name__}: {exc}"
        finally:
            if in_flight:
                # Stopped or crashed with work outstanding: hand the claims back.
                with self._lock:
                    WorkQueue(self._storage).batch_unclaim([t.id for t in in_flight.values()], self.job_id)
            pool.shutdown(wait=False, cancel_futures=True)
            self.stats.in_flight = 0
        if self.stats.state == "completed" and self._on_complete is not None:
            try:
                self.stats.artifacts = self._on_complete(self.job_id)
            except Exception as exc:
                logger.exception("Post-run export failed for job %s", self.job_id)
                self.stats.last_error = f"export failed: {type(exc).__name__}: {exc}"
        logger.info("Auto-runner for job %s finished: %s", self.job_id, self.stats.to_dict())
        return self.stats.to_dict()
