"""Tests for pipeline stage recovery."""

from concurrent.futures import Future, ThreadPoolExecutor

import pytest
from unittest.mock import patch, MagicMock
from visulize.work.models import Job, JobStatus, Section, TaskType
from visulize.work.queue import WorkQueue
from visulize.work.scheduler import Scheduler
from visulize.storage import Storage


class TestResumePipeline:
    def test_nonexistent_job_raises(self, tmp_path):
        """resume_pipeline raises ValueError for a job that does not exist."""
        from visulize.pipeline.runner import resume_pipeline

        store = Storage(data_dir=tmp_path / "data")
        with pytest.raises(ValueError, match="not found"):
            resume_pipeline("nonexistent-id", store)

    def test_non_error_job_raises(self, tmp_path):
        """resume_pipeline raises ValueError when job is not in ERROR state."""
        from visulize.pipeline.runner import resume_pipeline

        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        job.update_status(JobStatus.READY)
        store.save_job(job)

        with pytest.raises(ValueError, match="not in ERROR state"):
            resume_pipeline(job.id, store)

    @patch("visulize.pipeline.runner._run_progressive_phase2")
    @patch("visulize.pipeline.runner._run_progressive_phase1")
    def test_missing_transcript_resumes_from_transcription(
        self, mock_phase1, mock_phase2, tmp_path
    ):
        """When no transcript exists, resume from transcription (full restart)."""
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        job.update_status(JobStatus.ERROR)
        job.error = "Transcription failed"
        store.save_job(job)

        # No transcript saved anywhere
        from visulize.pipeline.runner import resume_pipeline

        result = resume_pipeline(job.id, store)

        assert result["resumed_from"] == "transcription"
        assert result["job_id"] == job.id
        mock_phase1.assert_called_once_with(job.id, store)
        mock_phase2.assert_called_once_with(job.id, store)

    @patch("visulize.pipeline.runner._run_progressive_phase2")
    @patch("visulize.pipeline.runner._run_progressive_phase1")
    def test_has_transcript_no_manifest_resumes_from_segmentation(
        self, mock_phase1, mock_phase2, tmp_path
    ):
        """When transcript exists but no manifest, resume from segmentation."""
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        job.update_status(JobStatus.ERROR)
        job.error = "Segmentation failed"
        store.save_job(job)

        # Save a transcript in the job directory
        store.save_transcript(job.id, {
            "segments": [{"start": 0, "end": 30, "text": "hello world"}],
        })

        from visulize.pipeline.runner import resume_pipeline

        result = resume_pipeline(job.id, store)

        assert result["resumed_from"] == "segmentation"
        assert result["job_id"] == job.id
        mock_phase1.assert_called_once_with(job.id, store)
        mock_phase2.assert_called_once_with(job.id, store)

    @patch("visulize.pipeline.runner._run_progressive_phase2")
    def test_incomplete_chunks_resumes_from_chunk_downloads(
        self, mock_phase2, tmp_path
    ):
        """When manifest exists but highres_chunks are incomplete, resume Phase 2."""
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        job.update_status(JobStatus.ERROR)
        job.error = "Chunk download failed"
        # Simulate: 3 total chunks, only chunk 0 ready
        job.highres_chunks = {"ready": [0], "total": 3, "method": "download_sections"}
        store.save_job(job)

        # Save transcript and manifest so earlier stages look complete
        store.save_transcript(job.id, {
            "segments": [{"start": 0, "end": 90, "text": "content"}],
        })
        sections = [
            Section(index=i, start=i * 30.0, end=(i + 1) * 30.0,
                    transcript="chunk", keyframe_paths=[])
            for i in range(3)
        ]
        store.save_manifest(job.id, sections, {"title": "Test"})

        from visulize.pipeline.runner import resume_pipeline

        result = resume_pipeline(job.id, store)

        assert result["resumed_from"] == "chunk_downloads"
        assert result["job_id"] == job.id
        mock_phase2.assert_called_once_with(job.id, store)

    def test_all_stages_complete_clears_error(self, tmp_path):
        """When all pipeline stages are done, just clear the error and set READY."""
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        job.update_status(JobStatus.ERROR)
        job.error = "Some transient error after pipeline finished"
        # All chunks ready
        job.highres_chunks = {"ready": [0, 1], "total": 2, "method": "ref_assets_cache"}
        store.save_job(job)

        # Save transcript and manifest
        store.save_transcript(job.id, {
            "segments": [{"start": 0, "end": 60, "text": "content"}],
        })
        sections = [
            Section(index=i, start=i * 30.0, end=(i + 1) * 30.0,
                    transcript="chunk", keyframe_paths=["/f.png"])
            for i in range(2)
        ]
        store.save_manifest(job.id, sections, {"title": "Test"})

        from visulize.pipeline.runner import resume_pipeline

        result = resume_pipeline(job.id, store)

        assert result["resumed_from"] == "task_processing"
        assert result["new_status"] == "ready"
        # Verify error was cleared
        loaded = store.load_job(job.id)
        assert loaded.status == JobStatus.READY
        assert loaded.error is None

    @patch("visulize.pipeline.runner._run_progressive_phase2")
    @patch("visulize.pipeline.runner._run_progressive_phase1")
    def test_resume_catches_phase_failure(self, mock_phase1, mock_phase2, tmp_path):
        """If the resumed pipeline fails again, job goes back to ERROR."""
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        job.update_status(JobStatus.ERROR)
        job.error = "Original error"
        store.save_job(job)

        # No transcript — will try to resume from transcription
        mock_phase1.side_effect = RuntimeError("ffmpeg not found")

        from visulize.pipeline.runner import resume_pipeline

        result = resume_pipeline(job.id, store)

        assert result["resumed_from"] == "transcription"
        # Job should be back in ERROR state with new error message
        loaded = store.load_job(job.id)
        assert loaded.status == JobStatus.ERROR
        assert "ffmpeg not found" in loaded.error


