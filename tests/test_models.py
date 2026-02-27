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
        task = Task.create(job_id="job-1", task_type=TaskType.ANALYZE_FRAMES, context={})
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
