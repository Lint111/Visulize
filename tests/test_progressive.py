"""Tests for progressive two-phase pipeline."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from visulize.work.models import JobStatus, Job


class TestProgressiveJobStatus:
    def test_partial_ready_status_exists(self):
        assert JobStatus.PARTIAL_READY == "partial_ready"

    def test_downloading_chunks_status_exists(self):
        assert JobStatus.DOWNLOADING_CHUNKS == "downloading_chunks"

    def test_job_highres_chunks_field_default_none(self):
        job = Job.create(source="https://youtube.com/watch?v=test")
        assert job.highres_chunks is None

    def test_job_highres_chunks_set_and_read(self):
        job = Job.create(source="https://youtube.com/watch?v=test")
        job.highres_chunks = {"ready": [0, 1], "total": 9, "method": "download_sections"}
        assert job.highres_chunks["ready"] == [0, 1]
        assert job.highres_chunks["total"] == 9

    def test_job_to_dict_includes_highres_chunks(self):
        job = Job.create(source="https://youtube.com/watch?v=test")
        job.highres_chunks = {"ready": [0, 1], "total": 9, "method": "download_sections"}
        d = job.to_dict()
        assert d["highres_chunks"]["ready"] == [0, 1]

    def test_job_to_dict_highres_chunks_none_when_unset(self):
        job = Job.create(source="test.mp4")
        d = job.to_dict()
        assert d["highres_chunks"] is None

    def test_job_round_trip_with_chunks(self):
        job = Job.create(source="test.mp4")
        job.highres_chunks = {"ready": [0], "total": 5, "method": "ffmpeg_range"}
        d = job.to_dict()
        job2 = Job.from_dict(d)
        assert job2.highres_chunks == {"ready": [0], "total": 5, "method": "ffmpeg_range"}

    def test_job_round_trip_without_chunks(self):
        job = Job.create(source="test.mp4")
        d = job.to_dict()
        job2 = Job.from_dict(d)
        assert job2.highres_chunks is None


class TestDownloadChunk:
    def test_download_chunk_yt_dlp_sections(self, tmp_path, monkeypatch):
        """download_chunk should try yt-dlp --download-sections first for URLs."""
        from visulize.pipeline.acquire import download_chunk

        calls = []

        def mock_subprocess(cmd, **kwargs):
            calls.append(cmd)
            # Create a fake chunk file so the function thinks it succeeded
            (tmp_path / "chunk_000.mp4").write_bytes(b"fake video")
            return subprocess.CompletedProcess(cmd, 0)

        monkeypatch.setattr("visulize.pipeline.acquire.tracked_subprocess", mock_subprocess)
        result = download_chunk(
            source="https://youtube.com/watch?v=test",
            chunk_index=0,
            start=0.0,
            end=240.0,
            output_dir=tmp_path,
        )
        assert result is not None
        assert result.exists()
        cmd_str = " ".join(str(c) for c in calls[0])
        assert "--download-sections" in cmd_str

    def test_download_chunk_ffmpeg_fallback(self, tmp_path, monkeypatch):
        """If yt-dlp --download-sections fails, fall back to FFmpeg range download."""
        from visulize.pipeline.acquire import download_chunk

        call_count = [0]

        def mock_subprocess(cmd, **kwargs):
            call_count[0] += 1
            if call_count[0] == 1:
                # yt-dlp --download-sections fails
                raise subprocess.CalledProcessError(1, cmd)
            elif call_count[0] == 2:
                # yt-dlp --get-url succeeds
                return subprocess.CompletedProcess(cmd, 0, stdout="https://stream.url/video\n")
            else:
                # ffmpeg succeeds
                (tmp_path / "chunk_000.mp4").write_bytes(b"fake video")
                return subprocess.CompletedProcess(cmd, 0)

        monkeypatch.setattr("visulize.pipeline.acquire.tracked_subprocess", mock_subprocess)
        result = download_chunk(
            source="https://youtube.com/watch?v=test",
            chunk_index=0,
            start=0.0,
            end=240.0,
            output_dir=tmp_path,
        )
        assert result is not None
        assert call_count[0] == 3  # yt-dlp sections, yt-dlp get-url, ffmpeg

    def test_download_chunk_local_file_uses_ffmpeg(self, tmp_path, monkeypatch):
        """Local files should use ffmpeg -ss/-to directly, no yt-dlp."""
        from visulize.pipeline.acquire import download_chunk

        calls = []
        video_path = tmp_path / "source.mp4"
        video_path.write_bytes(b"fake video source")
        out_dir = tmp_path / "chunks"
        out_dir.mkdir()

        def mock_subprocess(cmd, **kwargs):
            calls.append(cmd)
            (out_dir / "chunk_000.mp4").write_bytes(b"chunk")
            return subprocess.CompletedProcess(cmd, 0)

        monkeypatch.setattr("visulize.pipeline.acquire.tracked_subprocess", mock_subprocess)
        result = download_chunk(
            source=str(video_path),
            chunk_index=0,
            start=0.0,
            end=240.0,
            output_dir=out_dir,
        )
        assert result is not None
        assert "ffmpeg" in str(calls[0][0])
        assert "-ss" in calls[0]

    def test_download_chunk_returns_none_on_total_failure(self, tmp_path, monkeypatch):
        """Returns None when all download methods fail."""
        from visulize.pipeline.acquire import download_chunk

        def mock_subprocess(cmd, **kwargs):
            raise subprocess.CalledProcessError(1, cmd)

        monkeypatch.setattr("visulize.pipeline.acquire.tracked_subprocess", mock_subprocess)
        result = download_chunk(
            source="https://youtube.com/watch?v=test",
            chunk_index=0,
            start=0.0,
            end=240.0,
            output_dir=tmp_path,
        )
        assert result is None
