"""Tests for video acquisition pipeline."""

import json
from pathlib import Path
from unittest.mock import patch, MagicMock
from visulize.pipeline.acquire import download_video, download_lowres, transcribe_local, parse_vtt


class TestDownloadVideo:
    @patch("visulize.pipeline.acquire.tracked_subprocess")
    def test_download_creates_info_json(self, mock_run, tmp_path):
        info = {"id": "abc123", "title": "Test Video", "duration": 120}
        info_path = tmp_path / "abc123.info.json"
        info_path.write_text(json.dumps(info))
        (tmp_path / "abc123.mp4").write_text("fake video")
        result = download_video("https://youtube.com/watch?v=abc123", tmp_path)
        assert result["id"] == "abc123"
        assert result["title"] == "Test Video"
        mock_run.assert_called_once()

    @patch("visulize.pipeline.acquire.tracked_subprocess")
    def test_download_local_file_returns_minimal_info(self, mock_run, tmp_path):
        video = tmp_path / "local.mp4"
        video.write_text("fake")
        result = download_video(str(video), tmp_path)
        assert result["title"] == "local"
        mock_run.assert_not_called()


class TestDownloadLowres:
    def test_local_file_returns_immediately(self, tmp_path):
        result = download_lowres("/path/to/video.mp4", tmp_path / "out")
        assert result["id"] == "video"
        assert "local_path" in result

    @patch("visulize.pipeline.acquire.tracked_subprocess")
    def test_url_calls_ytdlp_with_worst_format(self, mock_run, tmp_path):
        out_dir = tmp_path / "out"

        def run(cmd, **kwargs):
            (out_dir / "test_lowres.mp4").write_bytes(b"x" * 1000)
            return MagicMock(returncode=0)

        mock_run.side_effect = run
        download_lowres("https://youtube.com/watch?v=test", out_dir)
        args = mock_run.call_args[0][0]
        assert "worst[ext=mp4]/worst" in args
        assert any("lowres" in str(a) for a in args)

    @patch("visulize.pipeline.acquire.tracked_subprocess")
    def test_failure_reports_ytdlp_error_line(self, mock_run, tmp_path):
        import subprocess
        import pytest

        mock_run.side_effect = subprocess.CalledProcessError(
            1, ["yt-dlp"], stderr="WARNING: noise\nERROR: unable to download video data: HTTP Error 403\n")
        with pytest.raises(RuntimeError, match="HTTP Error 403"):
            download_lowres("https://youtube.com/watch?v=test", tmp_path / "out")


class TestLowresTruncation:
    @staticmethod
    def _fake_download(sizes):
        """tracked_subprocess stand-in writing a video of the next size plus an info.json (tbr*duration = 10 MB)."""
        calls = iter(sizes)

        def run(cmd, **kwargs):
            out_dir = Path(cmd[cmd.index("-o") + 1]).parent
            (out_dir / "vid_lowres.mp4").write_bytes(b"x" * next(calls))
            (out_dir / "vid_lowres.info.json").write_text(json.dumps(
                {"id": "vid", "title": "T", "tbr": 80, "duration": 1000}))
            return MagicMock(returncode=0)

        return run

    def test_complete_download_passes(self, tmp_path):
        with patch("visulize.pipeline.acquire.tracked_subprocess", side_effect=self._fake_download([9_000_000])) as run:
            assert download_lowres("https://youtube.com/watch?v=vid", tmp_path)["title"] == "T"
        assert run.call_count == 1

    def test_truncated_download_is_retried(self, tmp_path):
        with patch("visulize.pipeline.acquire.tracked_subprocess",
                   side_effect=self._fake_download([840_000, 9_000_000])) as run:
            download_lowres("https://youtube.com/watch?v=vid", tmp_path)
        assert run.call_count == 2
        formats = [c.args[0][c.args[0].index("--format") + 1] for c in run.call_args_list]
        assert formats[0] != formats[1], "the retry must request a different stream"
        assert formats[1].startswith("bv["), "the retry must ask for video-only DASH; bv* admits format 18 again"

    def test_persistent_truncation_raises(self, tmp_path):
        import pytest
        with patch("visulize.pipeline.acquire.tracked_subprocess",
                   side_effect=self._fake_download([840_000, 840_000])):
            with pytest.raises(RuntimeError, match="truncated after 2 attempts"):
                download_lowres("https://youtube.com/watch?v=vid", tmp_path)


class TestYtdlpJsRuntime:
    def test_env_override_wins(self, monkeypatch):
        from visulize.pipeline import acquire
        monkeypatch.setenv("VISULIZE_YTDLP_JS_RUNTIMES", "deno,node")
        args = acquire._ytdlp_auth_args()
        assert args[args.index("--js-runtimes") + 1] == "deno,node"

    def test_first_installed_runtime_is_used(self, monkeypatch):
        from visulize.pipeline import acquire
        monkeypatch.delenv("VISULIZE_YTDLP_JS_RUNTIMES", raising=False)
        monkeypatch.setattr(acquire.shutil, "which", lambda name: "/usr/bin/node" if name == "node" else None)
        args = acquire._ytdlp_auth_args()
        assert args[args.index("--js-runtimes") + 1] == "node"

    def test_no_runtime_adds_no_flag(self, monkeypatch):
        from visulize.pipeline import acquire
        monkeypatch.delenv("VISULIZE_YTDLP_JS_RUNTIMES", raising=False)
        monkeypatch.setattr(acquire.shutil, "which", lambda name: None)
        assert "--js-runtimes" not in acquire._ytdlp_auth_args()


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
