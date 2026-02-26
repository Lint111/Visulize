"""Tests for the background pipeline runner."""

from unittest.mock import patch, MagicMock
from pathlib import Path
from visulize.pipeline.runner import run_pipeline
from visulize.work.models import Job, JobStatus
from visulize.storage import Storage


class TestRunPipeline:
    @patch("visulize.pipeline.runner.extract_keyframes")
    @patch("visulize.pipeline.runner.build_sections")
    @patch("visulize.pipeline.runner.detect_scenes")
    @patch("visulize.pipeline.runner.get_transcript")
    @patch("visulize.pipeline.runner._find_video")
    @patch("visulize.pipeline.runner.download_video")
    def test_full_pipeline_produces_tasks(
        self,
        mock_download,
        mock_find_video,
        mock_transcript,
        mock_scenes,
        mock_sections,
        mock_extract,
        tmp_path,
    ):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="https://youtube.com/watch?v=test")
        store.save_job(job)

        mock_download.return_value = {
            "id": "test",
            "title": "Test Video",
            "duration": 30,
        }
        mock_find_video.return_value = Path("/fake/video.mp4")
        mock_transcript.return_value = {
            "language": "en",
            "segments": [{"start": 0, "end": 30, "text": "hi"}],
        }
        mock_scenes.return_value = [(0.0, 15.0), (15.0, 30.0)]
        mock_sections.return_value = [
            {
                "index": 0,
                "start": 0.0,
                "end": 15.0,
                "transcript": "hi",
                "dir_name": "000",
                "timestamp_range": [0.0, 15.0],
            },
            {
                "index": 1,
                "start": 15.0,
                "end": 30.0,
                "transcript": "there",
                "dir_name": "001",
                "timestamp_range": [15.0, 30.0],
            },
        ]
        mock_extract.return_value = [{"path": "/f.png", "timestamp": 7.5}]

        run_pipeline(job.id, store)

        # Job should be ready
        loaded_job = store.load_job(job.id)
        assert loaded_job.status == JobStatus.READY
        assert loaded_job.progress == 1.0

        # Tasks should exist
        tasks = store.load_tasks(job.id)
        assert len(tasks) == 4  # 2 sections * 2 task types

        # Manifest should exist
        manifest = store.load_manifest(job.id)
        assert len(manifest["sections"]) == 2

    @patch("visulize.pipeline.runner.download_video")
    def test_pipeline_error_sets_error_status(self, mock_download, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="https://bad-url.example")
        store.save_job(job)
        mock_download.side_effect = RuntimeError("Download failed")

        run_pipeline(job.id, store)

        loaded = store.load_job(job.id)
        assert loaded.status == JobStatus.ERROR
        assert "Download failed" in loaded.error
