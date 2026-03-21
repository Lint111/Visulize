"""Tests for data models."""

import json
from visulize.work.models import Job, Task, Section, TaskType, JobStatus, TaskStatus


class TestJob:
    def test_create_job(self):
        job = Job.create(source="https://youtube.com/watch?v=abc", options={"whisper_model": "base"})
        assert job.source == "https://youtube.com/watch?v=abc"
        assert job.status == JobStatus.DOWNLOADING
        assert job.progress == 0.0
        assert job.options["whisper_model"] == "base"
        assert job.id  # non-empty

    def test_job_to_dict_roundtrip(self):
        job = Job.create(source="test.mp4")
        d = job.to_dict()
        restored = Job.from_dict(d)
        assert restored.id == job.id
        assert restored.source == job.source
        assert restored.status == job.status

    def test_job_update_status(self):
        job = Job.create(source="test.mp4")
        job.update_status(JobStatus.TRANSCRIBING, progress=0.2)
        assert job.status == JobStatus.TRANSCRIBING
        assert job.progress == 0.2


class TestTask:
    def test_create_task(self):
        task = Task.create(
            job_id="job-1",
            task_type=TaskType.ANALYZE_FRAMES,
            section_index=0,
            context={"frame_paths": ["/tmp/f1.png"]},
        )
        assert task.job_id == "job-1"
        assert task.type == TaskType.ANALYZE_FRAMES
        assert task.status == TaskStatus.PENDING
        assert task.section_index == 0

    def test_task_claim(self):
        task = Task.create(job_id="job-1", task_type=TaskType.ANALYZE_FRAMES, context={})
        task.claim()
        assert task.status == TaskStatus.CLAIMED
        assert task.claimed_at is not None

    def test_task_complete(self):
        task = Task.create(job_id="job-1", task_type=TaskType.ANALYZE_FRAMES, context={})
        task.claim()
        task.complete(result={"analysis": "test"})
        assert task.status == TaskStatus.COMPLETED
        assert task.result == {"analysis": "test"}
        assert task.completed_at is not None

    def test_task_fail(self):
        task = Task.create(job_id="job-1", task_type=TaskType.ANALYZE_FRAMES, context={}, max_retries=0)
        task.claim()
        task.fail(reason="OCR crashed")
        assert task.status == TaskStatus.FAILED
        assert task.error == "OCR crashed"

    def test_task_to_dict_roundtrip(self):
        task = Task.create(
            job_id="job-1",
            task_type=TaskType.SUMMARIZE_TRANSCRIPT,
            section_index=2,
            context={"transcript": "hello"},
            depends_on=["task-a", "task-b"],
        )
        d = task.to_dict()
        restored = Task.from_dict(d)
        assert restored.id == task.id
        assert restored.type == task.type
        assert restored.depends_on == ["task-a", "task-b"]

    def test_task_agent_model_default_none(self):
        task = Task.create(job_id="job-1", task_type=TaskType.ANALYZE_FRAMES, context={})
        assert task.agent_model is None

    def test_task_claim_with_agent_model(self):
        task = Task.create(job_id="job-1", task_type=TaskType.ANALYZE_FRAMES, context={})
        task.claim(agent_model="haiku")
        assert task.status == TaskStatus.CLAIMED
        assert task.claimed_at is not None
        assert task.agent_model == "haiku"

    def test_task_claim_without_agent_model(self):
        task = Task.create(job_id="job-1", task_type=TaskType.ANALYZE_FRAMES, context={})
        task.claim()
        assert task.status == TaskStatus.CLAIMED
        assert task.agent_model is None

    def test_task_duration_seconds(self):
        task = Task.create(job_id="job-1", task_type=TaskType.ANALYZE_FRAMES, context={})
        task.claimed_at = "2026-03-01T10:00:00+00:00"
        task.completed_at = "2026-03-01T10:00:05.5+00:00"
        assert task.duration_seconds == 5.5

    def test_task_duration_seconds_none_when_not_completed(self):
        task = Task.create(job_id="job-1", task_type=TaskType.ANALYZE_FRAMES, context={})
        task.claim()
        assert task.duration_seconds is None

    def test_task_duration_seconds_none_when_not_claimed(self):
        task = Task.create(job_id="job-1", task_type=TaskType.ANALYZE_FRAMES, context={})
        assert task.duration_seconds is None

    def test_task_agent_model_roundtrip(self):
        task = Task.create(job_id="job-1", task_type=TaskType.ANALYZE_FRAMES, context={})
        task.claim(agent_model="sonnet")
        task.complete(result={"x": 1})
        d = task.to_dict()
        assert d["agent_model"] == "sonnet"
        restored = Task.from_dict(d)
        assert restored.agent_model == "sonnet"

    def test_task_from_dict_missing_agent_model(self):
        """Backward compat: old persisted tasks without agent_model field."""
        d = {
            "id": "abc123", "job_id": "job1", "type": "analyze_frames",
            "status": "completed", "section_index": 0, "depends_on": [],
            "context": {}, "result": {}, "claimed_at": "2026-03-01T10:00:00+00:00",
            "completed_at": "2026-03-01T10:00:05+00:00", "error": None,
        }
        task = Task.from_dict(d)
        assert task.agent_model is None

    def test_task_from_dict_handles_unknown_status(self):
        task_dict = {
            "id": "abc123",
            "job_id": "job1",
            "type": "analyze_frames",
            "status": "in_progress",  # Invalid — not a valid TaskStatus value
            "section_index": 0,
            "depends_on": [],
            "context": {},
            "result": None,
            "claimed_at": None,
            "completed_at": None,
            "error": None,
        }
        task = Task.from_dict(task_dict)
        assert task.status == TaskStatus.PENDING

    def test_task_retry_on_fail(self):
        """First 2 fail() calls should retry (PENDING), third should FAIL."""
        task = Task.create(job_id="job-1", task_type=TaskType.ANALYZE_FRAMES, context={})
        assert task.retry_count == 0
        assert task.max_retries == 2

        # First fail — retry 1/2
        task.claim()
        task.fail(reason="error 1")
        assert task.status == TaskStatus.PENDING
        assert task.retry_count == 1
        assert task.error is None
        assert task.claimed_at is None

        # Second fail — retry 2/2
        task.claim()
        task.fail(reason="error 2")
        assert task.status == TaskStatus.PENDING
        assert task.retry_count == 2
        assert task.error is None
        assert task.claimed_at is None

        # Third fail — exhausted retries, FAILED
        task.claim()
        task.fail(reason="error 3")
        assert task.status == TaskStatus.FAILED
        assert task.retry_count == 2
        assert task.error == "error 3"

    def test_task_retry_count_serialization(self):
        """to_dict()/from_dict() roundtrip preserves retry_count and max_retries."""
        task = Task.create(job_id="job-1", task_type=TaskType.ANALYZE_FRAMES, context={})
        task.claim()
        task.fail(reason="transient")  # retry_count becomes 1
        assert task.retry_count == 1

        d = task.to_dict()
        assert d["retry_count"] == 1
        assert d["max_retries"] == 2

        restored = Task.from_dict(d)
        assert restored.retry_count == 1
        assert restored.max_retries == 2

    def test_task_max_retries_custom(self):
        """Task with max_retries=5 retries 5 times before failing."""
        task = Task.create(
            job_id="job-1", task_type=TaskType.ANALYZE_FRAMES,
            context={}, max_retries=5,
        )
        assert task.max_retries == 5

        for i in range(5):
            task.claim()
            task.fail(reason=f"error {i}")
            assert task.status == TaskStatus.PENDING, f"Should retry at attempt {i+1}"
            assert task.retry_count == i + 1

        # 6th fail should be terminal
        task.claim()
        task.fail(reason="final error")
        assert task.status == TaskStatus.FAILED
        assert task.error == "final error"

    def test_task_from_dict_missing_retry_fields(self):
        """Backward compat: old persisted tasks without retry fields."""
        d = {
            "id": "abc123", "job_id": "job1", "type": "analyze_frames",
            "status": "pending", "section_index": 0, "depends_on": [],
            "context": {}, "result": None, "claimed_at": None,
            "completed_at": None, "error": None,
        }
        task = Task.from_dict(d)
        assert task.retry_count == 0
        assert task.max_retries == 2


