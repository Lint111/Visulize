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
    ExecutorQuotaError,
    JobAutoRunner,
    build_prompt,
    collect_image_paths,
    make_backend,
    parse_json_output,
    result_json_schema,
)
from visulize.work.models import Job, JobStatus, Task, TaskStatus, TaskType
from visulize.work.queue import WorkQueue
from visulize.work.scheduler import Scheduler
from visulize.work.schemas import RESULT_SCHEMAS, validate_result_strict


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

    def test_relative_paths_come_back_absolute(self, tmp_path, monkeypatch):
        frame = tmp_path / "data" / "job" / "f.png"
        frame.parent.mkdir(parents=True)
        frame.write_bytes(b"x")
        monkeypatch.chdir(tmp_path)
        # Same file written two ways is one image.
        context = {"frame_paths": ["data/job/f.png", str(frame)]}
        assert collect_image_paths(context) == [str(frame.resolve())]

    def test_overlong_text_is_not_a_path(self):
        assert collect_image_paths({"note": "x" * 5000 + ".png"}) == []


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

    @pytest.mark.parametrize("task_type", list(RESULT_SCHEMAS))
    def test_requires_exactly_what_validation_requires(self, task_type):
        schema = result_json_schema(RESULT_SCHEMAS[task_type])
        _, errors = validate_result_strict(task_type, {"unrelated": 1})
        assert errors == [f"Missing required field '{k}'" for k in schema["required"]]

    @pytest.mark.parametrize("task_type,key,json_type", [
        (TaskType.ANALYZE_VARIANT, "importance", "number"),
        (TaskType.CONSOLIDATE_TOPICS, "auto_matched_index", "object"),
    ])
    def test_asks_for_the_type_consumers_read(self, task_type, key, json_type):
        schema = result_json_schema(RESULT_SCHEMAS[task_type])
        assert schema["properties"][key] == {"type": json_type}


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
    def __init__(self, stdout: str = "", returncode: int = 0, write_output: str | None = None,
                 stderr: str = ""):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode
        self.write_output = write_output
        self.calls: list[tuple[list[str], str]] = []

    def __call__(self, cmd, stdin_text, request):
        self.calls.append((cmd, stdin_text))
        if self.write_output is not None:
            out = next(a for a in cmd if a.startswith("/") and a.endswith("last-message.txt"))
            Path(out).write_text(self.write_output)
        return subprocess.CompletedProcess(cmd, self.returncode, self.stdout, self.stderr)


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

    def test_usage_limit_is_a_quota_error(self, tmp_path):
        runner = RecordingRunner(json.dumps({"is_error": True, "result": "Claude AI usage limit reached|1765000000"}))
        with pytest.raises(ExecutorQuotaError, match="usage limit"):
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

    def test_usage_limit_is_a_quota_error(self, tmp_path):
        stderr = "tokens used\nERROR: You've hit your usage limit. Try again at Dec 19th.\n"
        with pytest.raises(ExecutorQuotaError, match="hit your usage limit"):
            CodexBackend(runner=RecordingRunner(returncode=1, stderr=stderr)).run(_request(tmp_path))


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

    def __init__(self, fail_first: set[str] | None = None, always_empty: set[str] | None = None,
                 quota: set[str] | None = None):
        self.fail_first = set(fail_first or ())
        self.quota = set(quota or ())
        self.always_empty = set(always_empty or ())
        self.requests: list[ExecRequest] = []
        self._lock = threading.Lock()

    def run(self, request: ExecRequest) -> dict:
        with self._lock:
            self.requests.append(request)
            if request.task_type in self.fail_first:
                self.fail_first.discard(request.task_type)
                raise ExecutorError("transient backend failure")
            if request.task_type in self.quota:
                raise ExecutorQuotaError("ERROR: You've hit your usage limit.")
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

    def test_quota_error_stops_the_runner_without_spending_attempts(self, tmp_path):
        store, job = _ready_job_with_initial_tasks(tmp_path)
        stats = _runner(store, job, FakeBackend(quota={"summarize_transcript"}), concurrency=1).run()
        assert stats["state"] == "quota_exhausted", stats
        assert stats["failed_attempts"] == 0
        assert "usage limit" in stats["last_error"]
        summarize = next(t for t in store.load_tasks(job.id) if t.type == TaskType.SUMMARIZE_TRANSCRIPT)
        assert summarize.status == TaskStatus.PENDING
        assert summarize.retry_count == 0

    def test_invalid_result_exhausts_retries_and_stalls(self, tmp_path):
        store, job = _ready_job_with_initial_tasks(tmp_path)
        stats = _runner(store, job, FakeBackend(always_empty={"summarize_transcript"})).run()
        assert stats["state"] == "stalled"
        failed = [t for t in store.load_tasks(job.id) if t.status == TaskStatus.FAILED]
        assert [t.type for t in failed] == [TaskType.SUMMARIZE_TRANSCRIPT]
        assert failed[0].id in stats["stuck_tasks"]
        assert stats["failed_attempts"] == failed[0].max_retries + 1

    def test_task_queued_with_an_older_schema_gets_the_current_one(self, tmp_path):
        """Results are validated against today's schema, so that is what the backend must see."""
        store, job = _ready_job_with_initial_tasks(tmp_path)
        tasks = store.load_tasks(job.id)
        for task in tasks:
            task.context["result_schema"] = {"_prompt": "old", "old_key": "x"}
        store.save_tasks(job.id, tasks)

        class SchemaBoundBackend(FakeBackend):
            def run(self, request):
                full = super().run(request)
                return {k: full.get(k, "x") for k in request.json_schema["required"]}

        backend = SchemaBoundBackend()
        stats = _runner(store, job, backend).run()
        assert stats["state"] == "completed", stats
        assert stats["failed_attempts"] == 0
        assert not any("old_key" in r.prompt for r in backend.requests)

    @pytest.mark.parametrize("kind", ["submit", "give_up"])
    def test_cascade_error_fails_one_task_not_the_job(self, tmp_path, kind):
        store, job = _ready_job_with_initial_tasks(tmp_path)
        broken = "summarize_transcript"
        original = Scheduler.evaluate

        def evaluate(self, job_id, task):
            if str(task.type) == broken:
                raise OSError(36, "File name too long")
            return original(self, job_id, task)

        backend = FakeBackend(always_empty={broken} if kind == "give_up" else None)
        with patch.object(Scheduler, "evaluate", evaluate):
            stats = _runner(store, job, backend, concurrency=1).run()

        assert stats["state"] == "stalled", stats
        by_type = {str(t.type): t for t in store.load_tasks(job.id)}
        assert by_type["analyze_frames"].status == TaskStatus.COMPLETED
        failed = by_type[broken]
        assert failed.status == TaskStatus.FAILED
        assert stats["stuck_tasks"] == [failed.id]
        if kind == "submit":  # the answer is kept, and not paid for again
            assert "File name too long" in failed.error
            assert failed.result["summary"]
            assert sum(r.task_type == broken for r in backend.requests) == 1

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


