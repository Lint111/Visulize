"""Tests for scene segmentation and transcript alignment."""

from unittest.mock import patch, MagicMock
from pathlib import Path
from visulize.pipeline.segment import detect_scenes, build_sections


class TestBuildSections:
    def test_builds_sections_from_scenes_and_transcript(self):
        scenes = [(0.0, 15.0), (15.0, 30.0), (30.0, 45.0)]
        transcript = {"segments": [
            {"start": 0.0, "end": 10.0, "text": "First part"},
            {"start": 16.0, "end": 25.0, "text": "Second part"},
            {"start": 31.0, "end": 40.0, "text": "Third part"},
        ]}
        sections = build_sections(scenes, transcript)
        assert len(sections) == 3
        assert sections[0]["transcript"] == "First part"
        assert "Second part" in sections[1]["transcript"]

    def test_merges_tiny_scenes_by_accumulated_duration(self):
        # 6 scenes: 5s, 3s, 4s, 6s, 3s, 10s = 31s total
        # With min=10s: [5+3+4=12s], [6+3+10=19s] → 2 sections
        scenes = [(0.0, 5.0), (5.0, 8.0), (8.0, 12.0), (12.0, 18.0), (18.0, 21.0), (21.0, 31.0)]
        transcript = {"segments": [
            {"start": 0.0, "end": 12.0, "text": "A"},
            {"start": 12.0, "end": 31.0, "text": "B"},
        ]}
        sections = build_sections(scenes, transcript, min_section_sec=10.0)
        assert len(sections) == 2
        assert sections[0]["duration"] == 12.0  # accumulated 5+3+4
        assert sections[1]["start"] == 12.0

    def test_empty_scenes_falls_back_to_transcript_chunking(self):
        transcript = {"segments": [{"start": 0.0, "end": 60.0, "text": "All content"}]}
        sections = build_sections([], transcript)
        assert len(sections) >= 1
        assert sections[0]["transcript"] == "All content"

    def test_empty_scenes_and_empty_transcript_returns_empty(self):
        sections = build_sections([], {"segments": []})
        assert len(sections) == 0


class TestDetectScenes:
    @patch("visulize.pipeline.segment.tracked_subprocess")
    def test_detect_scenes_returns_tuples(self, mock_sub, tmp_path):
        # Simulate scenedetect CLI writing a CSV
        csv_content = (
            "Scene Number,Start Timecode,Start Frame,"
            "Start Time (seconds),End Timecode,End Frame,"
            "End Time (seconds),Length (seconds)\n"
            "1,00:00:00.000,0,0.0,00:00:15.000,450,15.0,15.0\n"
        )
        def _fake_run(cmd, **kwargs):
            # Find the output dir from the command args
            out_idx = cmd.index("-o") + 1
            out_dir = Path(cmd[out_idx])
            prefix_idx = cmd.index("-f") + 1
            prefix = cmd[prefix_idx]
            csv_path = out_dir / f"{prefix}-Scenes.csv"
            csv_path.write_text(csv_content)
            return MagicMock(returncode=0)

        mock_sub.side_effect = _fake_run
        scenes = detect_scenes(Path("fake.mp4"))
        assert scenes == [(0.0, 15.0)]

    @patch("visulize.pipeline.segment.tracked_subprocess")
    def test_detect_scenes_no_csv_returns_empty(self, mock_sub):
        mock_sub.return_value = MagicMock(returncode=0)
        scenes = detect_scenes(Path("fake.mp4"))
        assert scenes == []
