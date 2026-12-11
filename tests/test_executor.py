"""Tests for the built-in task executor (server runs its own tasks)."""

from __future__ import annotations

import copy
import json
import subprocess
import threading
from pathlib import Path
from unittest.mock import patch

import pytest

from visulize.storage import Storage
from visulize.work.executor import (
    ClaudeBackend,
    CodexBackend,
    ExecRequest,
    ExecutorError,
    JobAutoRunner,
    build_prompt,
    collect_image_paths,
    make_backend,
    parse_json_output,
    result_json_schema,
)
from visulize.work.models import Job, JobStatus, Task, TaskStatus, TaskType
from visulize.work.queue import WorkQueue
from visulize.work.schemas import RESULT_SCHEMAS


# ---------------------------------------------------------------------------
# Prompt / schema / parsing helpers
# ---------------------------------------------------------------------------


class TestCollectImagePaths:
    def test_finds_nested_existing_images_in_order_without_duplicates(self, tmp_path):
        a = tmp_path / "a.png"
        b = tmp_path / "b.JPG"
        a.write_bytes(b"x")
        b.write_bytes(b"x")
        context = {
            "frame_paths": [str(a), str(b), str(a)],
            "nested": {"more": [str(tmp_path / "missing.png"), str(tmp_path / "notes.txt")]},
        }
        assert collect_image_paths(context) == [str(a), str(b)]


class TestResultJsonSchema:
    def test_top_level_keys_required_with_types(self):
        schema = result_json_schema({
            "_prompt": "ignored",
            "summary": {"text": "x"},
            "items": [1],
            "count": 3,
            "flag": False,
            "name": "n",
        })
        assert schema["required"] == ["summary", "items", "count", "flag", "name"]
        assert schema["properties"]["summary"] == {"type": "object"}
        assert schema["properties"]["items"] == {"type": "array"}
        assert schema["properties"]["count"] == {"type": "number"}
        assert schema["properties"]["flag"] == {"type": "boolean"}
        assert schema["properties"]["name"] == {"type": "string"}

    def test_empty_template_is_any_object(self):
        assert result_json_schema(None) == {"type": "object"}


class TestBuildPrompt:
    def test_includes_instructions_context_images_and_output_shape(self):
        template = RESULT_SCHEMAS[TaskType.SUMMARIZE_TRANSCRIPT]
        task = Task.create(
            job_id="j1", task_type=TaskType.SUMMARIZE_TRANSCRIPT,
            context={"transcript": "hello world", "result_schema": template},
        )
        prompt = build_prompt(task, ["/x/frame_000.png"])
        assert "summarize_transcript" in prompt
        assert template.get("_prompt", "")[:40] in prompt
        assert "hello world" in prompt
        assert "[0] /x/frame_000.png" in prompt
        assert '"summary"' in prompt
        # The schema is shown once as the output shape, not repeated inside the context dump
        assert prompt.count("result_schema") == 0


class TestParseJsonOutput:
    @pytest.mark.parametrize("text", [
        '{"a": 1}',
        '```json\n{"a": 1}\n```',
        'Here you go:\n{"a": 1}\nDone.',
    ])
    def test_accepts_common_shapes(self, text):
        assert parse_json_output(text) == {"a": 1}

    @pytest.mark.parametrize("text", ["no json here", "[1, 2]", "{broken"])
    def test_rejects_non_objects(self, text):
        with pytest.raises(ExecutorError):
            parse_json_output(text)


# ---------------------------------------------------------------------------
# Backends (subprocess replaced by a recording runner)
# ---------------------------------------------------------------------------


def _request(tmp_path: Path, **overrides) -> ExecRequest:
    fields = dict(
        task_type="summarize_transcript", prompt="PROMPT", image_paths=[],
        json_schema={"type": "object"}, workdir=tmp_path, timeout=5.0,
    )
    fields.update(overrides)
    return ExecRequest(**fields)


