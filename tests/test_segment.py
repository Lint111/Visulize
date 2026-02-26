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

    def test_merges_tiny_sections(self):
        scenes = [(0.0, 5.0), (5.0, 8.0), (8.0, 30.0)]
        transcript = {"segments": [
            {"start": 0.0, "end": 8.0, "text": "A"},
            {"start": 8.0, "end": 30.0, "text": "B"},
        ]}
        sections = build_sections(scenes, transcript, min_section_sec=10.0)
        assert len(sections) == 2

    def test_empty_scenes_falls_back_to_transcript_chunking(self):
        transcript = {"segments": [{"start": 0.0, "end": 60.0, "text": "All content"}]}
        sections = build_sections([], transcript)
        assert len(sections) >= 1
        assert sections[0]["transcript"] == "All content"

    def test_empty_scenes_and_empty_transcript_returns_empty(self):
        sections = build_sections([], {"segments": []})
        assert len(sections) == 0


class TestDetectScenes:
    @patch("scenedetect.SceneManager")
    @patch("scenedetect.open_video")
    def test_detect_scenes_returns_tuples(self, mock_open, MockSM):
        mock_sm = MagicMock()
        MockSM.return_value = mock_sm
        mock_start = MagicMock()
        mock_start.get_seconds.return_value = 0.0
        mock_end = MagicMock()
        mock_end.get_seconds.return_value = 15.0
        mock_sm.get_scene_list.return_value = [(mock_start, mock_end)]
        scenes = detect_scenes(Path("fake.mp4"))
        assert scenes == [(0.0, 15.0)]