def _chunked_job(tmp_path, *, ready, status=JobStatus.ERROR, sections=3):
    store = Storage(data_dir=tmp_path / "data")
    job = Job.create(source="https://youtube.com/watch?v=test")
    job.update_status(status)
    job.highres_chunks = {"ready": ready, "total": sections, "method": "download_sections"}
    store.save_job(job)
    store.save_transcript(job.id, {"segments": [{"start": 0, "end": 90, "text": "content"}]})
    store.save_manifest(job.id, [
        Section(index=i, start=i * 30.0, end=(i + 1) * 30.0, transcript=f"part {i}", keyframe_paths=[])
        for i in range(sections)
    ], {"title": "Test"})
    return store, job


def _fake_downloads(monkeypatch, frames=lambda idx: [{"path": f"/f{idx}.png"}]):
    """Replace chunk download and frame extraction; returns the chunk indices asked for."""
    asked = []

    def download(source, chunk_index, start, end, output_dir):
        asked.append(chunk_index)
        return output_dir / f"chunk_{chunk_index:03d}.mp4"

    monkeypatch.setattr("visulize.pipeline.runner.download_chunk", download)
    monkeypatch.setattr(
        "visulize.pipeline.runner.extract_keyframes",
        lambda path, *a, **kw: frames(int(path.stem.split("_")[1])),
    )
    return asked


class TestResumeInterruptedChunks:
    def test_finished_chunks_are_not_downloaded_or_analyzed_again(self, tmp_path, monkeypatch):
        from visulize.pipeline.runner import resume_pipeline

        store, job = _chunked_job(tmp_path, ready=[0])
        # Chunk 1 had its task spawned but was interrupted before it was marked ready.
        for idx in (0, 1):
            WorkQueue(store).create_task(job.id, TaskType.ANALYZE_FRAMES, context={}, section_index=idx)
        asked = _fake_downloads(monkeypatch)
        started = []

        result = resume_pipeline(
            job.id, store, on_started=lambda: started.append(store.load_job(job.id).status))

        assert result["new_status"] == "ready"
        assert started == [JobStatus.DOWNLOADING_CHUNKS]  # the runner stops on a job in ERROR
        assert asked == [1, 2]
        assert sorted(store.load_job(job.id).highres_chunks["ready"]) == [0, 1, 2]
        assert sorted(t.section_index for t in store.load_tasks(job.id)) == [0, 1, 2]

    def test_a_pipeline_held_by_another_run_is_refused(self, tmp_path):
        from visulize.pipeline.runner import resume_pipeline
        from visulize.process_registry import pipeline_claim

        store, job = _chunked_job(tmp_path, ready=[])
        with pipeline_claim(store.get_job_dir(job.id)) as claimed:
            assert claimed
            with pytest.raises(ValueError, match="already has a running pipeline"):
                resume_pipeline(job.id, store)
        assert store.load_job(job.id).status == JobStatus.ERROR

    def test_resume_job_tool(self, tmp_path, monkeypatch):
        from visulize import server

        store, job = _chunked_job(tmp_path, ready=[0, 1, 2])
        job.options["auto_execute"] = "claude"
        store.save_job(job)
        started = []
        monkeypatch.setattr(server, "_start_auto_runner_from_options",
                            lambda job_id, *a: started.append(job_id))
        monkeypatch.setattr(server._executor, "submit", _run_now)

        assert server._handle_resume_job(job.id, store)["status"] == "resuming"
        assert store.load_job(job.id).status == JobStatus.READY
        assert started == [job.id]
        assert "has not failed" in server._handle_resume_job(job.id, store)["error"]