class RecordingRunner:
    def __init__(self, stdout: str = "", returncode: int = 0, write_output: str | None = None):
        self.stdout = stdout
        self.returncode = returncode
        self.write_output = write_output
        self.calls: list[tuple[list[str], str]] = []

    def __call__(self, cmd, stdin_text, request):
        self.calls.append((cmd, stdin_text))
        if self.write_output is not None:
            out = next(a for a in cmd if a.startswith("/") and a.endswith("last-message.txt"))
            Path(out).write_text(self.write_output)
        return subprocess.CompletedProcess(cmd, self.returncode, self.stdout, "")


class TestClaudeBackend:
    def test_command_restricts_tools_and_isolates_settings(self, tmp_path):
        outside = tmp_path.parent / "elsewhere" / "f.png"
        backend = ClaudeBackend(model="sonnet")
        cmd = backend.build_command(_request(tmp_path, image_paths=[str(outside)]))
        assert cmd[:2] == ["claude", "-p"]
        assert cmd[cmd.index("--tools") + 1] == "Read"
        assert cmd[cmd.index("--setting-sources") + 1] == "project"
        assert "--strict-mcp-config" in cmd
        assert cmd[cmd.index("--add-dir") + 1] == str(outside.parent)
        assert cmd[cmd.index("--model") + 1] == "sonnet"

    def test_web_tasks_get_web_tools_and_request_model_wins(self, tmp_path):
        cmd = ClaudeBackend(model="sonnet").build_command(
            _request(tmp_path, allow_web=True, model="opus"))
        assert cmd[cmd.index("--tools") + 1] == "Read,WebSearch,WebFetch"
        assert cmd[cmd.index("--model") + 1] == "opus"

    def test_prefers_structured_output(self, tmp_path):
        runner = RecordingRunner(json.dumps({"result": "ignored", "structured_output": {"ok": 1}}))
        assert ClaudeBackend(runner=runner).run(_request(tmp_path)) == {"ok": 1}
        assert runner.calls[0][1] == "PROMPT"

    def test_falls_back_to_result_text(self, tmp_path):
        runner = RecordingRunner(json.dumps({"result": '```json\n{"ok": 2}\n```'}))
        assert ClaudeBackend(runner=runner).run(_request(tmp_path)) == {"ok": 2}

    def test_error_envelope_raises(self, tmp_path):
        runner = RecordingRunner(json.dumps({"is_error": True, "result": "rate limited"}))
        with pytest.raises(ExecutorError, match="rate limited"):
            ClaudeBackend(runner=runner).run(_request(tmp_path))


class TestCodexBackend:
    def test_reads_last_message_and_attaches_images(self, tmp_path):
        runner = RecordingRunner(write_output='{"ok": 3}')
        result = CodexBackend(runner=runner).run(_request(tmp_path, image_paths=["/f/a.png"]))
        assert result == {"ok": 3}
        cmd, stdin_text = runner.calls[0]
        assert cmd[:2] == ["codex", "exec"]
        assert cmd[cmd.index("--sandbox") + 1] == "read-only"
        assert "--image=/f/a.png" in cmd
        assert cmd[-1] == "-"
        assert stdin_text == "PROMPT"

    def test_missing_final_message_raises(self, tmp_path):
        with pytest.raises(ExecutorError, match="no final message"):
            CodexBackend(runner=RecordingRunner(returncode=1)).run(_request(tmp_path))


def test_make_backend_rejects_unknown():
    with pytest.raises(ValueError):
        make_backend("gpt")


# ---------------------------------------------------------------------------
# Job driver
# ---------------------------------------------------------------------------


# Results the integration test proves drive the cascade to compile_documents.
_RESULT_OVERRIDES: dict[str, dict] = {
    "analyze_frames": {"analysis": {"description": "Shows Unity editor"}},
    "summarize_transcript": {"summary": {"text": "Intro to shaders"}},
    "annotate_section": {"annotations": []},
    "generate_variants": {"variants": []},
    "extract_section_operations": {
        "section_index": 0,
        "operations": [{"id": "op_001", "name": "add_node", "category": "node_graph",
                        "parameters": {}, "description": "Add a node"}],
        "sequence": {"steps": [{"op": "op_001", "bindings": {"type": "noise"}, "note": "Add noise"}]},
    },
    "consolidate_topics": {"consolidated_index": {}, "merge_log": []},
    "compile_summary": {"compiled_summary": "Full summary text"},
    "extract_knowledge": {
        "skill": {"skill_name": "Test", "steps": []},
        "abstract": {"core_principles": [], "design_patterns": [], "optimization_strategies": []},
    },
    "consolidate_operations": {
        "domain": "Test",
        "operations": [{"id": "op_001", "name": "add_node", "category": "node_graph",
                        "parameters": {}, "description": "Add a node"}],
        "sequences": [],
    },
    "compile_documents": {"documents": ["knowledge.md", "skill.md"]},
}


