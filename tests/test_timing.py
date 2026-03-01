"""Tests for pipeline timing computation."""

from visulize.pipeline.timing import compute_pipeline_timing
from visulize.work.models import Task, TaskType, TaskStatus


def _make_task(
    task_type: TaskType,
    claimed_at: str,
    completed_at: str,
    agent_model: str | None = None,
    section_index: int | None = None,
) -> Task:
    t = Task.create(job_id="job-1", task_type=task_type, context={}, section_index=section_index)
    t.status = TaskStatus.COMPLETED
    t.claimed_at = claimed_at
    t.completed_at = completed_at
    t.agent_model = agent_model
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
