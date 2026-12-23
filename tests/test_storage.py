"""Tests for flat file storage helpers."""

import json
from datetime import datetime, timezone, timedelta
from pathlib import Path
from visulize.storage import Storage
from visulize.work.models import Job, JobStatus, Task, TaskType, Section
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

    def test_long_topic_source_is_not_a_video_path(self, tmp_path):
        """Research jobs keep their topic in source; it can be longer than a file name may be."""
        from visulize.pipeline.runner import _find_video

        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="procedural leaf textures " * 40)
        store.save_job(job)
        assert store.get_video_path(job.id) is None
        assert _find_video(store.get_job_dir(job.id), job.source) is None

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


class TestVariantStorage:
    def _setup(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        # Create a keyframes directory with a frame
        job_dir = store.get_job_dir(job.id)
        kf_dir = job_dir / "sections" / "005" / "keyframes"
        kf_dir.mkdir(parents=True)
        (kf_dir / "frame_001.png").write_bytes(b"fake png")
        return store, job

    def test_save_and_load_variant(self, tmp_path):
        store, job = self._setup(tmp_path)
        job_dir = store.get_job_dir(job.id)
        variant_path = job_dir / "sections" / "005" / "keyframes" / "variants" / "frame_001_crop_0.png"
        variant_path.parent.mkdir(parents=True)
        variant_path.write_bytes(b"cropped")

        store.save_variant(job.id, section_index=5, source_frame="frame_001.png",
                           variant_path=str(variant_path),
                           metadata={"operation": "crop", "params": {"x": 0}})

        variants = store.load_variants(job.id, section_index=5, source_frame="frame_001.png")
        assert len(variants) == 1
        assert variants[0]["operation"] == "crop"
        assert variants[0]["variant"] == "frame_001_crop_0.png"

    def test_load_variants_empty(self, tmp_path):
        store, job = self._setup(tmp_path)
        variants = store.load_variants(job.id, section_index=5, source_frame="frame_001.png")
        assert variants == []

    def test_multiple_variants(self, tmp_path):
        store, job = self._setup(tmp_path)
        job_dir = store.get_job_dir(job.id)
        v_dir = job_dir / "sections" / "005" / "keyframes" / "variants"
        v_dir.mkdir(parents=True)

        for i, op in enumerate(["crop", "callouts"]):
            vp = v_dir / f"frame_001_{op}_{i}.png"
            vp.write_bytes(b"data")
            store.save_variant(job.id, 5, "frame_001.png", str(vp),
                               {"operation": op})

        variants = store.load_variants(job.id, 5, "frame_001.png")
        assert len(variants) == 2

    def test_get_best_variant(self, tmp_path):
        store, job = self._setup(tmp_path)
        job_dir = store.get_job_dir(job.id)
        v_dir = job_dir / "sections" / "005" / "keyframes" / "variants"
        v_dir.mkdir(parents=True)

        for purpose in ["overview", "detail"]:
            vp = v_dir / f"frame_001_{purpose}.png"
            vp.write_bytes(b"data")
            store.save_variant(job.id, 5, "frame_001.png", str(vp),
                               {"operation": "crop", "purpose": purpose})

        best = store.get_best_variant(job.id, 5, "frame_001.png", purpose="detail")
        assert best is not None
        assert "detail" in best.name

    def test_get_best_variant_none(self, tmp_path):
        store, job = self._setup(tmp_path)
        best = store.get_best_variant(job.id, 5, "frame_001.png", purpose="nonexistent")
        assert best is None


class TestDeleteJob:
    def test_delete_job(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        # Verify job exists
        assert store.load_job(job.id) is not None
        # Delete it
        assert store.delete_job(job.id) is True
        # Verify it is gone
        assert store.load_job(job.id) is None

    def test_delete_job_nonexistent(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        assert store.delete_job("nonexistent-id") is False

    def test_cleanup_stale_jobs(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")

        # Job 1: ERROR + old (should be deleted)
        j1 = Job.create(source="a.mp4")
        j1.update_status(JobStatus.ERROR)
        j1.error = "old failure"
        old_time = (datetime.now(timezone.utc) - timedelta(days=60)).isoformat()
        j1.updated_at = old_time
        store.save_job(j1)

        # Job 2: ERROR + recent (should NOT be deleted)
        j2 = Job.create(source="b.mp4")
        j2.update_status(JobStatus.ERROR)
        j2.error = "recent failure"
        store.save_job(j2)

        # Job 3: READY + old (should NOT be deleted, not ERROR)
        j3 = Job.create(source="c.mp4")
        j3.update_status(JobStatus.READY)
        j3.updated_at = old_time
        store.save_job(j3)

        deleted = store.cleanup_stale_jobs(max_age_days=30)

        # Only j1 should be deleted
        assert len(deleted) == 1
        assert j1.id in deleted
        # j2 and j3 should still exist
        assert store.load_job(j2.id) is not None
        assert store.load_job(j3.id) is not None
        # j1 should be gone
        assert store.load_job(j1.id) is None