# ---------------------------------------------------------------------------
# Rerunning a finished stage
# ---------------------------------------------------------------------------


def _completed_job(tmp_path) -> tuple[Storage, Job, FakeBackend]:
    store, job = _ready_job_with_initial_tasks(tmp_path)
    backend = FakeBackend()
    assert _runner(store, job, backend).run()["state"] == "completed"
    return store, job, backend


class TestRerunStage:
    def test_dependents_follow_consumers_and_depends_on(self):
        from visulize.work.scheduler import rerun_task_ids

        ek = Task.create(job_id="j", task_type=TaskType.EXTRACT_KNOWLEDGE, context={})
        co = Task.create(job_id="j", task_type=TaskType.CONSOLIDATE_OPERATIONS, context={})
        cd = Task.create(job_id="j", task_type=TaskType.COMPILE_DOCUMENTS, context={}, depends_on=[co.id])
        extra = Task.create(job_id="j", task_type=TaskType.GENERATE_VARIANTS, context={}, depends_on=[cd.id])
        summary = Task.create(job_id="j", task_type=TaskType.COMPILE_SUMMARY, context={})
        tasks = [summary, ek, co, cd, extra]

        assert rerun_task_ids(tasks, TaskType.EXTRACT_KNOWLEDGE) == {ek.id, co.id, cd.id, extra.id}
        assert rerun_task_ids(tasks, TaskType.COMPILE_DOCUMENTS) == {cd.id, extra.id}

    def test_rerun_replaces_stage_and_cascade_completes_again(self, tmp_path):
        from visulize.server import _handle_rerun_stage

        store, job, _ = _completed_job(tmp_path)
        before = {t.type: t for t in store.load_tasks(job.id)}

        result = _handle_rerun_stage(job.id, "extract_knowledge", store)

        assert {r["type"] for r in result["replaced"]} == {
            "extract_knowledge", "consolidate_operations", "compile_documents",
        }
        assert [s["type"] for s in result["spawned"]] == ["extract_knowledge"]
        new_ek = next(t for t in store.load_tasks(job.id) if t.type == TaskType.EXTRACT_KNOWLEDGE)
        assert new_ek.id != before[TaskType.EXTRACT_KNOWLEDGE].id
        assert new_ek.status == TaskStatus.PENDING
        assert "GROUNDING" in new_ek.context["result_schema"]["_prompt"]
        archived = json.loads((store.get_job_dir(job.id) / "superseded_tasks.json").read_text())
        assert {t["id"] for t in archived[0]["tasks"]} == {r["id"] for r in result["replaced"]}

        backend = FakeBackend()
        stats = _runner(store, job, backend).run()
        assert stats["state"] == "completed", stats
        assert sorted(r.task_type for r in backend.requests) == [
            "compile_documents", "consolidate_operations", "extract_knowledge",
        ]
        tasks = store.load_tasks(job.id)
        assert len(tasks) == 10 and all(t.status == TaskStatus.COMPLETED for t in tasks)

    def test_stage_this_job_does_not_use_changes_nothing(self, tmp_path):
        from visulize.server import _handle_rerun_stage

        store, job, _ = _completed_job(tmp_path)
        before = [t.to_dict() for t in store.load_tasks(job.id)]
        # This job builds operations per section, so it never had extract_operations.
        assert "error" in _handle_rerun_stage(job.id, "extract_operations", store)
        assert [t.to_dict() for t in store.load_tasks(job.id)] == before
        assert not (store.get_job_dir(job.id) / "superseded_tasks.json").exists()

    def test_rejects_unknown_and_non_rerunnable_stages(self, tmp_path):
        from visulize.server import _handle_rerun_stage

        store, job, _ = _completed_job(tmp_path)
        assert "Unknown stage" in _handle_rerun_stage(job.id, "nope", store)["error"]
        assert "cannot be rerun" in _handle_rerun_stage(job.id, "analyze_frames", store)["error"]

    def test_refuses_while_a_replaced_task_is_claimed(self, tmp_path):
        from visulize.server import _handle_rerun_stage

        store, job, _ = _completed_job(tmp_path)
        tasks = store.load_tasks(job.id)
        cd = next(t for t in tasks if t.type == TaskType.COMPILE_DOCUMENTS)
        cd.status = TaskStatus.CLAIMED
        store.save_tasks(job.id, tasks)
        assert "claimed" in _handle_rerun_stage(job.id, "compile_documents", store)["error"]