class TestSection:
    def test_create_section(self):
        s = Section(index=0, start=0.0, end=15.5, transcript="Hello world", keyframe_paths=[])
        assert s.duration == 15.5

    def test_section_to_dict_roundtrip(self):
        s = Section(index=1, start=10.0, end=25.0, transcript="test", keyframe_paths=["/a.png"])
        d = s.to_dict()
        restored = Section.from_dict(d)
        assert restored.index == 1
        assert restored.keyframe_paths == ["/a.png"]


def test_derive_shader_math_task_type():
    assert TaskType.DERIVE_SHADER_MATH == "derive_shader_math"
    assert TaskType("derive_shader_math") == TaskType.DERIVE_SHADER_MATH


def test_source_ref_to_dict_roundtrip():
    from visulize.work.models import SourceRef
    ref = SourceRef(source_id="abc123", source_type="pdf", title="Space Colonization Algorithm", url="https://example.com/paper.pdf", location="pages 12-15")
    d = ref.to_dict()
    assert d["source_id"] == "abc123"
    assert d["source_type"] == "pdf"
    restored = SourceRef.from_dict(d)
    assert restored.title == ref.title
    assert restored.location == ref.location

def test_reference_to_dict_roundtrip():
    from visulize.work.models import Reference
    ref = Reference(title="Algorithmic Beauty of Plants", url=None, doi="10.1007/978-1-4613-8476-2", context="As shown by Prusinkiewicz [2]", relevance=0.95)
    d = ref.to_dict()
    assert d["doi"] == "10.1007/978-1-4613-8476-2"
    assert d["relevance"] == 0.95
    restored = Reference.from_dict(d)
    assert restored.title == ref.title

def test_section_source_ref_optional():
    from visulize.work.models import Section
    s = Section(index=0, start=0.0, end=30.0, transcript="hello")
    d = s.to_dict()
    assert d.get("source_ref") is None
    restored = Section.from_dict(d)
    assert restored.source_ref is None

def test_section_with_source_ref():
    from visulize.work.models import Section, SourceRef
    ref = SourceRef("id1", "video", "Tutorial", "https://yt.com/abc", "0:05:00-0:10:00")
    s = Section(index=0, start=0.0, end=30.0, transcript="hello", source_ref=ref)
    d = s.to_dict()
    assert d["source_ref"]["source_type"] == "video"
    restored = Section.from_dict(d)
    assert restored.source_ref.title == "Tutorial"

def test_job_deferred_sources():
    from visulize.work.models import Job
    job = Job.create(source="tree procedural generation", options={"mode": "research", "budget": 10})
    job.deferred_sources = [{"url": "https://example.com", "title": "Paper", "score": 0.7}]
    d = job.to_dict()
    assert len(d["deferred_sources"]) == 1
    restored = Job.from_dict(d)
    assert restored.deferred_sources[0]["title"] == "Paper"

def test_task_type_search_and_triage():
    from visulize.work.models import TaskType
    assert TaskType.SEARCH_SOURCES == "search_sources"
    assert TaskType.TRIAGE_SOURCES == "triage_sources"
