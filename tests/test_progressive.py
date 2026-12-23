"""Tests for progressive two-phase pipeline."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from visulize.work.models import JobStatus, Job, TaskType, TaskStatus, Section
from visulize.work.queue import WorkQueue
from visulize.work.scheduler import Scheduler
from visulize.storage import Storage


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


class TestSchedulerProgressiveSpawning:
    def _setup(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        scheduler = Scheduler(queue, store)
        queue.set_scheduler(scheduler)
        return store, job, queue, scheduler

    def test_text_only_spawns_summarize_but_not_analyze(self, tmp_path):
        """text_only=True should spawn SUMMARIZE_TRANSCRIPT but not ANALYZE_FRAMES."""
        store, job, queue, scheduler = self._setup(tmp_path)
        sections = [
            {"index": 0, "frame_paths": ["/f0.png"], "transcript": "hello",
             "timestamp_range": [0, 10]},
            {"index": 1, "frame_paths": ["/f1.png"], "transcript": "world",
             "timestamp_range": [10, 20]},
        ]
        tasks = scheduler.spawn_initial_tasks(job.id, sections, text_only=True)
        types = [t.type for t in tasks]
        assert TaskType.SUMMARIZE_TRANSCRIPT in types
        assert TaskType.ANALYZE_FRAMES not in types
        # Should have one REFINE_SCENES + one SUMMARIZE per section
        assert len([t for t in tasks if t.type == TaskType.SUMMARIZE_TRANSCRIPT]) == 2

    def test_text_only_false_still_spawns_analyze(self, tmp_path):
        """text_only=False (default) should spawn both ANALYZE_FRAMES and SUMMARIZE."""
        store, job, queue, scheduler = self._setup(tmp_path)
        sections = [
            {"index": 0, "frame_paths": ["/f0.png"], "transcript": "hello",
             "timestamp_range": [0, 10]},
        ]
        tasks = scheduler.spawn_initial_tasks(job.id, sections, text_only=False)
        types = {t.type for t in tasks}
        assert TaskType.ANALYZE_FRAMES in types
        assert TaskType.SUMMARIZE_TRANSCRIPT in types

    def test_default_text_only_is_false(self, tmp_path):
        """Default behavior unchanged — analyze_frames still spawned."""
        store, job, queue, scheduler = self._setup(tmp_path)
        sections = [
            {"index": 0, "frame_paths": ["/f0.png"], "transcript": "hello",
             "timestamp_range": [0, 10]},
        ]
        tasks = scheduler.spawn_initial_tasks(job.id, sections)
        types = {t.type for t in tasks}
        assert TaskType.ANALYZE_FRAMES in types

    def test_spawn_visual_tasks_creates_analyze_frames(self, tmp_path):
        """spawn_visual_tasks should create ANALYZE_FRAMES for sections with keyframes."""
        store, job, queue, scheduler = self._setup(tmp_path)
        sections = [
            {"index": 0, "keyframe_paths": ["/f0.png", "/f1.png"],
             "transcript": "hello", "timestamp_range": [0, 10]},
            {"index": 1, "keyframe_paths": ["/f2.png"],
             "transcript": "world", "timestamp_range": [10, 20]},
        ]
        tasks = scheduler.spawn_visual_tasks(job.id, sections)
        assert len(tasks) == 2
        assert all(t.type == TaskType.ANALYZE_FRAMES for t in tasks)
        assert tasks[0].context["frame_paths"] == ["/f0.png", "/f1.png"]

    def test_spawn_visual_tasks_skips_empty_keyframes(self, tmp_path):
        """Sections without keyframe_paths should be skipped."""
        store, job, queue, scheduler = self._setup(tmp_path)
        sections = [
            {"index": 0, "keyframe_paths": [], "transcript": "hello",
             "timestamp_range": [0, 10]},
            {"index": 1, "keyframe_paths": ["/f.png"], "transcript": "world",
             "timestamp_range": [10, 20]},
        ]
        tasks = scheduler.spawn_visual_tasks(job.id, sections)
        assert len(tasks) == 1
        assert tasks[0].section_index == 1


class TestProgressivePipeline:
    def test_phase1_reaches_partial_ready(self, tmp_path, monkeypatch):
        """Phase 1 should download low-res, transcribe, segment, and reach PARTIAL_READY."""
        store = Storage(data_dir=str(tmp_path / "data"))
        job = Job.create(source="https://youtube.com/watch?v=test")
        store.save_job(job)

        # Mock download_lowres
        lowres_dir = store.get_job_dir(job.id) / "lowres"
        lowres_dir.mkdir(parents=True)
        fake_video = lowres_dir / "test_lowres.mp4"
        fake_video.write_bytes(b"fake video")

        monkeypatch.setattr(
            "visulize.pipeline.runner.download_lowres",
            lambda *a, **kw: {"id": "test", "title": "Test Video"},
        )
        monkeypatch.setattr(
            "visulize.pipeline.runner.get_transcript",
            lambda *a, **kw: {
                "language": "en",
                "segments": [
                    {"start": 0, "end": 120, "text": "Hello world"},
                    {"start": 120, "end": 240, "text": "Goodbye world"},
                ],
            },
        )

        from visulize.pipeline.runner import _run_progressive_phase1
        _run_progressive_phase1(job.id, store)

        job = store.load_job(job.id)
        assert job.status == JobStatus.PARTIAL_READY
        assert job.highres_chunks is not None
        assert job.highres_chunks["total"] > 0
        assert job.highres_chunks["ready"] == []

        # Verify text tasks were spawned (SUMMARIZE_TRANSCRIPT but not ANALYZE_FRAMES)
        tasks = store.load_tasks(job.id)
        types = {t.type for t in tasks}
        assert TaskType.SUMMARIZE_TRANSCRIPT in types
        assert TaskType.ANALYZE_FRAMES not in types

    def test_phase1_saves_manifest(self, tmp_path, monkeypatch):
        """Phase 1 should save a manifest with sections."""
        store = Storage(data_dir=str(tmp_path / "data"))
        job = Job.create(source="https://youtube.com/watch?v=test")
        store.save_job(job)

        lowres_dir = store.get_job_dir(job.id) / "lowres"
        lowres_dir.mkdir(parents=True)
        (lowres_dir / "test_lowres.mp4").write_bytes(b"fake video")

        monkeypatch.setattr(
            "visulize.pipeline.runner.download_lowres",
            lambda *a, **kw: {"id": "test", "title": "Test"},
        )
        monkeypatch.setattr(
            "visulize.pipeline.runner.get_transcript",
            lambda *a, **kw: {
                "language": "en",
                "segments": [
                    {"start": 0, "end": 120, "text": "Hello"},
                    {"start": 120, "end": 240, "text": "World"},
                ],
            },
        )

        from visulize.pipeline.runner import _run_progressive_phase1
        _run_progressive_phase1(job.id, store)

        manifest = store.load_manifest(job.id)
        assert manifest is not None
        assert "sections" in manifest
        assert manifest["video_meta"]["title"] == "Test"

    def test_cached_transcript_keeps_video_title(self, tmp_path, monkeypatch):
        """A second job on the same video reuses the transcript cache and still gets the title."""
        store = Storage(data_dir=str(tmp_path / "data"))
        source = "https://youtube.com/watch?v=abcdefghijk"
        first = Job.create(source=source)
        store.save_job(first)
        lowres_dir = store.get_job_dir(first.id) / "lowres"
        lowres_dir.mkdir(parents=True)
        (lowres_dir / "abcdefghijk_lowres.mp4").write_bytes(b"fake video")
        monkeypatch.setattr(
            "visulize.pipeline.runner.download_lowres",
            lambda *a, **kw: {"id": "abcdefghijk", "title": "Real Video Title"},
        )
        monkeypatch.setattr(
            "visulize.pipeline.runner.get_transcript",
            lambda *a, **kw: {"language": "en", "segments": [{"start": 0, "end": 60, "text": "Hi"}]},
        )
        from visulize.pipeline.runner import _run_progressive_phase1
        _run_progressive_phase1(first.id, store)

        def no_download(*a, **kw):
            raise AssertionError("cache hit must not download again")

        monkeypatch.setattr("visulize.pipeline.runner.download_lowres", no_download)
        second = Job.create(source=source)
        store.save_job(second)
        _run_progressive_phase1(second.id, store)

        assert store.load_manifest(second.id)["video_meta"]["title"] == "Real Video Title"

    def test_cached_transcript_without_info_falls_back_to_job_title(self, tmp_path, monkeypatch):
        store = Storage(data_dir=str(tmp_path / "data"))
        source = "https://youtube.com/watch?v=abcdefghijk"
        store.save_ref_transcript(
            "abcdefghijk", {"language": "en", "segments": [{"start": 0, "end": 60, "text": "Hi"}]})
        job = Job.create(source=source, title="Title From Source Set")
        store.save_job(job)
        from visulize.pipeline.runner import _run_progressive_phase1
        _run_progressive_phase1(job.id, store)
        assert store.load_manifest(job.id)["video_meta"]["title"] == "Title From Source Set"

    def test_phase2_downloads_chunks_and_spawns_visual(self, tmp_path, monkeypatch):
        """Phase 2 should download chunks and spawn ANALYZE_FRAMES tasks."""
        store = Storage(data_dir=str(tmp_path / "data"))
        job = Job.create(source="https://youtube.com/watch?v=test")
        job.highres_chunks = {"ready": [], "total": 1, "method": None}
        store.save_job(job)

        # Create a minimal manifest (as Phase 1 would)
        sections = [Section(index=0, start=0.0, end=240.0, transcript="hello", keyframe_paths=[])]
        store.save_manifest(job.id, sections, {
            "title": "Test", "url": "", "duration": 240.0,
            "total_sections": 1, "pipeline_version": "test",
        })

        # Mock download_chunk
        chunk_dir = store.get_job_dir(job.id) / "highres_chunks"
        chunk_dir.mkdir(parents=True)
        fake_chunk = chunk_dir / "chunk_000.mp4"
        fake_chunk.write_bytes(b"fake chunk")
        monkeypatch.setattr(
            "visulize.pipeline.runner.download_chunk",
            lambda *a, **kw: fake_chunk,
        )

        # Mock extract_keyframes
        monkeypatch.setattr(
            "visulize.pipeline.runner.extract_keyframes",
            lambda *a, **kw: [{"path": "/frame0.png"}],
        )

        from visulize.pipeline.runner import _run_progressive_phase2
        _run_progressive_phase2(job.id, store)

        job = store.load_job(job.id)
        assert job.status == JobStatus.READY
        assert job.progress == 1.0

        # Verify ANALYZE_FRAMES tasks were spawned
        tasks = store.load_tasks(job.id)
        analyze_tasks = [t for t in tasks if t.type == TaskType.ANALYZE_FRAMES]
        assert len(analyze_tasks) >= 1

    def test_phase2_full_download_fallback_updates_ready_chunks(self, tmp_path, monkeypatch):
        """When chunk download fails and full download is used, highres_chunks.ready should list all chunks."""
        store = Storage(data_dir=str(tmp_path / "data"))
        job = Job.create(source="https://youtube.com/watch?v=test")
        job.highres_chunks = {"ready": [], "total": 3, "method": None}
        store.save_job(job)

        # 3 sections
        sections = [
            Section(index=0, start=0.0, end=120.0, transcript="a", keyframe_paths=[]),
            Section(index=1, start=120.0, end=240.0, transcript="b", keyframe_paths=[]),
            Section(index=2, start=240.0, end=360.0, transcript="c", keyframe_paths=[]),
        ]
        store.save_manifest(job.id, sections, {
            "title": "Test", "url": "", "duration": 360.0,
            "total_sections": 3, "pipeline_version": "test",
        })

        # download_chunk returns None (all methods fail)
        monkeypatch.setattr(
            "visulize.pipeline.runner.download_chunk",
            lambda *a, **kw: None,
        )

        # download_video (full fallback) succeeds
        full_dir = store.get_job_dir(job.id) / "fullres"
        full_dir.mkdir(parents=True)
        (full_dir / "test.mp4").write_bytes(b"full video")
        monkeypatch.setattr(
            "visulize.pipeline.runner.download_video",
            lambda *a, **kw: {"title": "Test"},
        )

        monkeypatch.setattr(
            "visulize.pipeline.runner.extract_keyframes",
            lambda *a, **kw: [{"path": "/frame.png"}],
        )

        from visulize.pipeline.runner import _run_progressive_phase2
        _run_progressive_phase2(job.id, store)

        job = store.load_job(job.id)
        assert job.status == JobStatus.READY
        # The key fix: all chunk indices should be in ready list
        assert sorted(job.highres_chunks["ready"]) == [0, 1, 2]
        assert job.highres_chunks["method"] == "full_download"

    def test_phase2_successful_chunks_updates_ready(self, tmp_path, monkeypatch):
        """When chunks download successfully, highres_chunks.ready should track each one."""
        store = Storage(data_dir=str(tmp_path / "data"))
        job = Job.create(source="https://youtube.com/watch?v=test")
        job.highres_chunks = {"ready": [], "total": 2, "method": None}
        store.save_job(job)

        sections = [
            Section(index=0, start=0.0, end=120.0, transcript="a", keyframe_paths=[]),
            Section(index=1, start=120.0, end=240.0, transcript="b", keyframe_paths=[]),
        ]
        store.save_manifest(job.id, sections, {
            "title": "Test", "url": "", "duration": 240.0,
            "total_sections": 2, "pipeline_version": "test",
        })

        chunk_dir = store.get_job_dir(job.id) / "highres_chunks"
        chunk_dir.mkdir(parents=True)
        (chunk_dir / "chunk_000.mp4").write_bytes(b"chunk0")
        (chunk_dir / "chunk_001.mp4").write_bytes(b"chunk1")

        call_count = [0]
        def mock_download_chunk(*a, **kw):
            idx = call_count[0]
            call_count[0] += 1
            return chunk_dir / f"chunk_{idx:03d}.mp4"

        monkeypatch.setattr("visulize.pipeline.runner.download_chunk", mock_download_chunk)
        monkeypatch.setattr(
            "visulize.pipeline.runner.extract_keyframes",
            lambda *a, **kw: [{"path": "/frame.png"}],
        )

        from visulize.pipeline.runner import _run_progressive_phase2
        _run_progressive_phase2(job.id, store)

        job = store.load_job(job.id)
        assert job.status == JobStatus.READY
        assert sorted(job.highres_chunks["ready"]) == [0, 1]
        assert job.highres_chunks["method"] == "download_sections"

    def test_progressive_pipeline_error_handling(self, tmp_path, monkeypatch):
        """Pipeline should set ERROR status on failure."""
        store = Storage(data_dir=str(tmp_path / "data"))
        job = Job.create(source="https://youtube.com/watch?v=test")
        store.save_job(job)

        monkeypatch.setattr(
            "visulize.pipeline.runner.download_lowres",
            lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("download failed")),
        )

        from visulize.pipeline.runner import run_progressive_pipeline
        with pytest.raises(RuntimeError, match="download failed"):
            run_progressive_pipeline(job.id, store)

        job = store.load_job(job.id)
        assert job.status == JobStatus.ERROR
        assert "download failed" in job.error


class TestServerProgressiveIntegration:
    def test_get_job_status_includes_highres_chunks(self, tmp_path):
        """get_job_status should include highres_chunks when job has them."""
        from visulize.server import _handle_get_job_status

        store = Storage(data_dir=str(tmp_path / "data"))
        job = Job.create(source="test.mp4")
        job.highres_chunks = {"ready": [0, 1], "total": 5, "method": "download_sections"}
        store.save_job(job)
        result = _handle_get_job_status(job.id, store)
        assert "highres_chunks" in result
        assert result["highres_chunks"]["ready"] == [0, 1]
        assert result["highres_chunks"]["total"] == 5

    def test_get_job_status_omits_highres_chunks_when_none(self, tmp_path):
        """get_job_status should not include highres_chunks when None."""
        from visulize.server import _handle_get_job_status

        store = Storage(data_dir=str(tmp_path / "data"))
        job = Job.create(source="test.mp4")
        store.save_job(job)
        result = _handle_get_job_status(job.id, store)
        assert result.get("highres_chunks") is None
