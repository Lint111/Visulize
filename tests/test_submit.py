"""Submitting a video that already has a job must not start a second one."""

import asyncio
from concurrent.futures import Future

import pytest

from visulize import server
from visulize.storage import Storage
from visulize.work.models import Job, JobStatus

VIDEO = "dQw4w9WgXcQ"


@pytest.fixture
def submitted(tmp_path, monkeypatch):
    """Route the server to a temporary data directory; collects the job ids whose pipeline starts."""
    monkeypatch.setattr(server, "DATA_DIR", tmp_path / "data")
    started = []

    def submit(fn, job_id, *args, **kwargs):
        started.append(job_id)
        future = Future()
        future.set_result(None)
        return future

    monkeypatch.setattr(server._executor, "submit", submit)
    return started


def _submit_video(url, **kwargs):
    return asyncio.run(server.submit_video(url, **kwargs))


def _submit_job(url, **kwargs):
    return asyncio.run(server.submit_job(url, **kwargs))


def _existing(status, source=f"https://www.youtube.com/watch?v={VIDEO}", error=None):
    job = Job.create(source=source)
    job.update_status(status)
    job.error = error
    Storage(server.DATA_DIR).save_job(job)
    return job


@pytest.mark.parametrize("submit", [_submit_video, _submit_job])
@pytest.mark.parametrize("url", [
    f"https://youtu.be/{VIDEO}",
    f"https://youtu.be/{VIDEO}?si=share&t=30",
    f"https://www.youtube.com/watch?v={VIDEO}&list=PL123&index=4",
    f"https://m.youtube.com/watch?app=desktop&v={VIDEO}",
    f"https://www.youtube.com/shorts/{VIDEO}",
])
def test_any_url_of_the_same_video_returns_the_existing_job(submitted, submit, url):
    job = _existing(JobStatus.READY)
    result = submit(url)
    assert (result["job_id"], result["status"], result["existing_job"]) == (job.id, "ready", True)
    assert submitted == []
    assert len(Storage(server.DATA_DIR).list_jobs()) == 1


def test_failed_job_is_returned_with_its_error_and_nothing_is_dispatched(submitted):
    job = _existing(JobStatus.ERROR, error="Download failed")
    result = _submit_video(f"https://youtu.be/{VIDEO}", options={"auto_execute": "claude"})
    assert (result["job_id"], result["status"], result["error"]) == (job.id, "error", "Download failed")
    assert "resume_job" in result["note"]
    assert submitted == [] and job.id not in server._auto_runners


def test_finished_job_is_preferred_over_a_newer_failed_one(submitted):
    ready = _existing(JobStatus.READY)
    _existing(JobStatus.ERROR)
    assert _submit_video(f"https://youtu.be/{VIDEO}")["job_id"] == ready.id


@pytest.mark.parametrize("submit", [_submit_video, _submit_job])
def test_force_new_starts_another_job(submitted, submit):
    job = _existing(JobStatus.READY)
    result = submit(f"https://youtu.be/{VIDEO}", force_new=True)
    assert result["job_id"] != job.id and result["existing_job"] is False
    assert submitted == [result["job_id"]]


def test_other_sources_start_a_new_job(submitted):
    _existing(JobStatus.READY)
    # another video, another site with the same id text, and a research topic given twice
    sources = ["https://youtu.be/AAAAAAAAAAA", f"https://example.com/watch?v={VIDEO}"]
    results = [_submit_video(u) for u in sources]
    results += [_submit_job("leaf shading", mode="research") for _ in range(2)]
    assert not any(r["existing_job"] for r in results)
    assert submitted == [r["job_id"] for r in results]


def test_same_local_file_returns_the_existing_job(submitted, tmp_path):
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"video")
    first = _submit_video(str(clip))
    again = _submit_video(str(tmp_path / "x" / ".." / "clip.mp4"))
    assert again["job_id"] == first["job_id"] and again["existing_job"] is True
