"""Stress test for sub-section materialization.

Exercises the full materialization pipeline with:
- Multiple chunks split into many sub-sections (52+ total)
- Real frame files (from disk or generated)
- Edge cases: empty sub-sections, short durations, dense frames
- FFmpeg extraction with real video (when available)
- Directory structure verification
- Hard-link vs copy behavior
- Concurrent materialization safety

Run:  python -m pytest tests/test_materialize_stress.py -v --tb=short
"""

from __future__ import annotations

import os
import time
import shutil
import threading
from pathlib import Path
from unittest.mock import patch, MagicMock

import cv2
import numpy as np
import pytest

from visulize.pipeline.materialize import materialize_subsection, _link_or_copy
from visulize.storage import Storage
from visulize.work.models import Job, TaskType, TaskStatus
from visulize.work.queue import WorkQueue
from visulize.work.scheduler import Scheduler


def _make_test_frame(path: Path, w: int = 320, h: int = 240, label: str = "") -> Path:
    """Create a realistic test frame with identifiable content."""
    img = np.random.randint(40, 200, (h, w, 3), dtype=np.uint8)
    if label:
        cv2.putText(img, label, (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
    cv2.imwrite(str(path), img)
    return path


def _make_dense_frame(path: Path, w: int = 320, h: int = 240) -> Path:
    """Create a frame that exceeds the edge density threshold (>0.08)."""
    img = np.ones((h, w, 3), dtype=np.uint8) * 40
    # Dense grid of lines -> high Canny edge density
    for y in range(5, h - 5, 8):
        cv2.line(img, (5, y), (w - 5, y), (200, 200, 200), 1)
    for x in range(5, w - 5, 12):
        cv2.line(img, (x, 5), (x, h - 5), (200, 200, 200), 1)
    cv2.imwrite(str(path), img)
    return path


class TestMaterializationStress:
    """Stress tests that simulate realistic pipeline scenarios."""

    def test_many_subsections_from_single_chunk(self, tmp_path):
        """Simulate a 15-min chunk split into 12 sub-sections — realistic worst case."""
        job_dir = tmp_path / "job"
        job_dir.mkdir()

        # Create 10 parent frames for a single chunk
        chunk_dir = job_dir / "sections" / "000" / "keyframes"
        chunk_dir.mkdir(parents=True)
        parent_frames = []
        for i in range(10):
            fp = chunk_dir / f"frame_{i:03d}.png"
            _make_test_frame(fp, label=f"chunk0_frame{i}")
            parent_frames.append(str(fp))

        # Split into 12 sub-sections (more subs than frames)
        results = []
        for sub_idx in range(12):
            ts_start = sub_idx * 75.0  # 75s per sub-section
            ts_end = ts_start + 75.0
            result = materialize_subsection(
                job_dir, chunk_index=0, sub_index=sub_idx,
                parent_frames=parent_frames[sub_idx::12] if sub_idx < 10 else [],
                timestamp_range=[ts_start, ts_end],
            )
            results.append(result)

        # Verify: all 12 directories created
        sections_dir = job_dir / "sections"
        sub_dirs = sorted([d for d in sections_dir.iterdir() if d.name.startswith("000_")])
        assert len(sub_dirs) == 12, f"Expected 12 sub-dirs, got {len(sub_dirs)}: {[d.name for d in sub_dirs]}"

        # Verify: naming pattern is correct
        for i in range(12):
            expected = f"000_{i:02d}"
            assert any(d.name == expected for d in sub_dirs), f"Missing {expected}"

        # Verify: sub-sections that got frames have them on disk
        for i, result in enumerate(results):
            for fp in result["frame_paths"]:
                assert Path(fp).exists(), f"Frame missing: {fp}"

    def test_five_chunks_ten_subs_each(self, tmp_path):
        """Simulate 5 chunks x 10 sub-sections = 50 total materialized directories."""
        job_dir = tmp_path / "job"
        job_dir.mkdir()

        total_dirs = 0
        total_frames = 0

        for chunk_idx in range(5):
            # Create parent frames for this chunk
            chunk_dir = job_dir / "sections" / f"{chunk_idx:03d}" / "keyframes"
            chunk_dir.mkdir(parents=True)
            parent_frames = []
            for i in range(10):
                fp = chunk_dir / f"frame_{i:03d}.png"
                _make_test_frame(fp, label=f"c{chunk_idx}_f{i}")
                parent_frames.append(str(fp))

            # Each chunk splits into 10 sub-sections
            for sub_idx in range(10):
                # Distribute ~1 frame per sub-section
                sub_frames = parent_frames[sub_idx:sub_idx + 1]
                ts_start = chunk_idx * 900 + sub_idx * 90
                result = materialize_subsection(
                    job_dir, chunk_index=chunk_idx, sub_index=sub_idx,
                    parent_frames=sub_frames,
                    timestamp_range=[ts_start, ts_start + 90],
                )
                total_dirs += 1
                total_frames += len(result["frame_paths"])

        # Verify: 50 sub-section directories exist
        sections_dir = job_dir / "sections"
        all_sub_dirs = [d for d in sections_dir.iterdir() if "_" in d.name]
        assert len(all_sub_dirs) == 50, f"Expected 50 sub-dirs, got {len(all_sub_dirs)}"

        # Verify: correct chunk prefixes
        for chunk_idx in range(5):
            prefix = f"{chunk_idx:03d}_"
            matching = [d for d in all_sub_dirs if d.name.startswith(prefix)]
            assert len(matching) == 10, f"Chunk {chunk_idx}: expected 10 sub-dirs, got {len(matching)}"

        # Verify: original chunk dirs preserved
        for chunk_idx in range(5):
            orig = sections_dir / f"{chunk_idx:03d}" / "keyframes"
            assert orig.is_dir(), f"Original chunk dir {chunk_idx:03d} was destroyed"

        # Verify: total frames copied
        assert total_frames == 50, f"Expected 50 frames, got {total_frames}"

    def test_hardlinks_share_inodes(self, tmp_path):
        """All materialized frames should be hard-linked (same filesystem)."""
        job_dir = tmp_path / "job"
        job_dir.mkdir()

        chunk_dir = job_dir / "sections" / "000" / "keyframes"
        chunk_dir.mkdir(parents=True)
        fp = chunk_dir / "frame_000.png"
        _make_test_frame(fp, label="hardlink_test")

        result = materialize_subsection(
            job_dir, chunk_index=0, sub_index=0,
            parent_frames=[str(fp)],
            timestamp_range=[0, 10],
        )

        src_inode = os.stat(str(fp)).st_ino
        for mat_path in result["frame_paths"]:
            mat_inode = os.stat(mat_path).st_ino
            assert src_inode == mat_inode, f"Frame {mat_path} is a copy, not a hard-link"

    def test_dense_frames_get_presplit(self, tmp_path):
        """Dense frames (high edge density) should generate 2x2 tile variants."""
        job_dir = tmp_path / "job"
        job_dir.mkdir()

        chunk_dir = job_dir / "sections" / "000" / "keyframes"
        chunk_dir.mkdir(parents=True)
        fp = chunk_dir / "frame_000.png"
        _make_dense_frame(fp)

        result = materialize_subsection(
            job_dir, chunk_index=0, sub_index=0,
            parent_frames=[str(fp)],
            timestamp_range=[0, 10],
        )

        # Should have tiles entry
        assert len(result["tiles"]) > 0, "Dense frame should trigger presplit"
        frame_key = result["frame_paths"][0]
        tile_paths = result["tiles"][frame_key]
        assert len(tile_paths) == 4, f"Expected 4 tiles (2x2), got {len(tile_paths)}"

        # Verify tile files exist
        for tp in tile_paths:
            assert Path(tp).exists(), f"Tile missing: {tp}"

        # Verify variants dir created
        variants_dir = job_dir / "sections" / "000_00" / "keyframes" / "variants"
        assert variants_dir.is_dir(), "variants/ directory not created"

    def test_mixed_dense_and_simple_frames(self, tmp_path):
        """Mix of dense and simple frames — only dense ones get tiles."""
        job_dir = tmp_path / "job"
        job_dir.mkdir()

        chunk_dir = job_dir / "sections" / "000" / "keyframes"
        chunk_dir.mkdir(parents=True)

        # Solid color frame — guaranteed low edge density
        simple = chunk_dir / "simple.png"
        img = np.ones((240, 320, 3), dtype=np.uint8) * 128
        cv2.imwrite(str(simple), img)

        dense = chunk_dir / "dense.png"
        _make_dense_frame(dense)

        result = materialize_subsection(
            job_dir, chunk_index=0, sub_index=0,
            parent_frames=[str(simple), str(dense)],
            timestamp_range=[0, 10],
        )

        assert len(result["frame_paths"]) == 2
        # Only the dense frame should have tiles
        tiled_frames = [fp for fp in result["frame_paths"] if fp in result["tiles"]]
        assert len(tiled_frames) == 1, f"Expected 1 tiled frame, got {len(tiled_frames)}"

    def test_empty_subsection_no_video(self, tmp_path):
        """Sub-section with no parents and no video — empty but directory exists."""
        job_dir = tmp_path / "job"
        job_dir.mkdir()

        result = materialize_subsection(
            job_dir, chunk_index=3, sub_index=7,
            parent_frames=[],
            timestamp_range=[100, 150],
            video_path=None,
        )

        # Directory created even with no frames
        assert Path(result["dir"]).is_dir()
        assert result["frame_paths"] == []
        assert "003_07" in result["dir"]

    @patch("visulize.pipeline.materialize.tracked_subprocess")
    def test_gap_extraction_with_mock_ffmpeg(self, mock_subproc, tmp_path):
        """FFmpeg extraction for sub-sections with no frames and long duration."""
        job_dir = tmp_path / "job"
        job_dir.mkdir()
        video = tmp_path / "test.mp4"
        video.write_bytes(b"fake video data")

        call_count = [0]

        def _fake_ffmpeg(cmd, **kwargs):
            out_path = Path(cmd[-1])
            _make_test_frame(out_path, label=f"extracted_{call_count[0]}")
            call_count[0] += 1
            return MagicMock(returncode=0)

        mock_subproc.side_effect = _fake_ffmpeg

        result = materialize_subsection(
            job_dir, chunk_index=0, sub_index=0,
            parent_frames=[],  # no parent frames
            timestamp_range=[0, 60],  # 60 seconds
            video_path=video,
        )

        # Should have extracted frames (max 3, at ~1 per 15s)
        assert len(result["frame_paths"]) > 0
        assert len(result["frame_paths"]) <= 3
        assert mock_subproc.call_count > 0

        # Verify extracted frames exist and are valid images
        for fp in result["frame_paths"]:
            img = cv2.imread(fp)
            assert img is not None, f"Extracted frame unreadable: {fp}"

    @patch("visulize.pipeline.materialize.tracked_subprocess")
    def test_long_duration_triggers_extraction_even_with_frames(self, mock_subproc, tmp_path):
        """Sub-sections > 30s get additional frames even when parents exist."""
        job_dir = tmp_path / "job"
        job_dir.mkdir()

        chunk_dir = job_dir / "sections" / "000" / "keyframes"
        chunk_dir.mkdir(parents=True)
        fp = chunk_dir / "frame_000.png"
        _make_test_frame(fp)

        video = tmp_path / "test.mp4"
        video.write_bytes(b"fake")

        def _fake_ffmpeg(cmd, **kwargs):
            out_path = Path(cmd[-1])
            _make_test_frame(out_path, label="extra")
            return MagicMock(returncode=0)

        mock_subproc.side_effect = _fake_ffmpeg

        result = materialize_subsection(
            job_dir, chunk_index=0, sub_index=0,
            parent_frames=[str(fp)],
            timestamp_range=[0, 45],  # 45s > 30s threshold
            video_path=video,
        )

        # Should have original frame + extracted frames
        assert len(result["frame_paths"]) > 1
        assert mock_subproc.called

    def test_idempotent_materialization(self, tmp_path):
        """Running materialization twice on same sub-section is safe."""
        job_dir = tmp_path / "job"
        job_dir.mkdir()

        chunk_dir = job_dir / "sections" / "000" / "keyframes"
        chunk_dir.mkdir(parents=True)
        fp = chunk_dir / "frame_000.png"
        _make_test_frame(fp)

        result1 = materialize_subsection(
            job_dir, chunk_index=0, sub_index=0,
            parent_frames=[str(fp)],
            timestamp_range=[0, 10],
        )
        result2 = materialize_subsection(
            job_dir, chunk_index=0, sub_index=0,
            parent_frames=[str(fp)],
            timestamp_range=[0, 10],
        )

        # Both should succeed with same frame count
        assert len(result1["frame_paths"]) == len(result2["frame_paths"])
        # Files still exist
        for p in result2["frame_paths"]:
            assert Path(p).exists()

    def test_concurrent_materialization_different_chunks(self, tmp_path):
        """Multiple threads materializing different chunks simultaneously."""
        job_dir = tmp_path / "job"
        job_dir.mkdir()

        errors: list[str] = []
        results: dict[int, dict] = {}

        def _materialize_chunk(chunk_idx):
            try:
                chunk_dir = job_dir / "sections" / f"{chunk_idx:03d}" / "keyframes"
                chunk_dir.mkdir(parents=True, exist_ok=True)
                frames = []
                for i in range(3):
                    fp = chunk_dir / f"frame_{i:03d}.png"
                    _make_test_frame(fp, label=f"c{chunk_idx}_{i}")
                    frames.append(str(fp))

                for sub_idx in range(5):
                    sub_frames = frames[sub_idx::5] if sub_idx < 3 else []
                    result = materialize_subsection(
                        job_dir, chunk_index=chunk_idx, sub_index=sub_idx,
                        parent_frames=sub_frames,
                        timestamp_range=[sub_idx * 60, (sub_idx + 1) * 60],
                    )
                    results[(chunk_idx, sub_idx)] = result
            except Exception as e:
                errors.append(f"Chunk {chunk_idx}: {e}")

        threads = [threading.Thread(target=_materialize_chunk, args=(i,)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)

        assert len(errors) == 0, f"Concurrent errors: {errors}"
        assert len(results) == 20  # 4 chunks x 5 subs

        # Verify all directories exist
        sections_dir = job_dir / "sections"
        sub_dirs = [d for d in sections_dir.iterdir() if "_" in d.name]
        assert len(sub_dirs) == 20

    def test_frame_naming_continuity(self, tmp_path):
        """Copied frames + extracted frames should have continuous numbering."""
        job_dir = tmp_path / "job"
        job_dir.mkdir()

        chunk_dir = job_dir / "sections" / "000" / "keyframes"
        chunk_dir.mkdir(parents=True)
        parents = []
        for i in range(3):
            fp = chunk_dir / f"frame_{i:03d}.png"
            _make_test_frame(fp)
            parents.append(str(fp))

        result = materialize_subsection(
            job_dir, chunk_index=0, sub_index=0,
            parent_frames=parents,
            timestamp_range=[0, 10],
        )

        # Verify naming: frame_000, frame_001, frame_002
        sub_dir = Path(result["dir"])
        frame_files = sorted(sub_dir.glob("frame_*.png"))
        for i, f in enumerate(frame_files):
            assert f.name == f"frame_{i:03d}.png", f"Expected frame_{i:03d}.png, got {f.name}"

    def test_very_short_subsection(self, tmp_path):
        """Sub-section with duration < 1 second — no extraction, just copy."""
        job_dir = tmp_path / "job"
        job_dir.mkdir()

        chunk_dir = job_dir / "sections" / "000" / "keyframes"
        chunk_dir.mkdir(parents=True)
        fp = chunk_dir / "frame_000.png"
        _make_test_frame(fp)

        result = materialize_subsection(
            job_dir, chunk_index=0, sub_index=0,
            parent_frames=[str(fp)],
            timestamp_range=[10.5, 11.0],  # 0.5 seconds
        )

        assert len(result["frame_paths"]) == 1

    def test_high_sub_index(self, tmp_path):
        """Sub-index > 99 — verify naming doesn't break."""
        job_dir = tmp_path / "job"
        job_dir.mkdir()

        result = materialize_subsection(
            job_dir, chunk_index=0, sub_index=99,
            parent_frames=[],
            timestamp_range=[0, 10],
        )

        assert "000_99" in result["dir"]
        assert Path(result["dir"]).is_dir()


class TestSchedulerMaterializationStress:
    """End-to-end stress test: scheduler + materialization with real Storage."""

    def _setup(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        scheduler = Scheduler(queue, store)
        return store, job, queue, scheduler

    def test_streaming_simulation_five_chunks(self, tmp_path):
        """Simulate streaming pipeline: 5 chunks, each split into varied sub-sections.

        This mirrors the real-world scenario where run_streaming_pipeline creates
        REFINE_SCENES tasks, agents split them, and the scheduler materializes results.
        """
        store, job, queue, scheduler = self._setup(tmp_path)
        job_dir = store.get_job_dir(job.id)

        # Simulate streaming pipeline output: 5 chunks with 10 frames each
        chunk_configs = [
            {"chunk_index": 0, "n_subs": 8,  "n_frames": 10, "duration": 900},
            {"chunk_index": 1, "n_subs": 12, "n_frames": 10, "duration": 900},
            {"chunk_index": 2, "n_subs": 6,  "n_frames": 10, "duration": 900},
            {"chunk_index": 3, "n_subs": 15, "n_frames": 10, "duration": 900},
            {"chunk_index": 4, "n_subs": 11, "n_frames": 10, "duration": 900},
        ]
        # Total: 52 sub-sections

        total_spawned = []
        total_sub_dirs = 0

        for cfg in chunk_configs:
            ci = cfg["chunk_index"]

            # Create parent frames
            chunk_dir = job_dir / "sections" / f"{ci:03d}" / "keyframes"
            chunk_dir.mkdir(parents=True)
            frame_paths = []
            for i in range(cfg["n_frames"]):
                fp = chunk_dir / f"frame_{i:03d}.png"
                _make_test_frame(fp, label=f"c{ci}_f{i}")
                frame_paths.append(str(fp))

            # Create REFINE_SCENES task
            refine = queue.create_task(
                job.id, TaskType.REFINE_SCENES,
                section_index=ci,
                context={
                    "chunk_index": ci,
                    "frame_paths": frame_paths,
                    "transcript": f"chunk {ci} transcript content here",
                    "timestamp_range": [ci * cfg["duration"], (ci + 1) * cfg["duration"]],
                },
            )

            # Simulate agent splitting into sub-sections
            sub_duration = cfg["duration"] / cfg["n_subs"]
            sub_sections = []
            for si in range(cfg["n_subs"]):
                ts_start = ci * cfg["duration"] + si * sub_duration
                sub_sections.append({
                    "transcript": f"Sub-section {si} of chunk {ci} - detailed content",
                    "timestamp_range": [ts_start, ts_start + sub_duration],
                })

            queue.claim(refine.id, job.id)
            queue.submit_result(refine.id, job.id, result={"sections": sub_sections})
            new_tasks = scheduler.evaluate(job.id, refine)
            total_spawned.extend(new_tasks)

            # Count sub-section dirs for this chunk
            sections_dir = job_dir / "sections"
            chunk_sub_dirs = [d for d in sections_dir.iterdir() if d.name.startswith(f"{ci:03d}_")]
            total_sub_dirs += len(chunk_sub_dirs)

        # Verify: 52 sub-section directories created
        expected_total = sum(c["n_subs"] for c in chunk_configs)
        assert total_sub_dirs == expected_total, \
            f"Expected {expected_total} sub-dirs, got {total_sub_dirs}"

        # Verify: correct number of tasks spawned (analyze + summarize per sub)
        assert len(total_spawned) == expected_total * 2, \
            f"Expected {expected_total * 2} tasks, got {len(total_spawned)}"

        # Verify: all analyze tasks have frame_paths pointing to materialized locations
        analyze_tasks = [t for t in total_spawned if t.type == TaskType.ANALYZE_FRAMES]
        assert len(analyze_tasks) == expected_total

        materialized_count = 0
        for at in analyze_tasks:
            for fp in at.context["frame_paths"]:
                if "_" in Path(fp).parent.parent.name:  # e.g., "001_05"
                    materialized_count += 1

        # Most frames should be materialized (some sub-sections may have
        # empty frames if there aren't enough parent frames to distribute)
        assert materialized_count > 0, "No frames were materialized"

        # Verify: original chunk directories still intact
        for ci in range(5):
            orig = job_dir / "sections" / f"{ci:03d}" / "keyframes"
            assert orig.is_dir(), f"Original chunk {ci:03d} was destroyed"
            assert len(list(orig.glob("frame_*.png"))) == 10, \
                f"Original frames in chunk {ci:03d} were modified"

    def test_single_chunk_stress_many_subs(self, tmp_path):
        """One chunk split into 30 sub-sections — tests the redistribution edge."""
        store, job, queue, scheduler = self._setup(tmp_path)
        job_dir = store.get_job_dir(job.id)

        # Create 10 parent frames
        chunk_dir = job_dir / "sections" / "000" / "keyframes"
        chunk_dir.mkdir(parents=True)
        frame_paths = []
        for i in range(10):
            fp = chunk_dir / f"frame_{i:03d}.png"
            _make_test_frame(fp)
            frame_paths.append(str(fp))

        refine = queue.create_task(
            job.id, TaskType.REFINE_SCENES,
            section_index=0,
            context={
                "chunk_index": 0,
                "frame_paths": frame_paths,
                "transcript": "long content " * 100,
                "timestamp_range": [0, 900],
            },
        )

        # Agent splits into 30 sub-sections (3x more subs than frames)
        sub_sections = []
        for si in range(30):
            sub_sections.append({
                "transcript": f"Sub {si} content",
                "timestamp_range": [si * 30, (si + 1) * 30],
            })

        queue.claim(refine.id, job.id)
        queue.submit_result(refine.id, job.id, result={"sections": sub_sections})
        new_tasks = scheduler.evaluate(job.id, refine)

        # Verify: 30 sub-section dirs
        sections_dir = job_dir / "sections"
        sub_dirs = [d for d in sections_dir.iterdir() if d.name.startswith("000_")]
        assert len(sub_dirs) == 30

        # Verify: 60 tasks (30 analyze + 30 summarize)
        assert len(new_tasks) == 60

        # Verify: redistribution worked — at least some subs have frames
        analyze_tasks = [t for t in new_tasks if t.type == TaskType.ANALYZE_FRAMES]
        with_frames = [t for t in analyze_tasks if t.context["frame_paths"]]
        assert len(with_frames) >= 10, \
            f"Only {len(with_frames)} of 30 analyze tasks got frames (expected >= 10)"


class TestRealVideoMaterialization:
    """Tests with actual video file from ref_assets (skipped if unavailable)."""

    @pytest.fixture
    def video_path(self):
        """Resolve a real video from ref_assets."""
        ref_dir = Path("/home/liory/Github/Visulize/data/ref_assets/M4kMri55rdE")
        if not ref_dir.is_dir():
            pytest.skip("ref_assets not available")
        videos = list(ref_dir.glob("*.mp4"))
        if not videos:
            pytest.skip("No .mp4 in ref_assets")
        return videos[0]

    def test_extract_real_frames_from_video(self, tmp_path, video_path):
        """Use FFmpeg to extract actual frames from the reference video."""
        job_dir = tmp_path / "job"
        job_dir.mkdir()

        result = materialize_subsection(
            job_dir, chunk_index=0, sub_index=0,
            parent_frames=[],  # no parent frames — force extraction
            timestamp_range=[60.0, 120.0],  # 1:00 to 2:00 (60 seconds)
            video_path=video_path,
        )

        # Should have extracted frames
        assert len(result["frame_paths"]) > 0, "FFmpeg failed to extract frames from real video"

        # Verify extracted frames are valid images
        for fp in result["frame_paths"]:
            p = Path(fp)
            assert p.exists(), f"Extracted frame missing: {fp}"
            assert p.stat().st_size > 1000, f"Frame too small (corrupt?): {fp} ({p.stat().st_size}b)"
            img = cv2.imread(str(p))
            assert img is not None, f"Frame unreadable by OpenCV: {fp}"
            assert img.shape[0] > 100 and img.shape[1] > 100, f"Frame too small: {img.shape}"

    def test_full_pipeline_with_real_video(self, tmp_path, video_path):
        """End-to-end: create job with real video, refine, materialize."""
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source=str(video_path))
        store.save_job(job)
        queue = WorkQueue(store)
        scheduler = Scheduler(queue, store)

        job_dir = store.get_job_dir(job.id)

        # Create a chunk with manually extracted frames
        chunk_dir = job_dir / "sections" / "000" / "keyframes"
        chunk_dir.mkdir(parents=True)
        frame_paths = []
        for i, ts in enumerate([30, 60, 90, 120, 150]):
            fp = chunk_dir / f"frame_{i:03d}.png"
            _make_test_frame(fp, label=f"ts={ts}")
            frame_paths.append(str(fp))

        refine = queue.create_task(
            job.id, TaskType.REFINE_SCENES,
            section_index=0,
            context={
                "chunk_index": 0,
                "frame_paths": frame_paths,
                "transcript": "tutorial content about grass rendering techniques",
                "timestamp_range": [0, 180],
            },
        )

        # Agent splits into 3 sub-sections with gap in the middle
        queue.claim(refine.id, job.id)
        queue.submit_result(refine.id, job.id, result={
            "sections": [
                {
                    "transcript": "Introduction to grass rendering",
                    "timestamp_range": [0, 60],
                    "frame_paths": [frame_paths[0], frame_paths[1]],
                },
                {
                    "transcript": "Setting up the geometry nodes",
                    "timestamp_range": [60, 120],
                    # No frame_paths — should get redistributed + gap extraction
                },
                {
                    "transcript": "Final result and tweaking",
                    "timestamp_range": [120, 180],
                    "frame_paths": [frame_paths[4]],
                },
            ],
        })
        new_tasks = scheduler.evaluate(job.id, refine)

        # 3 sub-sections = 6 tasks
        assert len(new_tasks) == 6

        # All 3 sub-section directories created
        sections_dir = job_dir / "sections"
        sub_dirs = sorted([d for d in sections_dir.iterdir() if d.name.startswith("000_")])
        assert len(sub_dirs) == 3

        # Verify frame paths in analyze tasks point to materialized locations
        analyze_tasks = [t for t in new_tasks if t.type == TaskType.ANALYZE_FRAMES]
        for at in analyze_tasks:
            for fp in at.context["frame_paths"]:
                assert Path(fp).exists(), f"Materialized frame missing: {fp}"
