"""Tests for flat file storage helpers."""

import json
from pathlib import Path
from visulize.storage import Storage
from visulize.work.models import Job, Task, TaskType, Section
from visulize.topic_index import TopicIndex


class TestStorage:
    def test_init_creates_data_dir(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        assert store.data_dir.exists()

    def test_save_and_load_job(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="https://youtube.com/watch?v=abc")
        store.save_job(job)
        loaded = store.load_job(job.id)
        assert loaded.id == job.id
        assert loaded.source == job.source

    def test_load_nonexistent_job_returns_none(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        assert store.load_job("nonexistent") is None

    def test_list_jobs(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        j1 = Job.create(source="a.mp4")
        j2 = Job.create(source="b.mp4")
        store.save_job(j1)
        store.save_job(j2)
        jobs = store.list_jobs()
        assert len(jobs) == 2

    def test_save_and_load_tasks(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        t1 = Task.create(job_id=job.id, task_type=TaskType.ANALYZE_FRAMES, context={"x": 1})
        t2 = Task.create(job_id=job.id, task_type=TaskType.SUMMARIZE_TRANSCRIPT, context={"y": 2})
        store.save_tasks(job.id, [t1, t2])
        loaded = store.load_tasks(job.id)
        assert len(loaded) == 2
        assert loaded[0].id == t1.id

    def test_update_task(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        task = Task.create(job_id=job.id, task_type=TaskType.ANALYZE_FRAMES, context={})
        store.save_tasks(job.id, [task])
        task.claim()
        store.update_task(job.id, task)
        loaded = store.load_tasks(job.id)
        assert loaded[0].status.value == "claimed"

    def test_save_and_load_manifest(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        sections = [Section(index=0, start=0.0, end=10.0, transcript="hello", keyframe_paths=[])]
        store.save_manifest(job.id, sections, {"title": "Test Video"})
        manifest = store.load_manifest(job.id)
        assert manifest["video_meta"]["title"] == "Test Video"
        assert len(manifest["sections"]) == 1

    def test_get_job_dir(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        job_dir = store.get_job_dir(job.id)
        assert job_dir.exists()

    def test_update_manifest_sections(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        sections = [Section(index=0, start=0.0, end=10.0, transcript="hi", keyframe_paths=[])]
        store.save_manifest(job.id, sections, {"title": "Test"})

        job_dir = store.get_job_dir(job.id)
        enriched = [
            {
                "section_index": 0,
                "keyframe_paths": [
                    f"/old/path/sections/000/keyframes/f0.png",
                ],
                "analysis": {"techniques_observed": ["Shading"]},
                "summary": {"summary": "Overview section"},
                "annotations": {"section_title": "Introduction"},
            },
        ]
        store.update_manifest_sections(job.id, enriched)
        manifest = store.load_manifest(job.id)
        # video_meta should be preserved
        assert manifest["video_meta"]["title"] == "Test"
        # sections should be the enriched data
        assert len(manifest["sections"]) == 1
        sec = manifest["sections"][0]
        assert sec["section_index"] == 0
        assert sec["annotations"]["section_title"] == "Introduction"
        # keyframe_paths should be relative, not absolute
        assert not sec["keyframe_paths"][0].startswith("/")
        assert "sections/000/keyframes/f0.png" in sec["keyframe_paths"][0]

    def test_save_and_load_transcript(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        transcript = {"segments": [{"start": 0, "end": 5, "text": "hello"}]}
        store.save_transcript(job.id, transcript)
        loaded = store.load_transcript(job.id)
        assert loaded["segments"][0]["text"] == "hello"


class TestTopicIndexStorage:
    def test_save_and_load(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)

        idx = TopicIndex()
        idx.add("Color Ramp", task_id="t1", section_index=0)
        idx.add("Noise Texture", task_id="t2", section_index=1)
        store.save_topic_index(job.id, idx)

        loaded = store.load_topic_index(job.id)
        assert loaded is not None
        assert len(loaded._entries) == 2
        assert loaded.to_dict() == idx.to_dict()

    def test_load_returns_none_when_missing(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        assert store.load_topic_index(job.id) is None

    def test_load_returns_none_on_unknown_job(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        result = store.load_topic_index("nonexistent")
        assert result is None
