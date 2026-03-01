"""Tests for pipeline/materialize.py — sub-section materialization."""

import os
from pathlib import Path
from unittest.mock import patch, MagicMock

import pytest

from visulize.pipeline.materialize import (
    materialize_subsection,
    _link_or_copy,
    _extract_gap_frames,
)


def _make_frame(directory: Path, name: str = "frame.png", size: int = 100) -> Path:
    """Create a small dummy PNG file for testing."""
    import struct
    import zlib

    path = directory / name
    # Minimal valid PNG: 1x1 white pixel
    def _png_chunk(chunk_type, data):
        c = chunk_type + data
        crc = struct.pack(">I", zlib.crc32(c) & 0xFFFFFFFF)
        return struct.pack(">I", len(data)) + c + crc

    sig = b"\x89PNG\r\n\x1a\n"
    ihdr = _png_chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
    raw = b"\x00\xff\xff\xff"
    idat = _png_chunk(b"IDAT", zlib.compress(raw))
    iend = _png_chunk(b"IEND", b"")
    path.write_bytes(sig + ihdr + idat + iend)
    return path


class TestLinkOrCopy:
    def test_hardlinks_when_possible(self, tmp_path):
        src = _make_frame(tmp_path, "src.png")
        dst = tmp_path / "dst.png"
        _link_or_copy(src, dst)
        assert dst.exists()
        # Same inode on same filesystem
        assert os.stat(src).st_ino == os.stat(dst).st_ino

    def test_skips_existing_destination(self, tmp_path):
        src = _make_frame(tmp_path, "src.png")
        dst = _make_frame(tmp_path, "dst.png")
        original_size = dst.stat().st_size
        _link_or_copy(src, dst)
        # Should not overwrite
        assert dst.stat().st_size == original_size


class TestMaterializeSubsection:
    def test_creates_subsection_directory(self, tmp_path):
        job_dir = tmp_path / "job"
        job_dir.mkdir()
        result = materialize_subsection(
            job_dir, chunk_index=0, sub_index=0,
            parent_frames=[], timestamp_range=[0, 10],
        )
        sub_dir = job_dir / "sections" / "000_00" / "keyframes"
        assert sub_dir.is_dir()
        assert result["dir"] == str(sub_dir)

    def test_copies_parent_frames(self, tmp_path):
        job_dir = tmp_path / "job"
        job_dir.mkdir()
        src_dir = tmp_path / "source_frames"
        src_dir.mkdir()
        f1 = _make_frame(src_dir, "a.png")
        f2 = _make_frame(src_dir, "b.png")

        result = materialize_subsection(
            job_dir, chunk_index=1, sub_index=3,
            parent_frames=[str(f1), str(f2)],
            timestamp_range=[0, 10],
        )

        assert len(result["frame_paths"]) == 2
        for fp in result["frame_paths"]:
            assert Path(fp).exists()
        # Check naming convention
        assert "frame_000.png" in result["frame_paths"][0]
        assert "frame_001.png" in result["frame_paths"][1]

    def test_hardlinks_when_possible(self, tmp_path):
        job_dir = tmp_path / "job"
        job_dir.mkdir()
        src_dir = tmp_path / "source_frames"
        src_dir.mkdir()
        f1 = _make_frame(src_dir, "orig.png")

        result = materialize_subsection(
            job_dir, chunk_index=0, sub_index=0,
            parent_frames=[str(f1)],
            timestamp_range=[0, 10],
        )
        # Same filesystem → hard link → same inode
        assert os.stat(f1).st_ino == os.stat(result["frame_paths"][0]).st_ino

    def test_skips_missing_parent_frames(self, tmp_path):
        job_dir = tmp_path / "job"
        job_dir.mkdir()
        result = materialize_subsection(
            job_dir, chunk_index=0, sub_index=0,
            parent_frames=["/nonexistent/frame.png"],
            timestamp_range=[0, 10],
        )
        assert result["frame_paths"] == []

    def test_directory_naming_pattern(self, tmp_path):
        job_dir = tmp_path / "job"
        job_dir.mkdir()
        result = materialize_subsection(
            job_dir, chunk_index=2, sub_index=5,
            parent_frames=[], timestamp_range=[0, 10],
        )
        assert "002_05" in result["dir"]

    def test_graceful_fallback_no_video(self, tmp_path):
        """When video_path is None, extraction is skipped and parent frames are returned."""
        job_dir = tmp_path / "job"
        job_dir.mkdir()
        src_dir = tmp_path / "source_frames"
        src_dir.mkdir()
        f1 = _make_frame(src_dir, "a.png")

        result = materialize_subsection(
            job_dir, chunk_index=0, sub_index=0,
            parent_frames=[str(f1)],
            timestamp_range=[0, 60],
            video_path=None,
        )
        # Should have the copied frame, no extracted frames
        assert len(result["frame_paths"]) == 1

    @patch("visulize.pipeline.materialize.tracked_subprocess")
    def test_extracts_gap_frames_when_no_parents(self, mock_subproc, tmp_path):
        """FFmpeg is called when sub-section has 0 parent frames."""
        job_dir = tmp_path / "job"
        job_dir.mkdir()
        video = tmp_path / "video.mp4"
        video.write_bytes(b"fake video")

        def _fake_ffmpeg(cmd, **kwargs):
            # Simulate FFmpeg writing the output file
            out_path = cmd[-1]
            _make_frame(Path(out_path).parent, Path(out_path).name)
            return MagicMock(returncode=0)

        mock_subproc.side_effect = _fake_ffmpeg

        result = materialize_subsection(
            job_dir, chunk_index=0, sub_index=0,
            parent_frames=[],
            timestamp_range=[10.0, 40.0],
            video_path=video,
        )

        assert mock_subproc.called
        assert len(result["frame_paths"]) > 0

    @patch("visulize.pipeline.materialize.tracked_subprocess")
    def test_skips_extraction_for_short_sections_with_frames(self, mock_subproc, tmp_path):
        """No FFmpeg for sub-sections < 30s that already have frames."""
        job_dir = tmp_path / "job"
        job_dir.mkdir()
        src_dir = tmp_path / "source_frames"
        src_dir.mkdir()
        f1 = _make_frame(src_dir, "a.png")
        video = tmp_path / "video.mp4"
        video.write_bytes(b"fake video")

        materialize_subsection(
            job_dir, chunk_index=0, sub_index=0,
            parent_frames=[str(f1)],
            timestamp_range=[0, 20],  # < 30 seconds
            video_path=video,
        )
        mock_subproc.assert_not_called()

    @patch("visulize.pipeline.density.should_presplit", return_value=True)
    @patch("visulize.pipeline.frame_ops.grid_split")
    def test_presplits_dense_frames(self, mock_split, mock_dense, tmp_path):
        job_dir = tmp_path / "job"
        job_dir.mkdir()
        src_dir = tmp_path / "source_frames"
        src_dir.mkdir()
        f1 = _make_frame(src_dir, "dense.png")

        mock_split.return_value = [
            {"path": "/tile_0_0.png", "row": 0, "col": 0},
            {"path": "/tile_0_1.png", "row": 0, "col": 1},
            {"path": "/tile_1_0.png", "row": 1, "col": 0},
            {"path": "/tile_1_1.png", "row": 1, "col": 1},
        ]

        result = materialize_subsection(
            job_dir, chunk_index=0, sub_index=0,
            parent_frames=[str(f1)],
            timestamp_range=[0, 10],
        )

        assert mock_split.called
        frame_key = result["frame_paths"][0]
        assert frame_key in result["tiles"]
        assert len(result["tiles"][frame_key]) == 4


