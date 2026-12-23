"""Tests for keyframe extraction and deduplication."""

from unittest.mock import patch
from pathlib import Path

from PIL import Image

from visulize.pipeline.extract import (
    extract_keyframes,
    _average_hash,
    _hamming_distance,
    deduplicate_frames,
)


def _fake_ffmpeg(video_seconds=None):
    """Stand-in for ffmpeg: writes the output file unless the seek is past the end.

    Real ffmpeg exits 0 without writing a file when ``-ss`` lands past the end
    of the input, which is the case this models.
    """
    seeks = []

    def run(cmd, **kwargs):
        seek = float(cmd[cmd.index("-ss") + 1])
        seeks.append(seek)
        if video_seconds is None or seek < video_seconds:
            Path(cmd[-1]).write_text("fake")

    return run, seeks


class TestExtractKeyframes:
    @patch("visulize.pipeline.extract.tracked_subprocess")
    def test_extracts_correct_number_of_frames(self, mock_run, tmp_path):
        mock_run.side_effect, _ = _fake_ffmpeg()
        section = {"start": 10.0, "end": 40.0}
        frames = extract_keyframes(Path("video.mp4"), section, tmp_path / "frames", max_frames=3)
        assert len(frames) == 3
        assert mock_run.call_count == 3

    @patch("visulize.pipeline.extract.tracked_subprocess")
    def test_frame_timestamps_are_evenly_spaced(self, mock_run, tmp_path):
        mock_run.side_effect, _ = _fake_ffmpeg()
        section = {"start": 0.0, "end": 40.0}
        frames = extract_keyframes(Path("video.mp4"), section, tmp_path / "frames", max_frames=2)
        assert abs(frames[0]["timestamp"] - 13.33) < 0.1
        assert abs(frames[1]["timestamp"] - 26.67) < 0.1

    @patch("visulize.pipeline.extract.tracked_subprocess")
    def test_chunk_seeks_relative_to_its_start(self, mock_run, tmp_path):
        """A chunk of 240-480s starts at its own zero: seek within it, report source times."""
        mock_run.side_effect, seeks = _fake_ffmpeg(video_seconds=240.0)
        section = {"start": 240.0, "end": 480.0}
        frames = extract_keyframes(
            Path("chunk_001.mp4"), section, tmp_path / "frames", max_frames=3,
            source_offset=240.0,
        )
        assert [round(s) for s in seeks] == [60, 120, 180]
        assert [f["timestamp"] for f in frames] == [300.0, 360.0, 420.0]
        assert all(Path(f["path"]).exists() for f in frames)

    @patch("visulize.pipeline.extract.tracked_subprocess")
    def test_frames_ffmpeg_did_not_write_are_left_out(self, mock_run, tmp_path):
        """Seeking past the end writes nothing: those frames must not be reported."""
        mock_run.side_effect, _ = _fake_ffmpeg(video_seconds=240.0)
        section = {"start": 240.0, "end": 480.0}  # source times, but no offset given
        frames = extract_keyframes(Path("chunk_001.mp4"), section, tmp_path / "frames", max_frames=3)
        assert frames == []

    @patch("visulize.pipeline.extract.tracked_subprocess")
    def test_stale_frame_from_an_earlier_run_is_not_reported(self, mock_run, tmp_path):
        mock_run.side_effect, _ = _fake_ffmpeg(video_seconds=0.0)  # writes nothing
        output_dir = tmp_path / "frames"
        output_dir.mkdir()
        (output_dir / "frame_000.png").write_text("old")
        frames = extract_keyframes(Path("video.mp4"), {"start": 0.0, "end": 10.0}, output_dir, max_frames=1)
        assert frames == []
        assert not (output_dir / "frame_000.png").exists()


class TestAverageHash:
    def test_identical_images_same_hash(self):
        img = Image.new("RGB", (64, 64), color=(128, 128, 128))
        h1 = _average_hash(img)
        h2 = _average_hash(img)
        assert h1 == h2

    def test_different_images_different_hash(self):
        # Use images with spatial variation (solid colors hash identically
        # because all pixels are either all-above or all-below the average).
        img1 = Image.new("L", (64, 64), color=0)
        # Left half white, right half black
        for y in range(64):
            for x in range(32):
                img1.putpixel((x, y), 255)
        img2 = Image.new("L", (64, 64), color=0)
        # Top half white, bottom half black
        for y in range(32):
            for x in range(64):
                img2.putpixel((x, y), 255)
        h1 = _average_hash(img1)
        h2 = _average_hash(img2)
        assert h1 != h2

    def test_hash_is_integer(self):
        img = Image.new("RGB", (32, 32), color=(100, 150, 200))
        h = _average_hash(img)
        assert isinstance(h, int)


class TestHammingDistance:
    def test_identical(self):
        assert _hamming_distance(0, 0) == 0
        assert _hamming_distance(0xFFFFFFFF, 0xFFFFFFFF) == 0

    def test_one_bit_different(self):
        assert _hamming_distance(0, 1) == 1

    def test_all_bits_different_64(self):
        assert _hamming_distance(0, (1 << 64) - 1) == 64


class TestDeduplicateFrames:
    def _make_frame(self, path, color):
        img = Image.new("RGB", (64, 64), color=color)
        img.save(path)
        return str(path)

    def _make_patterned_frame(self, path, pattern):
        """Create a frame with a spatial pattern that produces a distinct hash."""
        img = Image.new("L", (64, 64), color=0)
        if pattern == "left_half":
            for y in range(64):
                for x in range(32):
                    img.putpixel((x, y), 255)
        elif pattern == "top_half":
            for y in range(32):
                for x in range(64):
                    img.putpixel((x, y), 255)
        elif pattern == "checkerboard":
            for y in range(64):
                for x in range(64):
                    if (x // 8 + y // 8) % 2 == 0:
                        img.putpixel((x, y), 255)
        img.save(path)
        return str(path)

    def test_identical_frames_detected(self, tmp_path):
        frames = [
            {"path": self._make_frame(tmp_path / "f0.png", (100, 100, 100)), "timestamp": 1.0},
            {"path": self._make_frame(tmp_path / "f1.png", (100, 100, 100)), "timestamp": 2.0},
            {"path": self._make_frame(tmp_path / "f2.png", (200, 50, 50)), "timestamp": 3.0},
        ]
        dupes = deduplicate_frames(frames, threshold=5)
        assert len(dupes) >= 1
        assert dupes[0]["index"] == 1

    def test_different_frames_not_flagged(self, tmp_path):
        frames = [
            {"path": self._make_patterned_frame(tmp_path / "f0.png", "left_half"), "timestamp": 1.0},
            {"path": self._make_patterned_frame(tmp_path / "f1.png", "top_half"), "timestamp": 2.0},
            {"path": self._make_patterned_frame(tmp_path / "f2.png", "checkerboard"), "timestamp": 3.0},
        ]
        dupes = deduplicate_frames(frames, threshold=5)
        assert len(dupes) == 0

    def test_empty_frames(self):
        assert deduplicate_frames([], threshold=5) == []

    def test_single_frame(self, tmp_path):
        frames = [
            {"path": self._make_frame(tmp_path / "f0.png", (100, 100, 100)), "timestamp": 1.0},
        ]
        assert deduplicate_frames(frames, threshold=5) == []


def test_extract_keyframes_default_count_is_10():
    """Default max_frames should be 10 for over-sampling."""
    import inspect
    from visulize.pipeline.extract import extract_keyframes
    sig = inspect.signature(extract_keyframes)
    assert sig.parameters["max_frames"].default == 10
