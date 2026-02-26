"""Flat file storage for jobs, tasks, manifests, and transcripts."""

from __future__ import annotations

import json
from pathlib import Path

from visulize.work.models import Job, Task, Section


class Storage:
    def __init__(self, data_dir: Path | str):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)

    def get_job_dir(self, job_id: str) -> Path:
        d = self.data_dir / job_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    # --- Jobs ---

    def save_job(self, job: Job) -> None:
        job_dir = self.get_job_dir(job.id)
        (job_dir / "job.json").write_text(json.dumps(job.to_dict(), indent=2))

    def load_job(self, job_id: str) -> Job | None:
        path = self.data_dir / job_id / "job.json"
        if not path.exists():
            return None
        return Job.from_dict(json.loads(path.read_text()))

    def list_jobs(self) -> list[Job]:
        jobs = []
        for d in self.data_dir.iterdir():
            if d.is_dir() and (d / "job.json").exists():
                jobs.append(Job.from_dict(json.loads((d / "job.json").read_text())))
        return jobs

    # --- Tasks ---

    def save_tasks(self, job_id: str, tasks: list[Task]) -> None:
        job_dir = self.get_job_dir(job_id)
        data = [t.to_dict() for t in tasks]
        (job_dir / "work_log.json").write_text(json.dumps(data, indent=2))

    def load_tasks(self, job_id: str) -> list[Task]:
        path = self.data_dir / job_id / "work_log.json"
        if not path.exists():
            return []
        return [Task.from_dict(d) for d in json.loads(path.read_text())]

    def update_task(self, job_id: str, task: Task) -> None:
        tasks = self.load_tasks(job_id)
        for i, t in enumerate(tasks):
            if t.id == task.id:
                tasks[i] = task
                break
        self.save_tasks(job_id, tasks)

    # --- Manifest ---

    def save_manifest(self, job_id: str, sections: list[Section], video_meta: dict) -> None:
        job_dir = self.get_job_dir(job_id)
        data = {
            "video_meta": video_meta,
            "sections": [s.to_dict() for s in sections],
        }
        (job_dir / "manifest.json").write_text(json.dumps(data, indent=2))

    def load_manifest(self, job_id: str) -> dict | None:
        path = self.data_dir / job_id / "manifest.json"
        if not path.exists():
            return None
        return json.loads(path.read_text())

    # --- Transcript ---

    def save_transcript(self, job_id: str, transcript: dict) -> None:
        job_dir = self.get_job_dir(job_id)
        (job_dir / "transcript.json").write_text(json.dumps(transcript, indent=2))

    def load_transcript(self, job_id: str) -> dict | None:
        path = self.data_dir / job_id / "transcript.json"
        if not path.exists():
            return None
        return json.loads(path.read_text())