# ---------------------------------------------------------------------------
# Repairing sections whose keyframes were never written
# ---------------------------------------------------------------------------


def _fake_extract(calls):
    """Stand-in for extract_keyframes that writes two frames and records its call."""
    def run(video, section, out_dir, max_frames=10, frame_quality=85, source_offset=0.0):
        calls.append({"video": Path(video), "section": section, "offset": source_offset})
        out_dir.mkdir(parents=True, exist_ok=True)
        paths = []
        for i in range(2):
            p = out_dir / f"frame_{i:03d}.png"
            p.write_bytes(b"png")
            paths.append({"path": str(p), "timestamp": section["start"] + i})
        return paths
    return run


class TestRepairKeyframes:
    def test_frame_rerun_selects_section_tasks_and_job_stages(self):
        from visulize.work.scheduler import frame_rerun_task_ids

        def task(t, si=None, deps=()):
            return Task.create(job_id="j", task_type=t, context={}, section_index=si, depends_on=list(deps))

        s0, s1 = task(TaskType.SUMMARIZE_TRANSCRIPT, 0), task(TaskType.SUMMARIZE_TRANSCRIPT, 1)
        a0, a1 = task(TaskType.ANALYZE_FRAMES, 0), task(TaskType.ANALYZE_FRAMES, 1)
        # annotate and equations record only the summary that triggered them
        n0, n1 = task(TaskType.ANNOTATE_SECTION, 0, [s0.id]), task(TaskType.ANNOTATE_SECTION, 1, [s1.id])
        eq1 = task(TaskType.EXTRACT_EQUATIONS, 1, [s1.id])
        op0, op1 = task(TaskType.EXTRACT_SECTION_OPERATIONS, 0, [n0.id]), task(TaskType.EXTRACT_SECTION_OPERATIONS, 1, [n1.id])
        ct = task(TaskType.CONSOLIDATE_TOPICS, None, [n0.id, n1.id])
        cs = task(TaskType.COMPILE_SUMMARY, None, [ct.id])
        ek = task(TaskType.EXTRACT_KNOWLEDGE, None, [cs.id])
        cd = task(TaskType.COMPILE_DOCUMENTS, None, [ek.id])
        tasks = [s0, s1, a0, a1, n0, n1, eq1, op0, op1, ct, cs, ek, cd]

        assert frame_rerun_task_ids(tasks, [1]) == {a1.id, n1.id, eq1.id, op1.id, ct.id, cs.id, ek.id, cd.id}

    def test_repair_reextracts_and_reruns_the_section(self, tmp_path):
        from visulize.server import _handle_repair_keyframes

        store, job, _ = _completed_job(tmp_path)
        calls: list = []
        with patch("visulize.pipeline.runner.extract_keyframes", _fake_extract(calls)):
            result = _handle_repair_keyframes(job.id, store)

        assert result["repaired_sections"] == [0], result
        assert calls[0]["offset"] == 0.0  # no chunk on disk: the cached full video
        assert {r["type"] for r in result["spawned"]} == {"analyze_frames"}
        tasks = store.load_tasks(job.id)
        assert {t.type for t in tasks} == {TaskType.SUMMARIZE_TRANSCRIPT, TaskType.ANALYZE_FRAMES}
        new_af = next(t for t in tasks if t.type == TaskType.ANALYZE_FRAMES)
        assert new_af.status == TaskStatus.PENDING
        assert [Path(p).name for p in new_af.context["frame_paths"]] == ["frame_000.png", "frame_001.png"]
        assert new_af.context["timestamp_range"] == [0.0, 20.0]
        archived = json.loads((store.get_job_dir(job.id) / "superseded_tasks.json").read_text())
        assert archived[0]["reason"] == "repair_keyframes" and len(archived[0]["tasks"]) == result["replaced"]

        stats = _runner(store, job, FakeBackend()).run()
        assert stats["state"] == "completed", stats
        assert all(t.status == TaskStatus.COMPLETED for t in store.load_tasks(job.id))
        assert any(t.type == TaskType.COMPILE_DOCUMENTS for t in store.load_tasks(job.id))

    def test_chunk_is_seeked_from_its_own_start(self, tmp_path):
        from visulize.pipeline.runner import reextract_missing_keyframes

        store, job, _ = _completed_job(tmp_path)
        tasks = store.load_tasks(job.id)
        for t in tasks:
            if t.type == TaskType.SUMMARIZE_TRANSCRIPT:
                t.context["timestamp_range"] = [240.0, 480.0]
        store.save_tasks(job.id, tasks)
        chunk = store.get_job_dir(job.id) / "highres_chunks" / "chunk_000.mp4"
        chunk.parent.mkdir(parents=True, exist_ok=True)
        chunk.write_bytes(b"\x00")
        calls: list = []
        with patch("visulize.pipeline.runner.extract_keyframes", _fake_extract(calls)):
            frames = reextract_missing_keyframes(job.id, store)
        assert list(frames) == [0]
        assert calls[0]["video"] == chunk and calls[0]["offset"] == 240.0

    def test_sections_with_frames_are_left_alone(self, tmp_path):
        from visulize.server import _handle_repair_keyframes

        store, job, _ = _completed_job(tmp_path)
        kf = store.get_job_dir(job.id) / "sections" / "000" / "keyframes"
        kf.mkdir(parents=True, exist_ok=True)
        (kf / "frame_000.png").write_bytes(b"png")
        before = [t.to_dict() for t in store.load_tasks(job.id)]
        with patch("visulize.pipeline.runner.extract_keyframes") as ex:
            result = _handle_repair_keyframes(job.id, store)
        ex.assert_not_called()
        assert result["repaired_sections"] == []
        assert [t.to_dict() for t in store.load_tasks(job.id)] == before

    def test_refuses_while_the_job_has_a_running_executor(self, tmp_path):
        from visulize import server

        store, job, _ = _completed_job(tmp_path)

        class Running:
            running = True

        server._auto_runners[job.id] = Running()
        try:
            assert "running executor" in server._handle_repair_keyframes(job.id, store)["error"]
        finally:
            server._auto_runners.pop(job.id, None)


