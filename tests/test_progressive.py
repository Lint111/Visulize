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
