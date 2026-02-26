"""Tests for keyframe extraction."""

from unittest.mock import patch
from pathlib import Path
from visulize.pipeline.extract import extract_keyframes


class TestExtractKeyframes:
    @patch("visulize.pipeline.extract.subprocess.run")
    def test_extracts_correct_number_of_frames(self, mock_run, tmp_path):
        section = {"start": 10.0, "end": 40.0}
        output_dir = tmp_path / "frames"
        output_dir.mkdir()
        for i in range(3):
            (output_dir / f"frame_{i:03d}.png").write_text("fake")
        frames = extract_keyframes(Path("video.mp4"), section, output_dir, max_frames=3)
        assert len(frames) == 3
        assert mock_run.call_count == 3

    @patch("visulize.pipeline.extract.subprocess.run")
    def test_frame_timestamps_are_evenly_spaced(self, mock_run, tmp_path):
        section = {"start": 0.0, "end": 40.0}
        output_dir = tmp_path / "frames"
        output_dir.mkdir()
        for i in range(2):
            (output_dir / f"frame_{i:03d}.png").write_text("fake")
        frames = extract_keyframes(Path("video.mp4"), section, output_dir, max_frames=2)
        assert abs(frames[0]["timestamp"] - 13.33) < 0.1
        assert abs(frames[1]["timestamp"] - 26.67) < 0.1