class TestRepairSections:
    def _finished_job(self, tmp_path):
        from visulize.work.scheduler import Scheduler

        store, job = _ready_job_with_initial_tasks(tmp_path)
        template = next(t for t in store.load_tasks(job.id) if t.type == TaskType.ANALYZE_FRAMES).context
        Scheduler(WorkQueue(store), store).spawn_initial_tasks(job.id, [
            {"index": i, "frame_paths": template["frame_paths"], "transcript": f"part {i}",
             "timestamp_range": [i * 20.0, (i + 1) * 20.0]} for i in (1, 2, 3)
        ])
        assert _runner(store, job, FakeBackend()).run()["state"] == "completed"
        return store, job

    def _lose(self, store, job, lost):
        store.save_tasks(job.id, [
            t for t in store.load_tasks(job.id) if t.type not in lost.get(t.section_index, ())
        ])

    def test_lost_section_tasks_are_created_and_reach_the_documents(self, tmp_path):
        from visulize.server import _handle_repair_sections

        store, job = self._finished_job(tmp_path)
        operations, annotation = TaskType.EXTRACT_SECTION_OPERATIONS, TaskType.ANNOTATE_SECTION
        self._lose(store, job, {
            1: {TaskType.SUMMARIZE_TRANSCRIPT, annotation, operations},
            2: {annotation, operations},
            3: {operations},
        })
        kept = {t.id for t in store.load_tasks(job.id) if t.section_index is not None}

        result = _handle_repair_sections(job.id, store)

        assert result["repaired_sections"] == [1, 2, 3]
        assert {(s["type"], s["section_index"]) for s in result["spawned"]} == {
            ("summarize_transcript", 1), ("annotate_section", 2), ("extract_section_operations", 3),
        }
        summary = next(t for t in store.load_tasks(job.id)
                       if t.type == TaskType.SUMMARIZE_TRANSCRIPT and t.section_index == 1)
        assert summary.context["transcript"] == "part 1"
        assert summary.context["timestamp_range"] == [20.0, 40.0]

        assert _runner(store, job, FakeBackend()).run()["state"] == "completed"
        tasks = store.load_tasks(job.id)
        assert kept <= {t.id for t in tasks}  # finished section work is not redone
        assert sorted(t.section_index for t in tasks if t.type == operations) == [0, 1, 2, 3]
        compiled = [t for t in tasks if t.type == TaskType.COMPILE_SUMMARY]
        assert [s["section_index"] for s in compiled[0].context["sections"]] == [0, 1, 2, 3]
        assert len(compiled) == 1 and any(t.type == TaskType.COMPILE_DOCUMENTS for t in tasks)

    def test_only_operations_lost_still_rebuilds_the_documents(self, tmp_path):
        from visulize.server import _handle_repair_sections

        store, job = self._finished_job(tmp_path)
        self._lose(store, job, {3: {TaskType.EXTRACT_SECTION_OPERATIONS}})
        assert _handle_repair_sections(job.id, store)["repaired_sections"] == [3]
        assert _runner(store, job, FakeBackend()).run()["state"] == "completed"
        assert any(t.type == TaskType.COMPILE_DOCUMENTS for t in store.load_tasks(job.id))

    def test_a_complete_job_is_left_unchanged(self, tmp_path):
        from visulize.server import _handle_repair_sections

        store, job = self._finished_job(tmp_path)
        before = [t.to_dict() for t in store.load_tasks(job.id)]
        assert _handle_repair_sections(job.id, store)["repaired_sections"] == []
        assert [t.to_dict() for t in store.load_tasks(job.id)] == before
        assert not (store.get_job_dir(job.id) / "superseded_tasks.json").exists()


