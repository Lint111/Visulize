"""Tests for pipeline timing computation."""

from visulize.pipeline.timing import _payload_chars, compute_pipeline_timing
from visulize.work.models import Task, TaskType, TaskStatus


def _make_task(
    task_type: TaskType,
    claimed_at: str,
    completed_at: str,
    agent_model: str | None = None,
    section_index: int | None = None,
    context: dict | None = None,
    result: dict | None = None,
) -> Task:
    t = Task.create(job_id="job-1", task_type=task_type, context=context or {}, section_index=section_index)
    t.status = TaskStatus.COMPLETED
    t.claimed_at = claimed_at
    t.completed_at = completed_at
    t.agent_model = agent_model
    if result is not None:
        t.result = result
    return t


class TestComputePipelineTiming:
    def test_empty_tasks(self):
        result = compute_pipeline_timing([])
        assert result["total_wall_seconds"] == 0
        assert result["total_task_seconds"] == 0
        assert result["parallelism_factor"] == 0
        assert result["by_task_type"] == {}
        assert result["by_model"] == {}

    def test_single_task(self):
        tasks = [
            _make_task(TaskType.ANALYZE_FRAMES, "2026-03-01T10:00:00+00:00", "2026-03-01T10:00:05+00:00", "haiku"),
        ]
        result = compute_pipeline_timing(tasks)
        assert result["total_wall_seconds"] == 5.0
        assert result["total_task_seconds"] == 5.0
        assert result["parallelism_factor"] == 1.0

        by_type = result["by_task_type"]
        assert "analyze_frames" in by_type
        assert by_type["analyze_frames"]["count"] == 1
        assert by_type["analyze_frames"]["total_seconds"] == 5.0
        assert by_type["analyze_frames"]["min_seconds"] == 5.0
        assert by_type["analyze_frames"]["max_seconds"] == 5.0
        assert by_type["analyze_frames"]["median_seconds"] == 5.0
        assert by_type["analyze_frames"]["models"] == {"haiku": 1}

        by_model = result["by_model"]
        assert "haiku" in by_model
        assert by_model["haiku"]["task_count"] == 1
        assert by_model["haiku"]["total_seconds"] == 5.0
        assert by_model["haiku"]["avg_seconds"] == 5.0

    def test_multiple_tasks_same_type(self):
        tasks = [
            _make_task(TaskType.ANALYZE_FRAMES, "2026-03-01T10:00:00+00:00", "2026-03-01T10:00:03+00:00", "haiku"),
            _make_task(TaskType.ANALYZE_FRAMES, "2026-03-01T10:00:01+00:00", "2026-03-01T10:00:06+00:00", "haiku"),
            _make_task(TaskType.ANALYZE_FRAMES, "2026-03-01T10:00:02+00:00", "2026-03-01T10:00:04+00:00", "sonnet"),
        ]
        result = compute_pipeline_timing(tasks)
        # Wall time: first claim 10:00:00 to last completion 10:00:06 = 6s
        assert result["total_wall_seconds"] == 6.0
        # Task seconds: 3 + 5 + 2 = 10
        assert result["total_task_seconds"] == 10.0
        # Parallelism: 10 / 6 ≈ 1.667
        assert abs(result["parallelism_factor"] - 10.0 / 6.0) < 0.01

        by_type = result["by_task_type"]["analyze_frames"]
        assert by_type["count"] == 3
        assert by_type["min_seconds"] == 2.0
        assert by_type["max_seconds"] == 5.0
        assert by_type["median_seconds"] == 3.0
        assert by_type["models"] == {"haiku": 2, "sonnet": 1}

    def test_multiple_task_types(self):
        tasks = [
            _make_task(TaskType.ANALYZE_FRAMES, "2026-03-01T10:00:00+00:00", "2026-03-01T10:00:05+00:00", "haiku"),
            _make_task(TaskType.ANNOTATE_SECTION, "2026-03-01T10:00:05+00:00", "2026-03-01T10:00:15+00:00", "sonnet"),
        ]
        result = compute_pipeline_timing(tasks)
        assert "analyze_frames" in result["by_task_type"]
        assert "annotate_section" in result["by_task_type"]
        assert result["by_task_type"]["analyze_frames"]["count"] == 1
        assert result["by_task_type"]["annotate_section"]["count"] == 1

    def test_by_model_aggregation(self):
        tasks = [
            _make_task(TaskType.ANALYZE_FRAMES, "2026-03-01T10:00:00+00:00", "2026-03-01T10:00:04+00:00", "haiku"),
            _make_task(TaskType.ANNOTATE_SECTION, "2026-03-01T10:00:00+00:00", "2026-03-01T10:00:10+00:00", "haiku"),
            _make_task(TaskType.ANALYZE_FRAMES, "2026-03-01T10:00:00+00:00", "2026-03-01T10:00:20+00:00", "sonnet"),
        ]
        result = compute_pipeline_timing(tasks)
        assert result["by_model"]["haiku"]["task_count"] == 2
        assert result["by_model"]["haiku"]["total_seconds"] == 14.0
        assert result["by_model"]["haiku"]["avg_seconds"] == 7.0
        assert result["by_model"]["sonnet"]["task_count"] == 1
        assert result["by_model"]["sonnet"]["total_seconds"] == 20.0

    def test_tasks_without_agent_model(self):
        tasks = [
            _make_task(TaskType.ANALYZE_FRAMES, "2026-03-01T10:00:00+00:00", "2026-03-01T10:00:05+00:00", None),
        ]
        result = compute_pipeline_timing(tasks)
        assert result["by_task_type"]["analyze_frames"]["models"] == {"unknown": 1}
        assert "unknown" in result["by_model"]

    def test_skips_tasks_without_timestamps(self):
        t1 = _make_task(TaskType.ANALYZE_FRAMES, "2026-03-01T10:00:00+00:00", "2026-03-01T10:00:05+00:00", "haiku")
        t2 = Task.create(job_id="job-1", task_type=TaskType.ANALYZE_FRAMES, context={})
        t2.status = TaskStatus.PENDING  # no claimed_at or completed_at
        result = compute_pipeline_timing([t1, t2])
        assert result["total_task_seconds"] == 5.0
        assert result["by_task_type"]["analyze_frames"]["count"] == 1

    def test_skips_failed_tasks(self):
        t1 = _make_task(TaskType.ANALYZE_FRAMES, "2026-03-01T10:00:00+00:00", "2026-03-01T10:00:05+00:00", "haiku")
        t2 = Task.create(job_id="job-1", task_type=TaskType.ANALYZE_FRAMES, context={})
        t2.status = TaskStatus.FAILED
        t2.claimed_at = "2026-03-01T10:00:00+00:00"
        result = compute_pipeline_timing([t1, t2])
        assert result["by_task_type"]["analyze_frames"]["count"] == 1

    def test_payload_chars_tracked_per_type(self):
        ctx = {"analysis": {"frame_descriptions": ["a" * 100]}, "summary": "short"}
        res = {"key_techniques": ["technique1", "technique2"]}
        tasks = [
            _make_task(TaskType.ANALYZE_FRAMES, "2026-03-01T10:00:00+00:00", "2026-03-01T10:00:05+00:00", "haiku",
                       context=ctx, result=res),
            _make_task(TaskType.ANALYZE_FRAMES, "2026-03-01T10:00:01+00:00", "2026-03-01T10:00:06+00:00", "haiku",
                       context={"small": True}, result={"ok": True}),
        ]
        result = compute_pipeline_timing(tasks)
        by_type = result["by_task_type"]["analyze_frames"]

        assert "context_chars" in by_type
        assert "result_chars" in by_type
        assert by_type["context_chars"]["total"] == _payload_chars(ctx) + _payload_chars({"small": True})
        assert by_type["context_chars"]["max"] == _payload_chars(ctx)
        assert by_type["result_chars"]["total"] == _payload_chars(res) + _payload_chars({"ok": True})

    def test_total_payload_chars(self):
        tasks = [
            _make_task(TaskType.ANALYZE_FRAMES, "2026-03-01T10:00:00+00:00", "2026-03-01T10:00:05+00:00", "haiku",
                       context={"data": "x" * 500}, result={"out": "y" * 200}),
            _make_task(TaskType.ANNOTATE_SECTION, "2026-03-01T10:00:05+00:00", "2026-03-01T10:00:15+00:00", "sonnet",
                       context={"data": "z" * 300}, result={"out": "w" * 100}),
        ]
        result = compute_pipeline_timing(tasks)
        expected_ctx = _payload_chars({"data": "x" * 500}) + _payload_chars({"data": "z" * 300})
        expected_res = _payload_chars({"out": "y" * 200}) + _payload_chars({"out": "w" * 100})
        assert result["total_context_chars"] == expected_ctx
        assert result["total_result_chars"] == expected_res

    def test_payload_chars_none_result(self):
        tasks = [
            _make_task(TaskType.ANALYZE_FRAMES, "2026-03-01T10:00:00+00:00", "2026-03-01T10:00:05+00:00", "haiku",
                       context={"some": "data"}),
        ]
        result = compute_pipeline_timing(tasks)
        assert result["by_task_type"]["analyze_frames"]["result_chars"]["total"] == 0

    def test_empty_returns_zero_payload_totals(self):
        result = compute_pipeline_timing([])
        assert result.get("total_context_chars", 0) == 0
        assert result.get("total_result_chars", 0) == 0


class TestPayloadChars:
    def test_none(self):
        assert _payload_chars(None) == 0

    def test_empty_dict(self):
        assert _payload_chars({}) == 0

    def test_dict(self):
        d = {"key": "value"}
        assert _payload_chars(d) == len('{"key": "value"}')

    def test_list(self):
        lst = [1, 2, 3]
        assert _payload_chars(lst) == len("[1, 2, 3]")
