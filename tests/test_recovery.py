"""Tests for pipeline stage recovery."""

import pytest
from unittest.mock import patch, MagicMock
from visulize.work.models import Job, JobStatus, Section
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
