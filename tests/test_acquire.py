"""Tests for video acquisition pipeline."""

import json
from pathlib import Path
from unittest.mock import patch, MagicMock
from visulize.pipeline.acquire import download_video, transcribe_local, parse_vtt


class TestDownloadVideo:
    @patch("visulize.pipeline.acquire.subprocess.run")
    def test_download_creates_info_json(self, mock_run, tmp_path):
        info = {"id": "abc123", "title": "Test Video", "duration": 120}
        info_path = tmp_path / "abc123.info.json"
        info_path.write_text(json.dumps(info))
        (tmp_path / "abc123.mp4").write_text("fake video")
        result = download_video("https://youtube.com/watch?v=abc123", tmp_path)
        assert result["id"] == "abc123"
        assert result["title"] == "Test Video"
        mock_run.assert_called_once()

    @patch("visulize.pipeline.acquire.subprocess.run")
    def test_download_local_file_returns_minimal_info(self, mock_run, tmp_path):
        video = tmp_path / "local.mp4"
        video.write_text("fake")
        result = download_video(str(video), tmp_path)
        assert result["title"] == "local"
        mock_run.assert_not_called()


class TestParseVTT:
    def test_parse_simple_vtt(self, tmp_path):
        vtt_content = """WEBVTT

00:00:00.000 --> 00:00:05.000
Hello world

00:00:05.000 --> 00:00:10.000
This is a test
"""
        vtt_path = tmp_path / "subs.vtt"
        vtt_path.write_text(vtt_content)
        segments = parse_vtt(vtt_path)
        assert len(segments) == 2
        assert segments[0]["text"] == "Hello world"
        assert segments[0]["start"] == 0.0
        assert segments[1]["end"] == 10.0


class TestTranscribeLocal:
    @patch("faster_whisper.WhisperModel")
    def test_transcribe_returns_segments(self, MockWhisper, tmp_path):
        mock_model = MagicMock()
        MockWhisper.return_value = mock_model
        mock_seg = MagicMock()
        mock_seg.start = 0.0
        mock_seg.end = 5.0
        mock_seg.text = "Hello"
        mock_seg.words = []
        mock_info = MagicMock()
        mock_info.language = "en"
        mock_model.transcribe.return_value = ([mock_seg], mock_info)
        video = tmp_path / "test.mp4"
        video.write_text("fake")
        result = transcribe_local(video, model_size="base")
        assert result["language"] == "en"
        assert len(result["segments"]) == 1
        assert result["segments"][0]["text"] == "Hello"