def _run_now(fn, *args, **kwargs):
    future = Future()
    future.set_result(fn(*args, **kwargs))
    return future


class TestAnnotationWaitsForFrames:
    def _summarize(self, store, job, idx):
        queue = WorkQueue(store)
        task = queue.create_task(job.id, TaskType.SUMMARIZE_TRANSCRIPT,
                                 context={"transcript": "t"}, section_index=idx)
        queue.submit_result(task.id, job.id, {"summary": "s"})

    def _types(self, store, job):
        return [(t.type, t.section_index) for t in store.load_tasks(job.id)]

    def test_summary_done_before_its_chunk_does_not_annotate_without_frames(self, tmp_path, monkeypatch):
        from visulize.pipeline.runner import _run_progressive_phase2

        store, job = _chunked_job(tmp_path, ready=[], status=JobStatus.PARTIAL_READY, sections=2)
        self._summarize(store, job, 0)
        self._summarize(store, job, 1)
        assert not any(t == TaskType.ANNOTATE_SECTION for t, _ in self._types(store, job))

        # Section 1 yields no frames: only it goes on from the transcript alone.
        _fake_downloads(monkeypatch, frames=lambda idx: [] if idx == 1 else [{"path": "/f.png"}])
        _run_progressive_phase2(job.id, store)
        types = self._types(store, job)
        assert (TaskType.ANALYZE_FRAMES, 0) in types and (TaskType.ANNOTATE_SECTION, 0) not in types
        assert (TaskType.ANNOTATE_SECTION, 1) in types

        analyze = next(t for t in store.load_tasks(job.id) if t.type == TaskType.ANALYZE_FRAMES)
        WorkQueue(store).submit_result(analyze.id, job.id, {"analysis": {}})
        annotate = next(t for t in store.load_tasks(job.id)
                        if t.type == TaskType.ANNOTATE_SECTION and t.section_index == 0)
        assert annotate.context["frame_paths"] == ["/f.png"]

    def test_topics_are_not_consolidated_while_sections_are_outstanding(self, tmp_path):
        store, job = _chunked_job(tmp_path, ready=[0], status=JobStatus.DOWNLOADING_CHUNKS, sections=2)
        self._summarize(store, job, 0)
        queue = WorkQueue(store)
        annotate = next(t for t in store.load_tasks(job.id) if t.type == TaskType.ANNOTATE_SECTION)
        queue.submit_result(annotate.id, job.id, {"section_title": "one"})
        assert not any(t == TaskType.CONSOLIDATE_TOPICS for t, _ in self._types(store, job))

        self._summarize(store, job, 1)
        job = store.load_job(job.id)
        job.highres_chunks["ready"] = [0, 1]
        store.save_job(job)
        Scheduler(queue, store).release_sections(job.id, [1])
        annotate = next(t for t in store.load_tasks(job.id)
                        if t.type == TaskType.ANNOTATE_SECTION and t.section_index == 1)
        queue.submit_result(annotate.id, job.id, {"section_title": "two"})
        consolidate = next(t for t in store.load_tasks(job.id) if t.type == TaskType.CONSOLIDATE_TOPICS)
        assert [s["section_index"] for s in consolidate.context["all_sections"]] == [0, 1]


def test_tasks_created_while_others_are_claimed_are_not_lost(tmp_path):
    """The pipeline creates tasks while the executor claims: neither may drop the other's save."""
    store = Storage(data_dir=tmp_path / "data")
    job = Job.create(source="test.mp4")
    store.save_job(job)

    def create(worker):
        for i in range(10):
            WorkQueue(Storage(store.data_dir)).create_task(
                job.id, TaskType.SUMMARIZE_TRANSCRIPT, context={}, section_index=worker * 100 + i)

    def claim(_):
        for _ in range(10):
            WorkQueue(Storage(store.data_dir)).poll_and_claim(job.id, limit=2)

    with ThreadPoolExecutor(6) as pool:
        futures = [pool.submit(fn, w) for w in range(3) for fn in (create, claim)]
        for f in futures:
            f.result()
    assert len(store.load_tasks(job.id)) == 30