def test_frame_analysis_falls_back_to_transcript_equations(tmp_path):
    """After a frame rerun the summary is already done: equations must still be extracted."""
    from visulize.work.scheduler import Scheduler

    store = Storage(data_dir=tmp_path / "data")
    job = Job.create(source="https://youtube.com/watch?v=dQw4w9WgXcQ")
    store.save_job(job)
    queue = WorkQueue(store)
    scheduler = Scheduler(queue, store)
    summary = queue.create_task(job.id, TaskType.SUMMARIZE_TRANSCRIPT, section_index=1,
                                context={"transcript": "x squared", "timestamp_range": [0, 1]})
    analyze = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, section_index=1,
                                context={"frame_paths": ["/f.png"], "transcript": "x squared"})
    tasks = store.load_tasks(job.id)
    for t in tasks:
        t.status = TaskStatus.COMPLETED
        t.result = ({"summary": {"text": "math"}, "contains_equations": True, "equation_topics": ["sdf"]}
                    if t.id == summary.id else {"analysis": {"frame_descriptions": [{"contains_equation": False}]}})
    store.save_tasks(job.id, tasks)

    spawned = scheduler.evaluate(job.id, next(t for t in tasks if t.id == analyze.id))

    equations = [t for t in spawned if t.type == TaskType.EXTRACT_EQUATIONS]
    assert len(equations) == 1 and equations[0].context["source"] == "text"
    assert equations[0].depends_on == [summary.id]