class TestExtractGapFrames:
    @patch("visulize.pipeline.materialize.tracked_subprocess")
    def test_spaces_frames_evenly(self, mock_subproc, tmp_path):
        video = tmp_path / "video.mp4"
        video.write_bytes(b"fake")

        def _fake_ffmpeg(cmd, **kwargs):
            out_path = cmd[-1]
            _make_frame(Path(out_path).parent, Path(out_path).name)
            return MagicMock(returncode=0)

        mock_subproc.side_effect = _fake_ffmpeg

        result = _extract_gap_frames(
            video, [0.0, 45.0], tmp_path, offset=0, max_frames=3,
        )
        # 45 seconds / 15 = 3 frames
        assert len(result) == 3
        assert mock_subproc.call_count == 3

    @patch("visulize.pipeline.materialize.tracked_subprocess")
    def test_respects_max_frames(self, mock_subproc, tmp_path):
        video = tmp_path / "video.mp4"
        video.write_bytes(b"fake")

        def _fake_ffmpeg(cmd, **kwargs):
            out_path = cmd[-1]
            _make_frame(Path(out_path).parent, Path(out_path).name)
            return MagicMock(returncode=0)

        mock_subproc.side_effect = _fake_ffmpeg

        result = _extract_gap_frames(
            video, [0.0, 300.0], tmp_path, offset=0, max_frames=3,
        )
        assert len(result) <= 3

    def test_empty_timestamp_range(self, tmp_path):
        video = tmp_path / "video.mp4"
        video.write_bytes(b"fake")
        result = _extract_gap_frames(video, [], tmp_path)
        assert result == []

    @patch("visulize.pipeline.materialize.tracked_subprocess")
    def test_handles_ffmpeg_failure(self, mock_subproc, tmp_path):
        video = tmp_path / "video.mp4"
        video.write_bytes(b"fake")
        mock_subproc.side_effect = RuntimeError("ffmpeg not found")

        result = _extract_gap_frames(
            video, [0.0, 45.0], tmp_path, offset=0,
        )
        # Should return empty list, not raise
        assert result == []