class FakeBackend:
    """Answers each task with the known-good result, completed from the schema template."""

    name = "fake"

    def __init__(self, fail_first: set[str] | None = None, always_empty: set[str] | None = None):
        self.fail_first = set(fail_first or ())
        self.always_empty = set(always_empty or ())
        self.requests: list[ExecRequest] = []
        self._lock = threading.Lock()

    def run(self, request: ExecRequest) -> dict:
        with self._lock:
            self.requests.append(request)
            if request.task_type in self.fail_first:
                self.fail_first.discard(request.task_type)
                raise ExecutorError("transient backend failure")
        if request.task_type in self.always_empty:
            return {}
        template = RESULT_SCHEMAS.get(request.task_type, {})
        result = {k: copy.deepcopy(v) for k, v in template.items() if not k.startswith("_")}
        result.update(copy.deepcopy(_RESULT_OVERRIDES.get(request.task_type, {})))
        return result


def _ready_job_with_initial_tasks(tmp_path) -> tuple[Storage, Job]:
    """Run the (mocked) pipeline so the job is READY with analyze + summarize queued."""
    from visulize.pipeline.runner import run_pipeline

    store = Storage(data_dir=tmp_path / "data")
    job = Job.create(source="https://youtube.com/watch?v=dQw4w9WgXcQ")
    store.save_job(job)
    (store.get_ref_dir("dQw4w9WgXcQ") / "dQw4w9WgXcQ.mp4").write_bytes(b"\x00")
    with patch("visulize.pipeline.runner.download_video") as dl, \
         patch("visulize.pipeline.runner.get_transcript") as tr, \
         patch("visulize.pipeline.runner.detect_scenes") as sc, \
         patch("visulize.pipeline.runner.build_sections") as sect, \
         patch("visulize.pipeline.runner.extract_keyframes") as ex:
        dl.return_value = {"id": "test", "title": "Test", "duration": 20}
        tr.return_value = {"language": "en", "segments": [{"start": 0, "end": 20, "text": "content"}]}
        sc.return_value = [(0.0, 20.0)]
        sect.return_value = [{"index": 0, "start": 0.0, "end": 20.0, "transcript": "content",
                              "dir_name": "000", "timestamp_range": [0.0, 20.0]}]
        ex.return_value = [{"path": "/f.png", "timestamp": 10.0}]
        run_pipeline(job.id, store)
    assert store.load_job(job.id).status == JobStatus.READY
    return store, job


def _runner(store, job, backend, **kwargs) -> JobAutoRunner:
    kwargs.setdefault("poll_interval", 0.01)
    return JobAutoRunner(job.id, store, backend, threading.Lock(), **kwargs)