def test_operation_prompts_allow_empty_results_for_talks():
    eo = RESULT_SCHEMAS[TaskType.EXTRACT_OPERATIONS]["_prompt"]
    assert "return empty" in eo and "N/3" not in eo and "representative concrete value" not in eo
    assert "GROUNDING" in RESULT_SCHEMAS[TaskType.EXTRACT_KNOWLEDGE]["_prompt"]


def test_workdir_is_absolute_with_relative_data_dir(tmp_path, monkeypatch):
    # The CLI is started with cwd=workdir and told --cd workdir; a relative path
    # would resolve twice (data/<job>/data/<job>) and codex fails with ENOENT.
    monkeypatch.chdir(tmp_path)
    store = Storage(data_dir=Path("data"))
    job = Job.create(source="local.mp4")
    job.update_status(JobStatus.READY)
    store.save_job(job)
    WorkQueue(store).create_task(job.id, TaskType.COMPILE_DOCUMENTS, context={})
    backend = FakeBackend()
    _runner(store, job, backend).run()
    workdir = backend.requests[0].workdir
    assert workdir.is_absolute() and workdir.is_dir()


# ---------------------------------------------------------------------------
# Equations: on-screen and transcript extraction, merged
# ---------------------------------------------------------------------------


def _section_job(tmp_path, *, frame_eq: bool, text_eq: bool):
    """A job with one section whose analyze + summarize are completed."""
    from visulize.work.scheduler import Scheduler

    store = Storage(data_dir=tmp_path / "data")
    job = Job.create(source="https://youtube.com/watch?v=dQw4w9WgXcQ")
    store.save_job(job)
    queue = WorkQueue(store)
    scheduler = Scheduler(queue, store)
    queue.set_scheduler(scheduler)
    summary = queue.create_task(job.id, TaskType.SUMMARIZE_TRANSCRIPT, section_index=0,
                                context={"transcript": "d equals length of p", "timestamp_range": [0, 1]})
    analyze = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, section_index=0,
                                context={"frame_paths": ["/f0.png", "/f1.png"], "transcript": "t"})
    tasks = store.load_tasks(job.id)
    for t in tasks:
        t.status = TaskStatus.COMPLETED
        if t.id == summary.id:
            t.result = {"summary": {"text": "sdf"}, "contains_equations": text_eq, "equation_topics": ["sdf"]}
        else:
            t.result = {"analysis": {"frame_descriptions": [
                {"contains_equation": frame_eq, "equation_topic": "box"}, {"contains_equation": False}]}}
    store.save_tasks(job.id, tasks)
    return store, job, queue, scheduler, summary, analyze


class TestEquationExtraction:
    def test_on_screen_extraction_runs_although_transcript_one_exists(self, tmp_path):
        store, job, queue, scheduler, summary, analyze = _section_job(tmp_path, frame_eq=True, text_eq=True)
        tasks = store.load_tasks(job.id)
        # the summary finished first, as in a chunked download
        first = scheduler.evaluate(job.id, next(t for t in tasks if t.id == summary.id))
        assert [t.context.get("source") for t in first if t.type == TaskType.EXTRACT_EQUATIONS] == ["text"]
        second = scheduler.evaluate(job.id, next(t for t in tasks if t.id == analyze.id))
        frame_eqs = [t for t in second if t.type == TaskType.EXTRACT_EQUATIONS]
        assert len(frame_eqs) == 1 and frame_eqs[0].context["flagged_frames"][0]["frame_path"] == "/f0.png"
        # evaluating again spawns neither twice
        assert not [t for t in scheduler.evaluate(job.id, next(t for t in tasks if t.id == analyze.id))
                    if t.type == TaskType.EXTRACT_EQUATIONS]

    def test_merge_keeps_on_screen_form_and_drops_duplicates(self):
        from visulize.work.scheduler import merge_equation_results

        frames = {"equations": [{"latex": "d = |p| - r", "name": "sphere", "frame_index": 0}], "summary": "On screen."}
        text = {"equations": [{"latex": "d=|p|-r", "name": "sphere (spoken)"},
                              {"latex": "k = 0.1", "name": "blend"}], "summary": "Spoken."}
        merged = merge_equation_results([frames, text])
        assert [e["name"] for e in merged["equations"]] == ["sphere", "blend"]
        assert merged["summary"] == "On screen. Spoken."

    def test_equations_by_section_merges_both_sources(self):
        from visulize.work.scheduler import equations_by_section

        text = Task.create(job_id="j", task_type=TaskType.EXTRACT_EQUATIONS, section_index=2,
                           context={"source": "text"})
        frame = Task.create(job_id="j", task_type=TaskType.EXTRACT_EQUATIONS, section_index=2, context={})
        text.status = frame.status = TaskStatus.COMPLETED
        text.result = {"equations": [{"latex": "a"}, {"latex": "b"}]}
        frame.result = {"equations": [{"latex": "b", "frame_index": 1}]}
        merged = equations_by_section([text, frame])[2]
        assert merged["equations"] == [{"latex": "b", "frame_index": 1}, {"latex": "a"}]

    def test_job_wide_stages_wait_for_equations(self, tmp_path):
        store, job, queue, scheduler, summary, analyze = _section_job(tmp_path, frame_eq=True, text_eq=False)
        annotate = queue.create_task(job.id, TaskType.ANNOTATE_SECTION, section_index=0, context={})
        equation = queue.create_task(job.id, TaskType.EXTRACT_EQUATIONS, section_index=0,
                                     context={"flagged_frames": [{"frame_path": "/f0.png"}]})
        queue.claim(annotate.id, job.id)
        queue.submit_result(annotate.id, job.id, {"section_title": "Box"})
        assert not any(t.type == TaskType.CONSOLIDATE_TOPICS for t in store.load_tasks(job.id))

        queue.claim(equation.id, job.id)
        queue.submit_result(equation.id, job.id, {"equations": [{"latex": "d"}], "summary": ""})
        assert any(t.type == TaskType.CONSOLIDATE_TOPICS for t in store.load_tasks(job.id))

    def test_a_failed_equation_task_releases_the_wait(self, tmp_path):
        store, job, queue, scheduler, summary, analyze = _section_job(tmp_path, frame_eq=True, text_eq=False)
        annotate = queue.create_task(job.id, TaskType.ANNOTATE_SECTION, section_index=0, context={})
        equation = queue.create_task(job.id, TaskType.EXTRACT_EQUATIONS, section_index=0, context={})
        queue.claim(annotate.id, job.id)
        queue.submit_result(annotate.id, job.id, {"section_title": "Box"})
        queue.claim(equation.id, job.id)
        queue.fail(equation.id, job.id, reason="bad json", permanent=True)
        assert any(t.type == TaskType.CONSOLIDATE_TOPICS for t in store.load_tasks(job.id))

    def test_rerun_equations_replaces_job_stages_and_completes(self, tmp_path):
        from visulize.server import _handle_rerun_stage

        store, job, _ = _completed_job(tmp_path)
        tasks = store.load_tasks(job.id)
        for t in tasks:
            if t.type == TaskType.SUMMARIZE_TRANSCRIPT:
                t.result["contains_equations"] = True
            if t.type == TaskType.ANALYZE_FRAMES:
                t.result = {"analysis": {"frame_descriptions": [{"contains_equation": True}]}}
        store.save_tasks(job.id, tasks)

        result = _handle_rerun_stage(job.id, "extract_equations", store)

        assert sorted(s["type"] for s in result["spawned"]) == ["extract_equations", "extract_equations"]
        assert {r["type"] for r in result["replaced"]} >= {"consolidate_topics", "compile_summary", "compile_documents"}
        left = {t.type for t in store.load_tasks(job.id)}
        assert TaskType.CONSOLIDATE_TOPICS not in left and TaskType.ANNOTATE_SECTION in left

        stats = _runner(store, job, FakeBackend()).run()
        assert stats["state"] == "completed", stats
        done = store.load_tasks(job.id)
        assert all(t.status == TaskStatus.COMPLETED for t in done)
        assert any(t.type == TaskType.COMPILE_DOCUMENTS for t in done)