class TestJobAutoRunner:
    def test_drives_job_to_completion_and_exports(self, tmp_path):
        from visulize.server import _handle_export_artifacts

        store, job = _ready_job_with_initial_tasks(tmp_path)
        backend = FakeBackend()
        runner = _runner(
            store, job, backend,
            on_complete=lambda jid: _handle_export_artifacts(jid, store).get("files"),
        )

        stats = runner.run()

        assert stats["state"] == "completed", stats
        tasks = store.load_tasks(job.id)
        assert len(tasks) == 10
        assert all(t.status == TaskStatus.COMPLETED for t in tasks)
        assert all(t.agent_model == "auto:fake" for t in tasks)
        assert stats["executed"] == 10
        assert Path(stats["artifacts"]["skill"]).name == "skill.md"
        assert {r.task_type for r in backend.requests} >= {"analyze_frames", "compile_documents"}

    def test_transient_failure_is_retried(self, tmp_path):
        store, job = _ready_job_with_initial_tasks(tmp_path)
        stats = _runner(store, job, FakeBackend(fail_first={"summarize_transcript"})).run()
        assert stats["state"] == "completed", stats
        assert stats["failed_attempts"] == 1
        assert "transient backend failure" in stats["last_error"]

    def test_invalid_result_exhausts_retries_and_stalls(self, tmp_path):
        store, job = _ready_job_with_initial_tasks(tmp_path)
        stats = _runner(store, job, FakeBackend(always_empty={"summarize_transcript"})).run()
        assert stats["state"] == "stalled"
        failed = [t for t in store.load_tasks(job.id) if t.status == TaskStatus.FAILED]
        assert [t.type for t in failed] == [TaskType.SUMMARIZE_TRANSCRIPT]
        assert failed[0].id in stats["stuck_tasks"]
        assert stats["failed_attempts"] == failed[0].max_retries + 1

    def test_waits_while_pipeline_still_running(self, tmp_path):
        store, job = _ready_job_with_initial_tasks(tmp_path)
        pipeline_running = threading.Event()
        pipeline_running.set()
        runner = _runner(store, job, FakeBackend(), pipeline_done=lambda: not pipeline_running.is_set())
        thread = threading.Thread(target=runner.run)
        thread.start()
        thread.join(timeout=1.0)
        assert thread.is_alive(), "runner must not finish while the pipeline can still add tasks"
        pipeline_running.clear()
        thread.join(timeout=5.0)
        assert not thread.is_alive()
        assert runner.stats.state == "completed"

    def test_stop_hands_claims_back(self, tmp_path):
        store, job = _ready_job_with_initial_tasks(tmp_path)
        release = threading.Event()
        started = threading.Event()

        class BlockingBackend:
            name = "blocking"

            def run(self, request):
                started.set()
                release.wait(5.0)
                return {}

        runner = _runner(store, job, BlockingBackend())
        thread = threading.Thread(target=runner.run)
        thread.start()
        assert started.wait(5.0)
        runner.stop()
        thread.join(timeout=5.0)
        release.set()
        assert runner.stats.state == "stopped"
        statuses = {t.status for t in store.load_tasks(job.id)}
        assert statuses == {TaskStatus.PENDING}

    def test_stops_when_job_errors(self, tmp_path):
        store, job = _ready_job_with_initial_tasks(tmp_path)
        loaded = store.load_job(job.id)
        loaded.update_status(JobStatus.ERROR)
        store.save_job(loaded)
        assert _runner(store, job, FakeBackend()).run()["state"] == "job_error"

    def test_per_type_model_from_job_options(self, tmp_path):
        store, job = _ready_job_with_initial_tasks(tmp_path)
        loaded = store.load_job(job.id)
        loaded.options["models"] = {"summarize_transcript": "haiku"}
        store.save_job(loaded)
        backend = FakeBackend()
        _runner(store, job, backend).run()
        models = {r.task_type: r.model for r in backend.requests}
        assert models["summarize_transcript"] == "haiku"
        assert models["analyze_frames"] is None


# ---------------------------------------------------------------------------
# Server handlers
# ---------------------------------------------------------------------------


class TestServerAutoRunner:
    def test_unknown_executor_is_an_error(self, tmp_path):
        from visulize.server import _handle_start_auto_runner

        store, job = _ready_job_with_initial_tasks(tmp_path)
        assert "error" in _handle_start_auto_runner(job.id, store, "gpt", start_thread=False)

    def test_status_reports_runner_and_stop(self, tmp_path):
        from visulize import server

        store, job = _ready_job_with_initial_tasks(tmp_path)
        try:
            started = server._handle_start_auto_runner(job.id, store, "claude", start_thread=False)
            assert started["backend"] == "claude"
            assert server._handle_get_job_status(job.id, store)["auto_execute"]["state"] == "starting"
            assert server._handle_stop_auto_runner(job.id)["stopped"] is True
        finally:
            server._auto_runners.pop(job.id, None)

    def test_options_without_auto_execute_start_nothing(self, tmp_path):
        from visulize.server import _start_auto_runner_from_options

        store, job = _ready_job_with_initial_tasks(tmp_path)
        assert _start_auto_runner_from_options(job.id, store, {"max_frames": 5}) is None
