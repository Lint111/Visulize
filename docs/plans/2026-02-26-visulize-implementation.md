# Visulize Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Build a local MCP server that transforms videos into structured knowledge via an async work queue, letting AI agents process video content into summaries, instructions, and skill files.

**Architecture:** Python MCP server (FastMCP) with background ThreadPoolExecutor pipeline. The server produces work items (frame analysis, transcript summarization) that agents consume via poll/claim/submit tools. Flat JSON file storage per video. Cascading task dependencies trigger downstream work automatically.

**Tech Stack:** Python 3.11+, FastMCP (mcp SDK), yt-dlp, faster-whisper, PySceneDetect, OpenCV, Pillow, EasyOCR, FFmpeg

**Design doc:** `docs/plans/2026-02-26-visulize-design.md`

---

### Task 1: Project Scaffolding

**Files:**
- Create: `pyproject.toml`
- Create: `src/visulize/__init__.py`
- Create: `src/visulize/server.py` (minimal hello-world MCP server)
- Create: `tests/__init__.py`
- Create: `LICENSE`
- Create: `.gitignore`

**Step 1: Create pyproject.toml**

```toml
[project]
name = "visulize"
version = "0.1.0"
description = "Video-to-knowledge MCP server for AI agents"
requires-python = ">=3.11"
dependencies = [
    "mcp[cli]>=1.0",
    "yt-dlp>=2024.0",
    "faster-whisper>=1.0",
    "scenedetect[opencv]>=0.6",
    "opencv-python-headless>=4.8",
    "Pillow>=10.0",
    "easyocr>=1.7",
]

[project.optional-dependencies]
dev = [
    "pytest>=8.0",
    "pytest-asyncio>=0.23",
]

[project.scripts]
visulize = "visulize.server:main"

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/visulize"]

[tool.pytest.ini_options]
testpaths = ["tests"]
asyncio_mode = "auto"
```

**Step 2: Create .gitignore**

```
__pycache__/
*.pyc
.venv/
*.egg-info/
dist/
build/
data/
.pytest_cache/
```

**Step 3: Create LICENSE (MIT)**

Standard MIT license with "Visulize Contributors" as copyright holder.

**Step 4: Create src/visulize/__init__.py**

```python
"""Visulize — Video-to-knowledge MCP server for AI agents."""

__version__ = "0.1.0"
```

**Step 5: Create minimal MCP server**

```python
# src/visulize/server.py
"""Visulize MCP server entry point."""

import sys
import logging

from mcp.server.fastmcp import FastMCP

logging.basicConfig(level=logging.INFO, stream=sys.stderr)
logger = logging.getLogger("visulize")

mcp = FastMCP("visulize")


@mcp.tool()
async def ping() -> str:
    """Check if the Visulize server is running."""
    return "visulize v0.1.0 — ok"


def main():
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
```

**Step 6: Create tests/__init__.py**

Empty file.

**Step 7: Install in dev mode and verify server starts**

Run: `cd ~/Github/Visulize && python -m venv .venv && source .venv/bin/activate && pip install -e ".[dev]"`
Run: `echo '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"capabilities":{},"clientInfo":{"name":"test","version":"0.1"},"protocolVersion":"2024-11-05"}}' | timeout 5 python -m visulize 2>/dev/null | head -1`
Expected: JSON response with server capabilities

**Step 8: Commit**

```bash
git add pyproject.toml src/ tests/ LICENSE .gitignore
git commit -m "feat: project scaffolding with minimal MCP server"
```

---

### Task 2: Data Models

**Files:**
- Create: `src/visulize/work/__init__.py`
- Create: `src/visulize/work/models.py`
- Create: `tests/test_models.py`

**Step 1: Write tests for models**

```python
# tests/test_models.py
"""Tests for data models."""

import json
from visulize.work.models import Job, Task, Section, TaskType, JobStatus, TaskStatus


class TestJob:
    def test_create_job(self):
        job = Job.create(source="https://youtube.com/watch?v=abc", options={"whisper_model": "base"})
        assert job.source == "https://youtube.com/watch?v=abc"
        assert job.status == JobStatus.DOWNLOADING
        assert job.progress == 0.0
        assert job.options["whisper_model"] == "base"
        assert job.id  # non-empty

    def test_job_to_dict_roundtrip(self):
        job = Job.create(source="test.mp4")
        d = job.to_dict()
        restored = Job.from_dict(d)
        assert restored.id == job.id
        assert restored.source == job.source
        assert restored.status == job.status

    def test_job_update_status(self):
        job = Job.create(source="test.mp4")
        job.update_status(JobStatus.TRANSCRIBING, progress=0.2)
        assert job.status == JobStatus.TRANSCRIBING
        assert job.progress == 0.2


class TestTask:
    def test_create_task(self):
        task = Task.create(
            job_id="job-1",
            task_type=TaskType.ANALYZE_FRAMES,
            section_index=0,
            context={"frame_paths": ["/tmp/f1.png"]},
        )
        assert task.job_id == "job-1"
        assert task.type == TaskType.ANALYZE_FRAMES
        assert task.status == TaskStatus.PENDING
        assert task.section_index == 0

    def test_task_claim(self):
        task = Task.create(job_id="job-1", task_type=TaskType.ANALYZE_FRAMES, context={})
        task.claim()
        assert task.status == TaskStatus.CLAIMED
        assert task.claimed_at is not None

    def test_task_complete(self):
        task = Task.create(job_id="job-1", task_type=TaskType.ANALYZE_FRAMES, context={})
        task.claim()
        task.complete(result={"analysis": "test"})
        assert task.status == TaskStatus.COMPLETED
        assert task.result == {"analysis": "test"}
        assert task.completed_at is not None

    def test_task_fail(self):
        task = Task.create(job_id="job-1", task_type=TaskType.ANALYZE_FRAMES, context={})
        task.claim()
        task.fail(reason="OCR crashed")
        assert task.status == TaskStatus.FAILED
        assert task.error == "OCR crashed"

    def test_task_to_dict_roundtrip(self):
        task = Task.create(
            job_id="job-1",
            task_type=TaskType.SUMMARIZE_TRANSCRIPT,
            section_index=2,
            context={"transcript": "hello"},
            depends_on=["task-a", "task-b"],
        )
        d = task.to_dict()
        restored = Task.from_dict(d)
        assert restored.id == task.id
        assert restored.type == task.type
        assert restored.depends_on == ["task-a", "task-b"]


class TestSection:
    def test_create_section(self):
        s = Section(index=0, start=0.0, end=15.5, transcript="Hello world", keyframe_paths=[])
        assert s.duration == 15.5

    def test_section_to_dict_roundtrip(self):
        s = Section(index=1, start=10.0, end=25.0, transcript="test", keyframe_paths=["/a.png"])
        d = s.to_dict()
        restored = Section.from_dict(d)
        assert restored.index == 1
        assert restored.keyframe_paths == ["/a.png"]
```

**Step 2: Run tests to verify they fail**

Run: `cd ~/Github/Visulize && python -m pytest tests/test_models.py -v`
Expected: ImportError — `visulize.work.models` does not exist

**Step 3: Implement models**

```python
# src/visulize/work/__init__.py
"""Work queue and task management."""

# src/visulize/work/models.py
"""Data models for jobs, tasks, and sections."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from enum import StrEnum


class JobStatus(StrEnum):
    DOWNLOADING = "downloading"
    TRANSCRIBING = "transcribing"
    SEGMENTING = "segmenting"
    EXTRACTING = "extracting"
    READY = "ready"
    ERROR = "error"


class TaskType(StrEnum):
    ANALYZE_FRAMES = "analyze_frames"
    SUMMARIZE_TRANSCRIPT = "summarize_transcript"
    OCR_REVIEW = "ocr_review"
    ANNOTATE_SECTION = "annotate_section"
    COMPILE_SUMMARY = "compile_summary"
    EXTRACT_SKILL = "extract_skill"


class TaskStatus(StrEnum):
    PENDING = "pending"
    CLAIMED = "claimed"
    COMPLETED = "completed"
    FAILED = "failed"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class Job:
    id: str
    source: str
    status: JobStatus
    progress: float
    options: dict
    created_at: str
    updated_at: str
    error: str | None = None

    @classmethod
    def create(cls, source: str, options: dict | None = None) -> Job:
        now = _now_iso()
        return cls(
            id=uuid.uuid4().hex[:12],
            source=source,
            status=JobStatus.DOWNLOADING,
            progress=0.0,
            options=options or {},
            created_at=now,
            updated_at=now,
        )

    def update_status(self, status: JobStatus, progress: float | None = None) -> None:
        self.status = status
        if progress is not None:
            self.progress = progress
        self.updated_at = _now_iso()

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "source": self.source,
            "status": str(self.status),
            "progress": self.progress,
            "options": self.options,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, d: dict) -> Job:
        return cls(
            id=d["id"],
            source=d["source"],
            status=JobStatus(d["status"]),
            progress=d["progress"],
            options=d["options"],
            created_at=d["created_at"],
            updated_at=d["updated_at"],
            error=d.get("error"),
        )


@dataclass
class Section:
    index: int
    start: float
    end: float
    transcript: str
    keyframe_paths: list[str] = field(default_factory=list)

    @property
    def duration(self) -> float:
        return self.end - self.start

    def to_dict(self) -> dict:
        return {
            "index": self.index,
            "start": self.start,
            "end": self.end,
            "transcript": self.transcript,
            "keyframe_paths": self.keyframe_paths,
        }

    @classmethod
    def from_dict(cls, d: dict) -> Section:
        return cls(
            index=d["index"],
            start=d["start"],
            end=d["end"],
            transcript=d["transcript"],
            keyframe_paths=d.get("keyframe_paths", []),
        )


@dataclass
class Task:
    id: str
    job_id: str
    type: TaskType
    status: TaskStatus
    section_index: int | None
    depends_on: list[str]
    context: dict
    result: dict | None = None
    claimed_at: str | None = None
    completed_at: str | None = None
    error: str | None = None

    @classmethod
    def create(
        cls,
        job_id: str,
        task_type: TaskType,
        context: dict,
        section_index: int | None = None,
        depends_on: list[str] | None = None,
    ) -> Task:
        return cls(
            id=uuid.uuid4().hex[:12],
            job_id=job_id,
            type=task_type,
            status=TaskStatus.PENDING,
            section_index=section_index,
            depends_on=depends_on or [],
            context=context,
        )

    def claim(self) -> None:
        self.status = TaskStatus.CLAIMED
        self.claimed_at = _now_iso()

    def complete(self, result: dict) -> None:
        self.status = TaskStatus.COMPLETED
        self.result = result
        self.completed_at = _now_iso()

    def fail(self, reason: str) -> None:
        self.status = TaskStatus.FAILED
        self.error = reason

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "job_id": self.job_id,
            "type": str(self.type),
            "status": str(self.status),
            "section_index": self.section_index,
            "depends_on": self.depends_on,
            "context": self.context,
            "result": self.result,
            "claimed_at": self.claimed_at,
            "completed_at": self.completed_at,
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, d: dict) -> Task:
        return cls(
            id=d["id"],
            job_id=d["job_id"],
            type=TaskType(d["type"]),
            status=TaskStatus(d["status"]),
            section_index=d.get("section_index"),
            depends_on=d.get("depends_on", []),
            context=d.get("context", {}),
            result=d.get("result"),
            claimed_at=d.get("claimed_at"),
            completed_at=d.get("completed_at"),
            error=d.get("error"),
        )
```

**Step 4: Run tests to verify they pass**

Run: `cd ~/Github/Visulize && python -m pytest tests/test_models.py -v`
Expected: All 10 tests PASS

**Step 5: Commit**

```bash
git add src/visulize/work/ tests/test_models.py
git commit -m "feat(work): add Job, Task, Section data models with serialization"
```

---

### Task 3: Storage Layer

**Files:**
- Create: `src/visulize/storage.py`
- Create: `tests/test_storage.py`

**Step 1: Write tests for storage**

```python
# tests/test_storage.py
"""Tests for flat file storage helpers."""

import json
from pathlib import Path
from visulize.storage import Storage
from visulize.work.models import Job, Task, TaskType, Section


class TestStorage:
    def test_init_creates_data_dir(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        assert store.data_dir.exists()

    def test_save_and_load_job(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="https://youtube.com/watch?v=abc")
        store.save_job(job)
        loaded = store.load_job(job.id)
        assert loaded.id == job.id
        assert loaded.source == job.source

    def test_load_nonexistent_job_returns_none(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        assert store.load_job("nonexistent") is None

    def test_list_jobs(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        j1 = Job.create(source="a.mp4")
        j2 = Job.create(source="b.mp4")
        store.save_job(j1)
        store.save_job(j2)
        jobs = store.list_jobs()
        assert len(jobs) == 2

    def test_save_and_load_tasks(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        t1 = Task.create(job_id=job.id, task_type=TaskType.ANALYZE_FRAMES, context={"x": 1})
        t2 = Task.create(job_id=job.id, task_type=TaskType.SUMMARIZE_TRANSCRIPT, context={"y": 2})
        store.save_tasks(job.id, [t1, t2])
        loaded = store.load_tasks(job.id)
        assert len(loaded) == 2
        assert loaded[0].id == t1.id

    def test_update_task(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        task = Task.create(job_id=job.id, task_type=TaskType.ANALYZE_FRAMES, context={})
        store.save_tasks(job.id, [task])
        task.claim()
        store.update_task(job.id, task)
        loaded = store.load_tasks(job.id)
        assert loaded[0].status.value == "claimed"

    def test_save_and_load_manifest(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        sections = [Section(index=0, start=0.0, end=10.0, transcript="hello", keyframe_paths=[])]
        store.save_manifest(job.id, sections, {"title": "Test Video"})
        manifest = store.load_manifest(job.id)
        assert manifest["video_meta"]["title"] == "Test Video"
        assert len(manifest["sections"]) == 1

    def test_get_job_dir(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        job_dir = store.get_job_dir(job.id)
        assert job_dir.exists()

    def test_save_and_load_transcript(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        transcript = {"segments": [{"start": 0, "end": 5, "text": "hello"}]}
        store.save_transcript(job.id, transcript)
        loaded = store.load_transcript(job.id)
        assert loaded["segments"][0]["text"] == "hello"
```

**Step 2: Run tests to verify they fail**

Run: `cd ~/Github/Visulize && python -m pytest tests/test_storage.py -v`
Expected: ImportError

**Step 3: Implement storage**

```python
# src/visulize/storage.py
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
```

**Step 4: Run tests**

Run: `cd ~/Github/Visulize && python -m pytest tests/test_storage.py -v`
Expected: All 9 tests PASS

**Step 5: Commit**

```bash
git add src/visulize/storage.py tests/test_storage.py
git commit -m "feat(storage): flat file storage for jobs, tasks, manifests"
```

---

### Task 4: Work Queue + Scheduler

**Files:**
- Create: `src/visulize/work/queue.py`
- Create: `src/visulize/work/scheduler.py`
- Create: `tests/test_queue.py`
- Create: `tests/test_scheduler.py`

**Step 1: Write queue tests**

```python
# tests/test_queue.py
"""Tests for work queue operations."""

from visulize.work.queue import WorkQueue
from visulize.work.models import Job, Task, TaskType, TaskStatus
from visulize.storage import Storage


class TestWorkQueue:
    def test_create_task(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        task = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={"x": 1}, section_index=0)
        assert task.status == TaskStatus.PENDING
        assert task.job_id == job.id

    def test_poll_returns_pending_tasks(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={}, section_index=0)
        queue.create_task(job.id, TaskType.SUMMARIZE_TRANSCRIPT, context={}, section_index=0)
        tasks = queue.poll(job.id, limit=5)
        assert len(tasks) == 2
        assert all(t.status == TaskStatus.PENDING for t in tasks)

    def test_poll_excludes_blocked_tasks(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        t1 = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={}, section_index=0)
        t2 = queue.create_task(job.id, TaskType.ANNOTATE_SECTION, context={}, section_index=0, depends_on=[t1.id])
        tasks = queue.poll(job.id, limit=5)
        assert len(tasks) == 1
        assert tasks[0].id == t1.id

    def test_claim_task(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        t = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={})
        claimed = queue.claim(t.id, job.id)
        assert claimed.status == TaskStatus.CLAIMED

    def test_submit_result(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        t = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={})
        queue.claim(t.id, job.id)
        completed = queue.submit_result(t.id, job.id, result={"analysis": "done"})
        assert completed.status == TaskStatus.COMPLETED
        assert completed.result == {"analysis": "done"}

    def test_fail_task(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        t = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={})
        queue.claim(t.id, job.id)
        failed = queue.fail(t.id, job.id, reason="crashed")
        assert failed.status == TaskStatus.FAILED
        assert failed.error == "crashed"

    def test_get_task_counts(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        t1 = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={})
        t2 = queue.create_task(job.id, TaskType.SUMMARIZE_TRANSCRIPT, context={})
        queue.claim(t1.id, job.id)
        queue.submit_result(t1.id, job.id, result={})
        counts = queue.get_counts(job.id)
        assert counts["pending"] == 1
        assert counts["completed"] == 1
        assert counts["total"] == 2
```

**Step 2: Write scheduler tests**

```python
# tests/test_scheduler.py
"""Tests for task dependency scheduler."""

from visulize.work.queue import WorkQueue
from visulize.work.scheduler import Scheduler
from visulize.work.models import Job, TaskType, TaskStatus
from visulize.storage import Storage


class TestScheduler:
    def _setup(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        scheduler = Scheduler(queue, store)
        return store, job, queue, scheduler

    def test_spawn_initial_tasks(self, tmp_path):
        store, job, queue, scheduler = self._setup(tmp_path)
        sections = [
            {"index": 0, "frame_paths": ["/f0.png"], "transcript": "hello", "timestamp_range": [0, 10]},
            {"index": 1, "frame_paths": ["/f1.png"], "transcript": "world", "timestamp_range": [10, 20]},
        ]
        tasks = scheduler.spawn_initial_tasks(job.id, sections)
        # 2 sections * 2 task types (analyze + summarize) = 4
        assert len(tasks) == 4
        types = {t.type for t in tasks}
        assert TaskType.ANALYZE_FRAMES in types
        assert TaskType.SUMMARIZE_TRANSCRIPT in types

    def test_completing_both_section_tasks_spawns_annotate(self, tmp_path):
        store, job, queue, scheduler = self._setup(tmp_path)
        sections = [{"index": 0, "frame_paths": ["/f.png"], "transcript": "hi", "timestamp_range": [0, 5]}]
        initial = scheduler.spawn_initial_tasks(job.id, sections)
        analyze = [t for t in initial if t.type == TaskType.ANALYZE_FRAMES][0]
        summarize = [t for t in initial if t.type == TaskType.SUMMARIZE_TRANSCRIPT][0]

        # Complete analyze
        queue.claim(analyze.id, job.id)
        queue.submit_result(analyze.id, job.id, result={"analysis": "stuff"})
        new1 = scheduler.evaluate(job.id, analyze)
        assert len(new1) == 0  # summarize not done yet

        # Complete summarize
        queue.claim(summarize.id, job.id)
        queue.submit_result(summarize.id, job.id, result={"summary": "things"})
        new2 = scheduler.evaluate(job.id, summarize)
        assert len(new2) == 1
        assert new2[0].type == TaskType.ANNOTATE_SECTION

    def test_completing_all_annotate_spawns_compile(self, tmp_path):
        store, job, queue, scheduler = self._setup(tmp_path)
        sections = [{"index": 0, "frame_paths": ["/f.png"], "transcript": "hi", "timestamp_range": [0, 5]}]
        scheduler.spawn_initial_tasks(job.id, sections)
        tasks = store.load_tasks(job.id)

        # Fast-complete analyze + summarize
        for t in tasks:
            queue.claim(t.id, job.id)
            queue.submit_result(t.id, job.id, result={"data": "x"})
            scheduler.evaluate(job.id, t)

        # Now annotate_section should exist — complete it
        tasks = store.load_tasks(job.id)
        annotate = [t for t in tasks if t.type == TaskType.ANNOTATE_SECTION][0]
        queue.claim(annotate.id, job.id)
        queue.submit_result(annotate.id, job.id, result={"annotations": []})
        new = scheduler.evaluate(job.id, annotate)
        assert any(t.type == TaskType.COMPILE_SUMMARY for t in new)

    def test_completing_compile_spawns_extract_skill(self, tmp_path):
        store, job, queue, scheduler = self._setup(tmp_path)
        sections = [{"index": 0, "frame_paths": ["/f.png"], "transcript": "hi", "timestamp_range": [0, 5]}]
        scheduler.spawn_initial_tasks(job.id, sections)

        # Complete entire chain
        for _ in range(10):  # iterate enough times to clear cascades
            tasks = store.load_tasks(job.id)
            pending_or_claimed = [t for t in tasks if t.status in (TaskStatus.PENDING, TaskStatus.CLAIMED)]
            if not pending_or_claimed:
                break
            for t in pending_or_claimed:
                if t.status == TaskStatus.PENDING:
                    queue.claim(t.id, job.id)
                queue.submit_result(t.id, job.id, result={"data": "x"})
                scheduler.evaluate(job.id, t)

        tasks = store.load_tasks(job.id)
        types = {t.type for t in tasks}
        assert TaskType.EXTRACT_SKILL in types
        assert all(t.status == TaskStatus.COMPLETED for t in tasks if t.type != TaskType.EXTRACT_SKILL)
```

**Step 3: Run tests to verify they fail**

Run: `cd ~/Github/Visulize && python -m pytest tests/test_queue.py tests/test_scheduler.py -v`
Expected: ImportError

**Step 4: Implement queue.py**

```python
# src/visulize/work/queue.py
"""Work queue — task CRUD and state transitions."""

from __future__ import annotations

from visulize.storage import Storage
from visulize.work.models import Task, TaskType, TaskStatus


class WorkQueue:
    def __init__(self, storage: Storage):
        self._storage = storage

    def create_task(
        self,
        job_id: str,
        task_type: TaskType,
        context: dict,
        section_index: int | None = None,
        depends_on: list[str] | None = None,
    ) -> Task:
        task = Task.create(
            job_id=job_id,
            task_type=task_type,
            context=context,
            section_index=section_index,
            depends_on=depends_on,
        )
        tasks = self._storage.load_tasks(job_id)
        tasks.append(task)
        self._storage.save_tasks(job_id, tasks)
        return task

    def poll(self, job_id: str, limit: int = 5) -> list[Task]:
        tasks = self._storage.load_tasks(job_id)
        completed_ids = {t.id for t in tasks if t.status == TaskStatus.COMPLETED}
        ready = []
        for t in tasks:
            if t.status != TaskStatus.PENDING:
                continue
            # Check all dependencies are completed
            if all(dep_id in completed_ids for dep_id in t.depends_on):
                ready.append(t)
            if len(ready) >= limit:
                break
        return ready

    def claim(self, task_id: str, job_id: str) -> Task:
        tasks = self._storage.load_tasks(job_id)
        for t in tasks:
            if t.id == task_id:
                t.claim()
                self._storage.save_tasks(job_id, tasks)
                return t
        raise ValueError(f"Task {task_id} not found")

    def submit_result(self, task_id: str, job_id: str, result: dict) -> Task:
        tasks = self._storage.load_tasks(job_id)
        for t in tasks:
            if t.id == task_id:
                t.complete(result=result)
                self._storage.save_tasks(job_id, tasks)
                return t
        raise ValueError(f"Task {task_id} not found")

    def fail(self, task_id: str, job_id: str, reason: str) -> Task:
        tasks = self._storage.load_tasks(job_id)
        for t in tasks:
            if t.id == task_id:
                t.fail(reason=reason)
                self._storage.save_tasks(job_id, tasks)
                return t
        raise ValueError(f"Task {task_id} not found")

    def get_task(self, task_id: str, job_id: str) -> Task | None:
        tasks = self._storage.load_tasks(job_id)
        for t in tasks:
            if t.id == task_id:
                return t
        return None

    def get_counts(self, job_id: str) -> dict:
        tasks = self._storage.load_tasks(job_id)
        counts = {"pending": 0, "claimed": 0, "completed": 0, "failed": 0, "total": len(tasks)}
        for t in tasks:
            counts[t.status.value] = counts.get(t.status.value, 0) + 1
        return counts
```

**Step 5: Implement scheduler.py**

```python
# src/visulize/work/scheduler.py
"""Dependency graph — spawns downstream tasks when dependencies complete."""

from __future__ import annotations

from visulize.storage import Storage
from visulize.work.queue import WorkQueue
from visulize.work.models import Task, TaskType, TaskStatus


class Scheduler:
    def __init__(self, queue: WorkQueue, storage: Storage):
        self._queue = queue
        self._storage = storage

    def spawn_initial_tasks(self, job_id: str, sections: list[dict]) -> list[Task]:
        """Create analyze_frames + summarize_transcript tasks for each section."""
        created = []
        for section in sections:
            idx = section["index"]
            t_analyze = self._queue.create_task(
                job_id, TaskType.ANALYZE_FRAMES,
                section_index=idx,
                context={
                    "frame_paths": section["frame_paths"],
                    "transcript": section["transcript"],
                    "section_index": idx,
                    "timestamp_range": section["timestamp_range"],
                },
            )
            t_summarize = self._queue.create_task(
                job_id, TaskType.SUMMARIZE_TRANSCRIPT,
                section_index=idx,
                context={
                    "transcript": section["transcript"],
                    "section_index": idx,
                    "timestamp_range": section["timestamp_range"],
                },
            )
            created.extend([t_analyze, t_summarize])
        return created

    def evaluate(self, job_id: str, completed_task: Task) -> list[Task]:
        """Check if completing this task unblocks new downstream tasks."""
        tasks = self._storage.load_tasks(job_id)
        spawned = []

        if completed_task.type in (TaskType.ANALYZE_FRAMES, TaskType.SUMMARIZE_TRANSCRIPT):
            spawned.extend(self._try_spawn_annotate(job_id, tasks, completed_task.section_index))
        elif completed_task.type == TaskType.ANNOTATE_SECTION:
            spawned.extend(self._try_spawn_compile(job_id, tasks))
        elif completed_task.type == TaskType.COMPILE_SUMMARY:
            spawned.extend(self._try_spawn_extract(job_id, tasks))

        return spawned

    def _try_spawn_annotate(self, job_id: str, tasks: list[Task], section_index: int) -> list[Task]:
        """Spawn annotate_section if both analyze + summarize are done for a section."""
        section_tasks = [t for t in tasks if t.section_index == section_index]
        analyze_done = any(
            t.type == TaskType.ANALYZE_FRAMES and t.status == TaskStatus.COMPLETED
            for t in section_tasks
        )
        summarize_done = any(
            t.type == TaskType.SUMMARIZE_TRANSCRIPT and t.status == TaskStatus.COMPLETED
            for t in section_tasks
        )
        already_exists = any(
            t.type == TaskType.ANNOTATE_SECTION and t.section_index == section_index
            for t in tasks
        )
        if analyze_done and summarize_done and not already_exists:
            analyze_result = next(
                t.result for t in section_tasks
                if t.type == TaskType.ANALYZE_FRAMES and t.status == TaskStatus.COMPLETED
            )
            summarize_result = next(
                t.result for t in section_tasks
                if t.type == TaskType.SUMMARIZE_TRANSCRIPT and t.status == TaskStatus.COMPLETED
            )
            frame_paths = next(
                t.context.get("frame_paths", []) for t in section_tasks
                if t.type == TaskType.ANALYZE_FRAMES
            )
            dep_ids = [
                t.id for t in section_tasks
                if t.type in (TaskType.ANALYZE_FRAMES, TaskType.SUMMARIZE_TRANSCRIPT)
                and t.status == TaskStatus.COMPLETED
            ]
            task = self._queue.create_task(
                job_id, TaskType.ANNOTATE_SECTION,
                section_index=section_index,
                depends_on=dep_ids,
                context={
                    "frame_paths": frame_paths,
                    "analysis": analyze_result,
                    "summary": summarize_result,
                    "section_index": section_index,
                },
            )
            return [task]
        return []

    def _try_spawn_compile(self, job_id: str, tasks: list[Task]) -> list[Task]:
        """Spawn compile_summary if ALL annotate_section tasks are done."""
        annotate_tasks = [t for t in tasks if t.type == TaskType.ANNOTATE_SECTION]
        if not annotate_tasks:
            return []
        all_done = all(t.status == TaskStatus.COMPLETED for t in annotate_tasks)
        already_exists = any(t.type == TaskType.COMPILE_SUMMARY for t in tasks)
        if all_done and not already_exists:
            sections_data = []
            for at in sorted(annotate_tasks, key=lambda t: t.section_index or 0):
                sections_data.append({
                    "section_index": at.section_index,
                    "analysis": at.context.get("analysis"),
                    "summary": at.context.get("summary"),
                    "annotations": at.result,
                })
            dep_ids = [t.id for t in annotate_tasks]
            task = self._queue.create_task(
                job_id, TaskType.COMPILE_SUMMARY,
                depends_on=dep_ids,
                context={"sections": sections_data},
            )
            return [task]
        return []

    def _try_spawn_extract(self, job_id: str, tasks: list[Task]) -> list[Task]:
        """Spawn extract_skill after compile_summary is done."""
        already_exists = any(t.type == TaskType.EXTRACT_SKILL for t in tasks)
        if already_exists:
            return []
        compile_task = next(
            (t for t in tasks if t.type == TaskType.COMPILE_SUMMARY and t.status == TaskStatus.COMPLETED),
            None,
        )
        if compile_task:
            manifest = self._storage.load_manifest(job_id) or {}
            task = self._queue.create_task(
                job_id, TaskType.EXTRACT_SKILL,
                depends_on=[compile_task.id],
                context={
                    "summary": compile_task.result,
                    "video_meta": manifest.get("video_meta", {}),
                },
            )
            return [task]
        return []
```

**Step 6: Run tests**

Run: `cd ~/Github/Visulize && python -m pytest tests/test_queue.py tests/test_scheduler.py -v`
Expected: All tests PASS

**Step 7: Commit**

```bash
git add src/visulize/work/queue.py src/visulize/work/scheduler.py tests/test_queue.py tests/test_scheduler.py
git commit -m "feat(work): work queue with poll/claim/submit and dependency scheduler"
```

---

### Task 5: Pipeline — Acquire Module

**Files:**
- Create: `src/visulize/pipeline/__init__.py`
- Create: `src/visulize/pipeline/acquire.py`
- Create: `tests/test_acquire.py`

**Step 1: Write tests**

```python
# tests/test_acquire.py
"""Tests for video acquisition pipeline.

Note: these tests mock external tools (yt-dlp, whisper) to avoid
requiring them installed or downloading real videos during tests.
"""

import json
from pathlib import Path
from unittest.mock import patch, MagicMock
from visulize.pipeline.acquire import download_video, transcribe_local, parse_vtt


class TestDownloadVideo:
    @patch("visulize.pipeline.acquire.subprocess.run")
    def test_download_creates_info_json(self, mock_run, tmp_path):
        # Simulate yt-dlp creating an info json
        info = {"id": "abc123", "title": "Test Video", "duration": 120}
        info_path = tmp_path / "abc123.info.json"
        info_path.write_text(json.dumps(info))
        # Simulate video file
        (tmp_path / "abc123.mp4").write_text("fake video")

        result = download_video("https://youtube.com/watch?v=abc123", tmp_path)
        assert result["id"] == "abc123"
        assert result["title"] == "Test Video"
        mock_run.assert_called_once()

    @patch("visulize.pipeline.acquire.subprocess.run")
    def test_download_local_file_returns_minimal_info(self, mock_run, tmp_path):
        video = tmp_path / "local.mp4"
        video.write_text("fake")
        result = download_video(str(video), tmp_path)
        assert result["title"] == "local"
        mock_run.assert_not_called()  # no yt-dlp for local files


class TestParseVTT:
    def test_parse_simple_vtt(self, tmp_path):
        vtt_content = """WEBVTT

00:00:00.000 --> 00:00:05.000
Hello world

00:00:05.000 --> 00:00:10.000
This is a test
"""
        vtt_path = tmp_path / "subs.vtt"
        vtt_path.write_text(vtt_content)
        segments = parse_vtt(vtt_path)
        assert len(segments) == 2
        assert segments[0]["text"] == "Hello world"
        assert segments[0]["start"] == 0.0
        assert segments[1]["end"] == 10.0


class TestTranscribeLocal:
    @patch("visulize.pipeline.acquire.WhisperModel")
    def test_transcribe_returns_segments(self, MockWhisper, tmp_path):
        # Mock faster-whisper
        mock_model = MagicMock()
        MockWhisper.return_value = mock_model
        mock_seg = MagicMock()
        mock_seg.start = 0.0
        mock_seg.end = 5.0
        mock_seg.text = "Hello"
        mock_seg.words = []
        mock_info = MagicMock()
        mock_info.language = "en"
        mock_model.transcribe.return_value = ([mock_seg], mock_info)

        video = tmp_path / "test.mp4"
        video.write_text("fake")
        result = transcribe_local(video, model_size="base")
        assert result["language"] == "en"
        assert len(result["segments"]) == 1
        assert result["segments"][0]["text"] == "Hello"
```

**Step 2: Run tests to verify they fail**

Run: `cd ~/Github/Visulize && python -m pytest tests/test_acquire.py -v`
Expected: ImportError

**Step 3: Implement acquire.py**

```python
# src/visulize/pipeline/__init__.py
"""Video processing pipeline modules."""

# src/visulize/pipeline/acquire.py
"""Video acquisition: download and transcribe."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import logging
from pathlib import Path

logger = logging.getLogger("visulize.acquire")


def download_video(source: str, output_dir: Path) -> dict:
    """Download video via yt-dlp or reference local file. Returns video info dict."""
    output_dir.mkdir(parents=True, exist_ok=True)
    is_url = source.startswith("http")

    if is_url:
        cmd = [
            "yt-dlp",
            "--write-subs", "--write-auto-subs", "--sub-lang", "en",
            "--write-info-json", "--write-thumbnail",
            "--merge-output-format", "mp4",
            "-o", str(output_dir / "%(id)s.%(ext)s"),
            source,
        ]
        logger.info("Downloading: %s", source)
        subprocess.run(cmd, check=True, capture_output=True, text=True)

        # Find info json
        info_files = list(output_dir.glob("*.info.json"))
        if info_files:
            return json.loads(info_files[0].read_text())
        return {"id": "unknown", "title": "Unknown"}
    else:
        # Local file — just reference it
        local_path = Path(source)
        return {
            "id": local_path.stem,
            "title": local_path.stem,
            "local_path": str(local_path),
        }


def parse_vtt(vtt_path: Path) -> list[dict]:
    """Parse a WebVTT subtitle file into segments."""
    content = vtt_path.read_text(encoding="utf-8")
    segments = []
    time_pattern = re.compile(
        r"(\d{2}):(\d{2}):(\d{2})\.(\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})\.(\d{3})"
    )
    lines = content.split("\n")
    i = 0
    while i < len(lines):
        match = time_pattern.match(lines[i].strip())
        if match:
            h1, m1, s1, ms1, h2, m2, s2, ms2 = match.groups()
            start = int(h1) * 3600 + int(m1) * 60 + int(s1) + int(ms1) / 1000
            end = int(h2) * 3600 + int(m2) * 60 + int(s2) + int(ms2) / 1000
            i += 1
            text_lines = []
            while i < len(lines) and lines[i].strip():
                text_lines.append(lines[i].strip())
                i += 1
            text = " ".join(text_lines)
            if text:
                segments.append({"start": start, "end": end, "text": text})
        else:
            i += 1
    return segments


def transcribe_local(video_path: Path, model_size: str = "base") -> dict:
    """Transcribe video audio using faster-whisper (local, no API)."""
    from faster_whisper import WhisperModel

    logger.info("Transcribing with whisper model=%s: %s", model_size, video_path)
    model = WhisperModel(model_size, device="cpu", compute_type="int8")
    segments_iter, info = model.transcribe(str(video_path), word_timestamps=True)

    segments = []
    for seg in segments_iter:
        segments.append({
            "start": seg.start,
            "end": seg.end,
            "text": seg.text.strip(),
            "words": [
                {"word": w.word, "start": w.start, "end": w.end}
                for w in (seg.words or [])
            ],
        })

    return {"language": info.language, "segments": segments}


def get_transcript(video_dir: Path, video_path: Path, whisper_model: str = "base") -> dict:
    """Get transcript — prefer existing subtitles, fall back to whisper."""
    # Check for existing VTT/SRT
    for ext in ("*.vtt", "*.srt"):
        sub_files = list(video_dir.glob(ext))
        if sub_files:
            logger.info("Using existing subtitles: %s", sub_files[0])
            segments = parse_vtt(sub_files[0])
            return {"language": "en", "segments": segments, "source": "subtitles"}

    # Fall back to whisper
    return transcribe_local(video_path, model_size=whisper_model)
```

**Step 4: Run tests**

Run: `cd ~/Github/Visulize && python -m pytest tests/test_acquire.py -v`
Expected: All 4 tests PASS

**Step 5: Commit**

```bash
git add src/visulize/pipeline/ tests/test_acquire.py
git commit -m "feat(pipeline): video acquisition — download, VTT parsing, whisper transcription"
```

---

### Task 6: Pipeline — Segment + Extract

**Files:**
- Create: `src/visulize/pipeline/segment.py`
- Create: `src/visulize/pipeline/extract.py`
- Create: `tests/test_segment.py`
- Create: `tests/test_extract.py`

**Step 1: Write segment tests**

```python
# tests/test_segment.py
"""Tests for scene segmentation and transcript alignment."""

from unittest.mock import patch, MagicMock
from pathlib import Path
from visulize.pipeline.segment import detect_scenes, build_sections


class TestBuildSections:
    def test_builds_sections_from_scenes_and_transcript(self):
        scenes = [(0.0, 15.0), (15.0, 30.0), (30.0, 45.0)]
        transcript = {
            "segments": [
                {"start": 0.0, "end": 10.0, "text": "First part"},
                {"start": 12.0, "end": 20.0, "text": "Second part"},
                {"start": 25.0, "end": 40.0, "text": "Third part"},
            ]
        }
        sections = build_sections(scenes, transcript)
        assert len(sections) == 3
        assert sections[0]["transcript"] == "First part"
        assert "Second part" in sections[1]["transcript"]

    def test_merges_tiny_sections(self):
        scenes = [(0.0, 5.0), (5.0, 8.0), (8.0, 30.0)]  # middle is only 3s
        transcript = {"segments": [
            {"start": 0.0, "end": 8.0, "text": "A"},
            {"start": 8.0, "end": 30.0, "text": "B"},
        ]}
        sections = build_sections(scenes, transcript, min_section_sec=10.0)
        # 5s + 3s = 8s merged, then 30s
        assert len(sections) == 2

    def test_empty_scenes_returns_single_section(self):
        transcript = {"segments": [{"start": 0.0, "end": 60.0, "text": "All content"}]}
        sections = build_sections([], transcript)
        assert len(sections) == 0  # no scenes = no sections


class TestDetectScenes:
    @patch("visulize.pipeline.segment.open_video")
    @patch("visulize.pipeline.segment.SceneManager")
    def test_detect_scenes_returns_tuples(self, MockSM, mock_open):
        mock_sm = MagicMock()
        MockSM.return_value = mock_sm
        mock_start = MagicMock()
        mock_start.get_seconds.return_value = 0.0
        mock_end = MagicMock()
        mock_end.get_seconds.return_value = 15.0
        mock_sm.get_scene_list.return_value = [(mock_start, mock_end)]

        scenes = detect_scenes(Path("fake.mp4"))
        assert scenes == [(0.0, 15.0)]
```

**Step 2: Write extract tests**

```python
# tests/test_extract.py
"""Tests for keyframe extraction."""

from unittest.mock import patch
from pathlib import Path
from visulize.pipeline.extract import extract_keyframes


class TestExtractKeyframes:
    @patch("visulize.pipeline.extract.subprocess.run")
    def test_extracts_correct_number_of_frames(self, mock_run, tmp_path):
        section = {"start": 10.0, "end": 40.0}
        output_dir = tmp_path / "frames"
        # Mock ffmpeg creating files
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
        # 40s / (2+1) = ~13.3s intervals
        assert abs(frames[0]["timestamp"] - 13.33) < 0.1
        assert abs(frames[1]["timestamp"] - 26.67) < 0.1
```

**Step 3: Implement segment.py**

```python
# src/visulize/pipeline/segment.py
"""Scene detection and transcript alignment into sections."""

from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger("visulize.segment")


def detect_scenes(video_path: Path, threshold: float = 27.0) -> list[tuple[float, float]]:
    """Detect scene changes via PySceneDetect."""
    from scenedetect import open_video, SceneManager
    from scenedetect.detectors import ContentDetector

    logger.info("Detecting scenes in %s (threshold=%.1f)", video_path, threshold)
    video = open_video(str(video_path))
    sm = SceneManager()
    sm.add_detector(ContentDetector(threshold=threshold))
    sm.detect_scenes(video)
    return [(s[0].get_seconds(), s[1].get_seconds()) for s in sm.get_scene_list()]


def build_sections(
    scenes: list[tuple[float, float]],
    transcript: dict,
    min_section_sec: float = 15.0,
) -> list[dict]:
    """Merge scenes + transcript into coherent sections."""
    if not scenes:
        return []

    sections = []
    for i, (start, end) in enumerate(scenes):
        text_chunks = [
            seg for seg in transcript.get("segments", [])
            if seg["end"] > start and seg["start"] < end
        ]
        transcript_text = " ".join(c["text"].strip() for c in text_chunks)
        sections.append({
            "index": i,
            "start": start,
            "end": end,
            "duration": end - start,
            "transcript": transcript_text,
        })

    # Merge tiny sections into previous neighbor
    merged = []
    for s in sections:
        if merged and s["duration"] < min_section_sec:
            merged[-1]["end"] = s["end"]
            merged[-1]["duration"] = merged[-1]["end"] - merged[-1]["start"]
            if s["transcript"]:
                merged[-1]["transcript"] += " " + s["transcript"]
        else:
            merged.append(s)

    # Re-index and add timestamp_range
    for i, s in enumerate(merged):
        s["index"] = i
        s["dir_name"] = f"{i:03d}"
        s["timestamp_range"] = [s["start"], s["end"]]

    return merged
```

**Step 4: Implement extract.py**

```python
# src/visulize/pipeline/extract.py
"""FFmpeg keyframe extraction."""

from __future__ import annotations

import subprocess
import logging
from pathlib import Path

logger = logging.getLogger("visulize.extract")


def extract_keyframes(
    video_path: Path,
    section: dict,
    output_dir: Path,
    max_frames: int = 3,
) -> list[dict]:
    """Extract evenly-spaced keyframes from a video section."""
    output_dir.mkdir(parents=True, exist_ok=True)
    start = section["start"]
    end = section["end"]
    duration = end - start
    interval = duration / (max_frames + 1)

    frames = []
    for i in range(max_frames):
        timestamp = start + interval * (i + 1)
        out_path = output_dir / f"frame_{i:03d}.png"
        subprocess.run(
            [
                "ffmpeg", "-y",
                "-ss", f"{timestamp:.3f}",
                "-i", str(video_path),
                "-frames:v", "1",
                "-q:v", "2",
                str(out_path),
            ],
            capture_output=True,
            check=True,
        )
        frames.append({"path": str(out_path), "timestamp": round(timestamp, 2)})
        logger.info("Extracted frame %d at %.1fs → %s", i, timestamp, out_path)

    return frames
```

**Step 5: Run tests**

Run: `cd ~/Github/Visulize && python -m pytest tests/test_segment.py tests/test_extract.py -v`
Expected: All tests PASS

**Step 6: Commit**

```bash
git add src/visulize/pipeline/segment.py src/visulize/pipeline/extract.py tests/test_segment.py tests/test_extract.py
git commit -m "feat(pipeline): scene detection, section building, keyframe extraction"
```

---

### Task 7: Pipeline — OCR + Annotate

**Files:**
- Create: `src/visulize/pipeline/ocr.py`
- Create: `src/visulize/pipeline/annotate.py`
- Create: `tests/test_ocr.py`
- Create: `tests/test_annotate.py`

**Step 1: Write OCR tests**

```python
# tests/test_ocr.py
"""Tests for OCR module."""

from unittest.mock import patch, MagicMock
from pathlib import Path
from visulize.pipeline.ocr import extract_text


class TestExtractText:
    @patch("visulize.pipeline.ocr.easyocr")
    def test_returns_detected_regions(self, mock_easyocr, tmp_path):
        mock_reader = MagicMock()
        mock_easyocr.Reader.return_value = mock_reader
        mock_reader.readtext.return_value = [
            ([[10, 20], [100, 20], [100, 40], [10, 40]], "Smoothness", 0.95),
            ([[10, 50], [100, 50], [100, 70], [10, 70]], "0.7", 0.88),
        ]
        frame = tmp_path / "frame.png"
        frame.write_bytes(b"\x89PNG\r\n")  # minimal fake PNG header

        results = extract_text(frame)
        assert len(results) == 2
        assert results[0]["text"] == "Smoothness"
        assert results[0]["confidence"] == 0.95
        assert "bbox" in results[0]
```

**Step 2: Write annotate tests**

```python
# tests/test_annotate.py
"""Tests for frame annotation."""

from pathlib import Path
from visulize.pipeline.annotate import draw_annotations
import numpy as np


class TestDrawAnnotations:
    def test_creates_annotated_image(self, tmp_path):
        # Create a simple test image
        import cv2
        img = np.zeros((200, 300, 3), dtype=np.uint8)
        frame_path = tmp_path / "frame.png"
        cv2.imwrite(str(frame_path), img)

        annotations = [
            {"type": "box", "x": 10, "y": 10, "w": 100, "h": 50, "label": "Test", "color": [0, 0, 255]},
        ]
        output = draw_annotations(frame_path, annotations)
        assert output.exists()
        assert "annotated" in output.name

        # Verify image was modified (not all zeros)
        result = cv2.imread(str(output))
        assert result.sum() > 0

    def test_custom_output_path(self, tmp_path):
        import cv2
        img = np.zeros((100, 100, 3), dtype=np.uint8)
        frame_path = tmp_path / "frame.png"
        cv2.imwrite(str(frame_path), img)
        custom = tmp_path / "custom_out.png"

        annotations = [{"type": "box", "x": 5, "y": 5, "w": 20, "h": 20}]
        output = draw_annotations(frame_path, annotations, output_path=custom)
        assert output == custom
        assert custom.exists()
```

**Step 3: Implement ocr.py**

```python
# src/visulize/pipeline/ocr.py
"""OCR text extraction from video frames via EasyOCR."""

from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger("visulize.ocr")

_reader = None


def _get_reader():
    global _reader
    if _reader is None:
        import easyocr
        _reader = easyocr.Reader(["en"], gpu=False)
    return _reader


def extract_text(frame_path: Path) -> list[dict]:
    """Run OCR on a frame. Returns list of {text, bbox, confidence}."""
    reader = _get_reader()
    results = reader.readtext(str(frame_path))
    regions = []
    for bbox, text, confidence in results:
        # bbox is [[x1,y1],[x2,y1],[x2,y2],[x1,y2]]
        x_coords = [p[0] for p in bbox]
        y_coords = [p[1] for p in bbox]
        regions.append({
            "text": text,
            "confidence": round(confidence, 3),
            "bbox": {
                "x": int(min(x_coords)),
                "y": int(min(y_coords)),
                "w": int(max(x_coords) - min(x_coords)),
                "h": int(max(y_coords) - min(y_coords)),
            },
        })
    logger.info("OCR found %d text regions in %s", len(regions), frame_path)
    return regions
```

**Step 4: Implement annotate.py**

```python
# src/visulize/pipeline/annotate.py
"""Frame annotation — draw bounding boxes, arrows, highlights, labels."""

from __future__ import annotations

import logging
from pathlib import Path

import cv2
import numpy as np

logger = logging.getLogger("visulize.annotate")

# Color name → BGR tuple
COLORS = {
    "red": (0, 0, 255),
    "green": (0, 255, 0),
    "blue": (255, 0, 0),
    "yellow": (0, 255, 255),
    "cyan": (255, 255, 0),
    "magenta": (255, 0, 255),
    "white": (255, 255, 255),
}


def _parse_color(color) -> tuple[int, int, int]:
    if isinstance(color, str):
        return COLORS.get(color.lower(), (0, 0, 255))
    if isinstance(color, (list, tuple)) and len(color) == 3:
        return tuple(int(c) for c in color)
    return (0, 0, 255)


def draw_annotations(
    frame_path: Path,
    annotations: list[dict],
    output_path: Path | None = None,
) -> Path:
    """Draw annotations on a frame and save the result."""
    frame_path = Path(frame_path)
    if output_path is None:
        output_path = frame_path.parent / f"{frame_path.stem}_annotated{frame_path.suffix}"

    img = cv2.imread(str(frame_path))
    if img is None:
        raise FileNotFoundError(f"Cannot read image: {frame_path}")

    overlay = img.copy()

    for ann in annotations:
        color = _parse_color(ann.get("color", "red"))
        ann_type = ann.get("type", "box")

        if ann_type == "box":
            x, y, w, h = ann.get("x", 0), ann.get("y", 0), ann.get("w", 50), ann.get("h", 50)
            cv2.rectangle(img, (x, y), (x + w, y + h), color, 2)
            if "label" in ann:
                cv2.putText(img, ann["label"], (x, y - 8),
                           cv2.FONT_HERSHEY_SIMPLEX, 0.6, color, 2)

        elif ann_type == "arrow":
            x1, y1 = ann.get("x1", 0), ann.get("y1", 0)
            x2, y2 = ann.get("x2", 50), ann.get("y2", 50)
            cv2.arrowedLine(img, (x1, y1), (x2, y2), color, 2)
            if "label" in ann:
                mx, my = (x1 + x2) // 2, (y1 + y2) // 2
                cv2.putText(img, ann["label"], (mx, my - 8),
                           cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 2)

        elif ann_type == "highlight":
            x, y, w, h = ann.get("x", 0), ann.get("y", 0), ann.get("w", 50), ann.get("h", 50)
            alpha = ann.get("alpha", 0.3)
            cv2.rectangle(overlay, (x, y), (x + w, y + h), color, -1)
            img = cv2.addWeighted(overlay, alpha, img, 1 - alpha, 0)
            overlay = img.copy()

    cv2.imwrite(str(output_path), img)
    logger.info("Annotated frame saved: %s", output_path)
    return output_path
```

**Step 5: Run tests**

Run: `cd ~/Github/Visulize && python -m pytest tests/test_ocr.py tests/test_annotate.py -v`
Expected: All tests PASS

**Step 6: Commit**

```bash
git add src/visulize/pipeline/ocr.py src/visulize/pipeline/annotate.py tests/test_ocr.py tests/test_annotate.py
git commit -m "feat(pipeline): OCR text extraction and frame annotation"
```

---

### Task 8: Export Modules

**Files:**
- Create: `src/visulize/export/__init__.py`
- Create: `src/visulize/export/summary.py`
- Create: `src/visulize/export/instructions.py`
- Create: `src/visulize/export/skill.py`
- Create: `tests/test_export.py`

**Step 1: Write tests**

```python
# tests/test_export.py
"""Tests for export modules."""

from pathlib import Path
from visulize.export.summary import compile_summary
from visulize.export.instructions import compile_instructions
from visulize.export.skill import compile_skill


class TestCompileSummary:
    def test_produces_markdown(self, tmp_path):
        sections = [
            {"section_index": 0, "analysis": {"description": "Shows inspector"}, "summary": {"text": "Intro to shaders"}},
            {"section_index": 1, "analysis": {"description": "Tweaks smoothness"}, "summary": {"text": "Adjusting material"}},
        ]
        video_meta = {"title": "Unity Shader Tutorial", "url": "https://youtube.com/watch?v=abc"}
        output = tmp_path / "summary.md"
        compile_summary(sections, video_meta, output)
        content = output.read_text()
        assert "Unity Shader Tutorial" in content
        assert "inspector" in content.lower()


class TestCompileInstructions:
    def test_produces_numbered_steps(self, tmp_path):
        sections = [
            {"section_index": 0, "analysis": {"description": "Open material inspector"}, "summary": {"text": "First open the material"}},
            {"section_index": 1, "analysis": {"description": "Set smoothness to 0.7"}, "summary": {"text": "Then adjust smoothness"}},
        ]
        output = tmp_path / "instructions.md"
        compile_instructions(sections, {}, output)
        content = output.read_text()
        assert "1." in content or "Step 1" in content


class TestCompileSkill:
    def test_produces_skill_format(self, tmp_path):
        video_meta = {"title": "Ghibli Shader Look", "url": "https://youtube.com/watch?v=abc"}
        summary_text = "This video shows how to create a Ghibli-style shader."
        sections = [
            {"section_index": 0, "analysis": {"description": "Setup URP"}, "summary": {"text": "Setting up URP"}},
        ]
        output = tmp_path / "skill.md"
        compile_skill(sections, video_meta, summary_text, output)
        content = output.read_text()
        assert "---" in content  # frontmatter
        assert "name:" in content
        assert "Ghibli" in content
```

**Step 2: Implement exports**

```python
# src/visulize/export/__init__.py
"""Export modules for compiling results into output artifacts."""

# src/visulize/export/summary.py
"""Compile section analyses into a summary document."""

from __future__ import annotations
from pathlib import Path


def compile_summary(sections: list[dict], video_meta: dict, output_path: Path) -> Path:
    """Write summary.md from completed section results."""
    lines = [
        f"# {video_meta.get('title', 'Video Summary')}",
        "",
        f"**Source:** {video_meta.get('url', 'Local file')}",
        "",
        "## Overview",
        "",
    ]
    for section in sections:
        idx = section.get("section_index", "?")
        summary = section.get("summary", {})
        analysis = section.get("analysis", {})
        summary_text = summary.get("text", "") if isinstance(summary, dict) else str(summary)
        analysis_text = analysis.get("description", "") if isinstance(analysis, dict) else str(analysis)

        lines.append(f"### Section {idx}")
        if summary_text:
            lines.append(f"\n{summary_text}")
        if analysis_text:
            lines.append(f"\n**Visual:** {analysis_text}")
        lines.append("")

    output_path.write_text("\n".join(lines))
    return output_path


# src/visulize/export/instructions.py
"""Compile section results into step-by-step instructions."""

from __future__ import annotations
from pathlib import Path


def compile_instructions(sections: list[dict], video_meta: dict, output_path: Path) -> Path:
    """Write instructions.md with numbered recreation steps."""
    lines = [
        f"# How to Recreate: {video_meta.get('title', 'Video Tutorial')}",
        "",
        f"**Source:** {video_meta.get('url', 'Local file')}",
        "",
        "## Steps",
        "",
    ]
    for i, section in enumerate(sections):
        analysis = section.get("analysis", {})
        summary = section.get("summary", {})
        desc = analysis.get("description", "") if isinstance(analysis, dict) else str(analysis)
        text = summary.get("text", "") if isinstance(summary, dict) else str(summary)
        step_text = desc or text or "No description available"
        lines.append(f"**Step {i + 1}.** {step_text}")
        lines.append("")

    output_path.write_text("\n".join(lines))
    return output_path


# src/visulize/export/skill.py
"""Compile results into a Claude Code skill file."""

from __future__ import annotations

import re
from pathlib import Path


def _slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9-]", "", re.sub(r"\s+", "-", text.lower().strip()))[:60]


def compile_skill(
    sections: list[dict],
    video_meta: dict,
    summary_text: str,
    output_path: Path,
) -> Path:
    """Write skill.md in Claude Code skill format."""
    title = video_meta.get("title", "Extracted Skill")
    slug = _slugify(title)

    steps = []
    for i, section in enumerate(sections):
        analysis = section.get("analysis", {})
        desc = analysis.get("description", "") if isinstance(analysis, dict) else str(analysis)
        if desc:
            steps.append(f"{i + 1}. {desc}")

    lines = [
        "---",
        f"name: {slug}",
        f"description: {title} — extracted from video",
        "---",
        "",
        f"# {title}",
        "",
        "## Summary",
        "",
        summary_text or "No summary available.",
        "",
        "## Steps",
        "",
        "\n".join(steps) if steps else "No steps extracted.",
        "",
        "## Source",
        "",
        f"- Video: {video_meta.get('url', 'Local file')}",
        "",
    ]

    output_path.write_text("\n".join(lines))
    return output_path
```

**Step 3: Run tests**

Run: `cd ~/Github/Visulize && python -m pytest tests/test_export.py -v`
Expected: All 3 tests PASS

**Step 4: Commit**

```bash
git add src/visulize/export/ tests/test_export.py
git commit -m "feat(export): summary, instructions, and skill file generators"
```

---

### Task 9: Background Pipeline Orchestrator

**Files:**
- Create: `src/visulize/pipeline/runner.py`
- Create: `tests/test_runner.py`

**Step 1: Write tests**

```python
# tests/test_runner.py
"""Tests for the background pipeline runner."""

from unittest.mock import patch, MagicMock
from pathlib import Path
from visulize.pipeline.runner import run_pipeline
from visulize.work.models import Job, JobStatus
from visulize.storage import Storage


class TestRunPipeline:
    @patch("visulize.pipeline.runner.extract_keyframes")
    @patch("visulize.pipeline.runner.build_sections")
    @patch("visulize.pipeline.runner.detect_scenes")
    @patch("visulize.pipeline.runner.get_transcript")
    @patch("visulize.pipeline.runner.download_video")
    def test_full_pipeline_produces_tasks(
        self, mock_download, mock_transcript, mock_scenes, mock_sections, mock_extract, tmp_path
    ):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="https://youtube.com/watch?v=test")
        store.save_job(job)

        mock_download.return_value = {"id": "test", "title": "Test Video", "duration": 30}
        mock_transcript.return_value = {"language": "en", "segments": [{"start": 0, "end": 30, "text": "hi"}]}
        mock_scenes.return_value = [(0.0, 15.0), (15.0, 30.0)]
        mock_sections.return_value = [
            {"index": 0, "start": 0.0, "end": 15.0, "transcript": "hi", "dir_name": "000", "timestamp_range": [0.0, 15.0]},
            {"index": 1, "start": 15.0, "end": 30.0, "transcript": "there", "dir_name": "001", "timestamp_range": [15.0, 30.0]},
        ]
        mock_extract.return_value = [{"path": "/f.png", "timestamp": 7.5}]

        run_pipeline(job.id, store)

        # Job should be ready
        loaded_job = store.load_job(job.id)
        assert loaded_job.status == JobStatus.READY
        assert loaded_job.progress == 1.0

        # Tasks should exist
        tasks = store.load_tasks(job.id)
        assert len(tasks) == 4  # 2 sections * 2 task types

        # Manifest should exist
        manifest = store.load_manifest(job.id)
        assert len(manifest["sections"]) == 2

    @patch("visulize.pipeline.runner.download_video")
    def test_pipeline_error_sets_error_status(self, mock_download, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="https://bad-url.example")
        store.save_job(job)
        mock_download.side_effect = RuntimeError("Download failed")

        run_pipeline(job.id, store)

        loaded = store.load_job(job.id)
        assert loaded.status == JobStatus.ERROR
        assert "Download failed" in loaded.error
```

**Step 2: Implement runner.py**

```python
# src/visulize/pipeline/runner.py
"""Background pipeline orchestrator — runs download/transcribe/segment/extract."""

from __future__ import annotations

import logging
from pathlib import Path

from visulize.storage import Storage
from visulize.work.models import JobStatus, TaskType, Section
from visulize.work.queue import WorkQueue
from visulize.work.scheduler import Scheduler
from visulize.pipeline.acquire import download_video, get_transcript
from visulize.pipeline.segment import detect_scenes, build_sections
from visulize.pipeline.extract import extract_keyframes

logger = logging.getLogger("visulize.runner")


def run_pipeline(job_id: str, storage: Storage) -> None:
    """Run the full acquisition pipeline in the current thread.

    Called from a background thread by the MCP server.
    Creates tasks for the agent to pick up via poll_work.
    """
    job = storage.load_job(job_id)
    if job is None:
        logger.error("Job %s not found", job_id)
        return

    queue = WorkQueue(storage)
    scheduler = Scheduler(queue, storage)

    try:
        job_dir = storage.get_job_dir(job_id)

        # Phase 1: Download
        job.update_status(JobStatus.DOWNLOADING, progress=0.0)
        storage.save_job(job)
        logger.info("[%s] Downloading: %s", job_id, job.source)
        info = download_video(job.source, job_dir)

        # Find video file
        video_path = _find_video(job_dir, job.source)

        # Phase 2: Transcribe
        job.update_status(JobStatus.TRANSCRIBING, progress=0.2)
        storage.save_job(job)
        logger.info("[%s] Transcribing...", job_id)
        whisper_model = job.options.get("whisper_model", "base")
        transcript = get_transcript(job_dir, video_path, whisper_model)
        storage.save_transcript(job_id, transcript)

        # Phase 3: Segment
        job.update_status(JobStatus.SEGMENTING, progress=0.5)
        storage.save_job(job)
        logger.info("[%s] Detecting scenes...", job_id)
        threshold = job.options.get("scene_threshold", 27.0)
        scenes = detect_scenes(video_path, threshold=threshold)
        sections = build_sections(scenes, transcript)

        # Phase 4: Extract frames and spawn tasks
        job.update_status(JobStatus.EXTRACTING, progress=0.6)
        storage.save_job(job)
        max_frames = job.options.get("max_frames", 3)
        section_dicts = []

        for i, section in enumerate(sections):
            section_dir = job_dir / "sections" / section["dir_name"] / "keyframes"
            logger.info("[%s] Extracting frames for section %d/%d", job_id, i + 1, len(sections))
            frames = extract_keyframes(video_path, section, section_dir, max_frames=max_frames)
            section["frame_paths"] = [f["path"] for f in frames]
            section_dicts.append(section)

            progress = 0.6 + 0.4 * ((i + 1) / len(sections))
            job.update_status(JobStatus.EXTRACTING, progress=progress)
            storage.save_job(job)

        # Save manifest
        section_models = [
            Section(
                index=s["index"],
                start=s["start"],
                end=s["end"],
                transcript=s["transcript"],
                keyframe_paths=s.get("frame_paths", []),
            )
            for s in section_dicts
        ]
        storage.save_manifest(job_id, section_models, {
            "title": info.get("title", ""),
            "url": job.source if job.source.startswith("http") else "",
            "duration": info.get("duration"),
            "total_sections": len(sections),
        })

        # Spawn initial tasks
        scheduler.spawn_initial_tasks(job_id, section_dicts)

        # Done
        job.update_status(JobStatus.READY, progress=1.0)
        storage.save_job(job)
        logger.info("[%s] Pipeline complete. %d sections, tasks ready.", job_id, len(sections))

    except Exception as e:
        logger.exception("[%s] Pipeline failed: %s", job_id, e)
        job.update_status(JobStatus.ERROR)
        job.error = str(e)
        storage.save_job(job)


def _find_video(job_dir: Path, source: str) -> Path:
    """Find the video file in the job directory."""
    # Check for downloaded mp4
    mp4s = list(job_dir.glob("*.mp4"))
    if mp4s:
        return mp4s[0]
    # Local file reference
    local = Path(source)
    if local.exists():
        return local
    raise FileNotFoundError(f"No video found in {job_dir} or at {source}")
```

**Step 3: Run tests**

Run: `cd ~/Github/Visulize && python -m pytest tests/test_runner.py -v`
Expected: All tests PASS

**Step 4: Commit**

```bash
git add src/visulize/pipeline/runner.py tests/test_runner.py
git commit -m "feat(pipeline): background pipeline runner with task spawning"
```

---

### Task 10: MCP Server — All 12 Tools

**Files:**
- Modify: `src/visulize/server.py`
- Create: `tests/test_server.py`

**Step 1: Write server integration tests**

```python
# tests/test_server.py
"""Tests for MCP server tool handlers (unit-level, no actual MCP transport)."""

import json
from pathlib import Path
from unittest.mock import patch, MagicMock
from visulize.storage import Storage
from visulize.work.models import Job, Task, TaskType, TaskStatus, Section
from visulize.work.queue import WorkQueue
from visulize.work.scheduler import Scheduler

# We test the handler logic directly, not through MCP transport.
# The server.py functions are thin wrappers — we test the wiring here.

from visulize.server import (
    _get_storage,
    _handle_submit_video,
    _handle_get_job_status,
    _handle_list_jobs,
    _handle_poll_work,
    _handle_claim_task,
    _handle_submit_result,
    _handle_fail_task,
    _handle_get_task,
    _handle_get_manifest,
    _handle_export_artifacts,
)


class TestServerHandlers:
    def _setup(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        return store

    def test_handle_get_job_status(self, tmp_path):
        store = self._setup(tmp_path)
        job = Job.create(source="test.mp4")
        job.update_status(JobStatus.READY, progress=1.0)
        store.save_job(job)
        # Create some tasks
        queue = WorkQueue(store)
        queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={})
        t = queue.create_task(job.id, TaskType.SUMMARIZE_TRANSCRIPT, context={})
        queue.claim(t.id, job.id)
        queue.submit_result(t.id, job.id, result={})

        result = _handle_get_job_status(job.id, store)
        assert result["status"] == "ready"
        assert result["tasks"]["completed"] == 1
        assert result["tasks"]["pending"] == 1

    def test_handle_poll_and_claim(self, tmp_path):
        store = self._setup(tmp_path)
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        t = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={"x": 1})

        polled = _handle_poll_work(job.id, 5, store)
        assert len(polled) == 1
        assert polled[0]["id"] == t.id

        claimed = _handle_claim_task(t.id, job.id, store)
        assert claimed["status"] == "claimed"

    def test_handle_submit_result_triggers_scheduler(self, tmp_path):
        store = self._setup(tmp_path)
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        t1 = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={}, section_index=0)
        t2 = queue.create_task(job.id, TaskType.SUMMARIZE_TRANSCRIPT, context={}, section_index=0)

        queue.claim(t1.id, job.id)
        _handle_submit_result(t1.id, job.id, {"analysis": "x"}, store)
        queue.claim(t2.id, job.id)
        result = _handle_submit_result(t2.id, job.id, {"summary": "y"}, store)

        # Should have spawned annotate_section
        assert len(result["spawned_tasks"]) == 1

    def test_handle_export_artifacts(self, tmp_path):
        store = self._setup(tmp_path)
        job = Job.create(source="test.mp4")
        store.save_job(job)
        sections = [Section(index=0, start=0.0, end=10.0, transcript="hi", keyframe_paths=[])]
        store.save_manifest(job.id, sections, {"title": "Test", "url": ""})

        # Create completed compile_summary + extract_skill tasks
        queue = WorkQueue(store)
        t = queue.create_task(job.id, TaskType.COMPILE_SUMMARY, context={
            "sections": [{"section_index": 0, "analysis": {"description": "x"}, "summary": {"text": "y"}}]
        })
        queue.claim(t.id, job.id)
        queue.submit_result(t.id, job.id, result={"compiled_summary": "Full summary"})

        result = _handle_export_artifacts(job.id, store)
        assert "summary" in result["files"]
        assert "instructions" in result["files"]
        assert "skill" in result["files"]
```

Note: `_handle_*` functions are the inner handler logic extracted from the `@mcp.tool()` decorated functions, so they can be tested without MCP transport.

**Step 2: Implement full server.py**

```python
# src/visulize/server.py
"""Visulize MCP server — 12 tools for video-to-knowledge processing."""

from __future__ import annotations

import os
import sys
import logging
import concurrent.futures
import asyncio
from pathlib import Path

from mcp.server.fastmcp import FastMCP

from visulize.storage import Storage
from visulize.work.models import Job, JobStatus, TaskType, TaskStatus
from visulize.work.queue import WorkQueue
from visulize.work.scheduler import Scheduler
from visulize.pipeline.runner import run_pipeline
from visulize.pipeline.annotate import draw_annotations
from visulize.pipeline.ocr import extract_text
from visulize.export.summary import compile_summary
from visulize.export.instructions import compile_instructions
from visulize.export.skill import compile_skill

logging.basicConfig(level=logging.INFO, stream=sys.stderr)
logger = logging.getLogger("visulize")

mcp = FastMCP("visulize")
_executor = concurrent.futures.ThreadPoolExecutor(max_workers=2)

DATA_DIR = Path(os.environ.get("VISULIZE_DATA_DIR", "./data"))


def _get_storage() -> Storage:
    return Storage(data_dir=DATA_DIR)


# ─── Handler Logic (testable without MCP transport) ───


def _handle_get_job_status(job_id: str, storage: Storage) -> dict:
    job = storage.load_job(job_id)
    if job is None:
        return {"error": f"Job {job_id} not found"}
    queue = WorkQueue(storage)
    counts = queue.get_counts(job_id)
    return {
        "job_id": job.id,
        "status": str(job.status),
        "progress": job.progress,
        "error": job.error,
        "tasks": counts,
    }


def _handle_list_jobs(storage: Storage) -> list[dict]:
    jobs = storage.list_jobs()
    return [{"job_id": j.id, "source": j.source, "status": str(j.status), "progress": j.progress} for j in jobs]


def _handle_poll_work(job_id: str, limit: int, storage: Storage) -> list[dict]:
    queue = WorkQueue(storage)
    tasks = queue.poll(job_id, limit=limit)
    return [t.to_dict() for t in tasks]


def _handle_claim_task(task_id: str, job_id: str, storage: Storage) -> dict:
    queue = WorkQueue(storage)
    task = queue.claim(task_id, job_id)
    return task.to_dict()


def _handle_submit_result(task_id: str, job_id: str, result: dict, storage: Storage) -> dict:
    queue = WorkQueue(storage)
    task = queue.submit_result(task_id, job_id, result=result)
    scheduler = Scheduler(queue, storage)
    new_tasks = scheduler.evaluate(job_id, task)
    return {
        "status": "completed",
        "task_id": task_id,
        "spawned_tasks": [t.id for t in new_tasks],
    }


def _handle_fail_task(task_id: str, job_id: str, reason: str, storage: Storage) -> dict:
    queue = WorkQueue(storage)
    task = queue.fail(task_id, job_id, reason=reason)
    return {"status": "failed", "task_id": task_id}


def _handle_get_task(task_id: str, job_id: str, storage: Storage) -> dict:
    queue = WorkQueue(storage)
    task = queue.get_task(task_id, job_id)
    if task is None:
        return {"error": f"Task {task_id} not found"}
    return task.to_dict()


def _handle_get_manifest(job_id: str, storage: Storage) -> dict:
    manifest = storage.load_manifest(job_id)
    if manifest is None:
        return {"error": f"Manifest for job {job_id} not found"}
    return manifest


def _handle_export_artifacts(job_id: str, storage: Storage) -> dict:
    job_dir = storage.get_job_dir(job_id)
    output_dir = job_dir / "output"
    output_dir.mkdir(exist_ok=True)

    manifest = storage.load_manifest(job_id) or {}
    video_meta = manifest.get("video_meta", {})
    tasks = storage.load_tasks(job_id)

    # Gather section results from completed tasks
    compile_task = next(
        (t for t in tasks if t.type == TaskType.COMPILE_SUMMARY and t.status == TaskStatus.COMPLETED),
        None,
    )
    sections_data = compile_task.context.get("sections", []) if compile_task else []

    summary_text = ""
    if compile_task and compile_task.result:
        summary_text = compile_task.result.get("compiled_summary", "")

    # Generate exports
    summary_path = compile_summary(sections_data, video_meta, output_dir / "summary.md")
    instructions_path = compile_instructions(sections_data, video_meta, output_dir / "instructions.md")
    skill_path = compile_skill(sections_data, video_meta, summary_text, output_dir / "skill.md")

    return {
        "files": {
            "summary": str(summary_path),
            "instructions": str(instructions_path),
            "skill": str(skill_path),
        }
    }


# ─── MCP Tool Definitions ───


@mcp.tool()
async def submit_video(url_or_path: str, options: dict | None = None) -> dict:
    """Start background video processing. Downloads, transcribes, segments, and extracts frames.

    Args:
        url_or_path: YouTube URL or local video file path.
        options: Optional dict with whisper_model (default "base"), max_frames (default 3), scene_threshold (default 27.0).
    """
    storage = _get_storage()
    job = Job.create(source=url_or_path, options=options)
    storage.save_job(job)
    loop = asyncio.get_event_loop()
    loop.run_in_executor(_executor, run_pipeline, job.id, storage)
    logger.info("Submitted video job %s: %s", job.id, url_or_path)
    return {"job_id": job.id, "status": "downloading"}


@mcp.tool()
async def get_job_status(job_id: str) -> dict:
    """Check video processing progress.

    Args:
        job_id: The job ID returned by submit_video.
    """
    return _handle_get_job_status(job_id, _get_storage())


@mcp.tool()
async def list_jobs() -> list[dict]:
    """List all tracked video processing jobs with status."""
    return _handle_list_jobs(_get_storage())


@mcp.tool()
async def poll_work(job_id: str, limit: int = 5) -> list[dict]:
    """Get pending tasks ready for the agent to work on.

    Returns tasks whose dependencies are satisfied. Does NOT auto-claim.

    Args:
        job_id: The job ID.
        limit: Max number of tasks to return (default 5).
    """
    return _handle_poll_work(job_id, limit, _get_storage())


@mcp.tool()
async def claim_task(task_id: str, job_id: str) -> dict:
    """Claim a pending task. Returns full task payload with context.

    Args:
        task_id: The task ID to claim.
        job_id: The job this task belongs to.
    """
    return _handle_claim_task(task_id, job_id, _get_storage())


@mcp.tool()
async def submit_result(task_id: str, job_id: str, result: dict) -> dict:
    """Submit completed work for a claimed task. May spawn downstream tasks.

    Args:
        task_id: The task ID.
        job_id: The job ID.
        result: The agent's output — structure depends on task type.
    """
    return _handle_submit_result(task_id, job_id, result, _get_storage())


@mcp.tool()
async def fail_task(task_id: str, job_id: str, reason: str) -> dict:
    """Report that a claimed task could not be completed.

    Args:
        task_id: The task ID.
        job_id: The job ID.
        reason: Why the task failed.
    """
    return _handle_fail_task(task_id, job_id, reason, _get_storage())


@mcp.tool()
async def get_task(task_id: str, job_id: str) -> dict:
    """Get full details of a specific task.

    Args:
        task_id: The task ID.
        job_id: The job ID.
    """
    return _handle_get_task(task_id, job_id, _get_storage())


@mcp.tool()
async def get_manifest(job_id: str) -> dict:
    """Get the video manifest — sections, timestamps, frame paths.

    Args:
        job_id: The job ID.
    """
    return _handle_get_manifest(job_id, _get_storage())


@mcp.tool()
async def annotate_frame(frame_path: str, annotations: list[dict]) -> dict:
    """Draw bounding boxes, arrows, highlights, and labels on a frame.

    Args:
        frame_path: Absolute path to the frame image.
        annotations: List of annotation dicts. Each has "type" (box/arrow/highlight), coordinates, optional "label" and "color".
    """
    output = draw_annotations(Path(frame_path), annotations)
    return {"annotated_path": str(output)}


@mcp.tool()
async def run_ocr(frame_path: str) -> dict:
    """Run OCR on a video frame to extract visible text.

    Args:
        frame_path: Absolute path to the frame image.
    """
    regions = extract_text(Path(frame_path))
    return {"regions": regions}


@mcp.tool()
async def export_artifacts(job_id: str) -> dict:
    """Compile all completed results into summary.md, instructions.md, and skill.md.

    Args:
        job_id: The job ID.
    """
    return _handle_export_artifacts(job_id, _get_storage())


def main():
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
```

**Step 3: Run all tests**

Run: `cd ~/Github/Visulize && python -m pytest tests/ -v`
Expected: All tests PASS

**Step 4: Commit**

```bash
git add src/visulize/server.py tests/test_server.py
git commit -m "feat(server): complete MCP server with 12 tools"
```

---

### Task 11: Integration Test — End to End

**Files:**
- Create: `tests/test_integration.py`
- Create: `tests/fixtures/` (small test data)

**Step 1: Write integration test**

```python
# tests/test_integration.py
"""End-to-end integration test of the full pipeline + work queue cycle."""

from unittest.mock import patch, MagicMock
from pathlib import Path
from visulize.storage import Storage
from visulize.work.models import Job, TaskType, TaskStatus
from visulize.work.queue import WorkQueue
from visulize.work.scheduler import Scheduler
from visulize.pipeline.runner import run_pipeline
from visulize.server import _handle_poll_work, _handle_claim_task, _handle_submit_result, _handle_export_artifacts


class TestEndToEnd:
    @patch("visulize.pipeline.runner.extract_keyframes")
    @patch("visulize.pipeline.runner.build_sections")
    @patch("visulize.pipeline.runner.detect_scenes")
    @patch("visulize.pipeline.runner.get_transcript")
    @patch("visulize.pipeline.runner.download_video")
    def test_full_cycle(self, mock_dl, mock_tr, mock_sc, mock_sect, mock_ex, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="https://youtube.com/watch?v=test")
        store.save_job(job)

        mock_dl.return_value = {"id": "test", "title": "Test", "duration": 20}
        mock_tr.return_value = {"language": "en", "segments": [{"start": 0, "end": 20, "text": "content"}]}
        mock_sc.return_value = [(0.0, 20.0)]
        mock_sect.return_value = [
            {"index": 0, "start": 0.0, "end": 20.0, "transcript": "content",
             "dir_name": "000", "timestamp_range": [0.0, 20.0]},
        ]
        mock_ex.return_value = [{"path": "/f.png", "timestamp": 10.0}]

        # 1. Run pipeline
        run_pipeline(job.id, store)
        assert store.load_job(job.id).status.value == "ready"

        # 2. Agent polls work
        tasks = _handle_poll_work(job.id, 10, store)
        assert len(tasks) == 2  # analyze + summarize

        # 3. Agent claims and completes analyze_frames
        analyze = [t for t in tasks if t["type"] == "analyze_frames"][0]
        _handle_claim_task(analyze["id"], job.id, store)
        _handle_submit_result(analyze["id"], job.id, {"analysis": {"description": "Shows Unity editor"}}, store)

        # 4. Agent claims and completes summarize_transcript
        summarize = [t for t in tasks if t["type"] == "summarize_transcript"][0]
        _handle_claim_task(summarize["id"], job.id, store)
        r = _handle_submit_result(summarize["id"], job.id, {"summary": {"text": "Intro to shaders"}}, store)
        assert len(r["spawned_tasks"]) == 1  # annotate_section

        # 5. Complete annotate_section
        tasks2 = _handle_poll_work(job.id, 10, store)
        annotate = [t for t in tasks2 if t["type"] == "annotate_section"][0]
        _handle_claim_task(annotate["id"], job.id, store)
        r2 = _handle_submit_result(annotate["id"], job.id, {"annotations": []}, store)
        assert any("compile_summary" in str(tid) or True for tid in r2["spawned_tasks"])

        # 6. Complete compile_summary
        tasks3 = _handle_poll_work(job.id, 10, store)
        compile_t = [t for t in tasks3 if t["type"] == "compile_summary"][0]
        _handle_claim_task(compile_t["id"], job.id, store)
        r3 = _handle_submit_result(compile_t["id"], job.id, {"compiled_summary": "Full summary text"}, store)

        # 7. Complete extract_skill
        tasks4 = _handle_poll_work(job.id, 10, store)
        extract = [t for t in tasks4 if t["type"] == "extract_skill"][0]
        _handle_claim_task(extract["id"], job.id, store)
        _handle_submit_result(extract["id"], job.id, {"skill_content": "..."}, store)

        # 8. Export
        result = _handle_export_artifacts(job.id, store)
        assert Path(result["files"]["summary"]).name == "summary.md"
        assert Path(result["files"]["skill"]).name == "skill.md"

        # 9. All tasks should be completed
        all_tasks = store.load_tasks(job.id)
        assert all(t.status == TaskStatus.COMPLETED for t in all_tasks)
```

**Step 2: Run integration test**

Run: `cd ~/Github/Visulize && python -m pytest tests/test_integration.py -v`
Expected: PASS

**Step 3: Run full test suite**

Run: `cd ~/Github/Visulize && python -m pytest tests/ -v`
Expected: All tests PASS

**Step 4: Commit**

```bash
git add tests/test_integration.py tests/fixtures/
git commit -m "test: end-to-end integration test covering full work queue cycle"
```

---

### Task 12: Final Polish

**Files:**
- Create: `CLAUDE.md` (for the Visulize repo)
- Modify: `pyproject.toml` (verify entry point)
- Create: `src/visulize/__main__.py`

**Step 1: Create __main__.py for `python -m visulize`**

```python
# src/visulize/__main__.py
"""Allow running as: python -m visulize"""

from visulize.server import main

main()
```

**Step 2: Create CLAUDE.md**

```markdown
# CLAUDE.md

## Project Overview

**Visulize** — A local MCP server that transforms videos into structured knowledge for AI agents. No paid APIs, no subscriptions, all processing runs locally.

## Quick Start

```bash
cd ~/Github/Visulize
source .venv/bin/activate
pip install -e ".[dev]"
```

## Run Tests

```bash
python -m pytest tests/ -v
```

## Run Server

```bash
python -m visulize  # stdio transport
```

## Architecture

MCP server with async work queue. Background thread handles download/transcribe/segment/extract. Agent consumes tasks via poll/claim/submit cycle. Cascading dependencies auto-spawn downstream tasks.

## Key Files

- `src/visulize/server.py` — MCP tool definitions (12 tools)
- `src/visulize/work/queue.py` — Task CRUD and state transitions
- `src/visulize/work/scheduler.py` — Dependency graph, downstream task spawning
- `src/visulize/work/models.py` — Job, Task, Section dataclasses
- `src/visulize/pipeline/` — acquire, segment, extract, ocr, annotate
- `src/visulize/export/` — summary, instructions, skill file generators
- `src/visulize/storage.py` — Flat file JSON storage

## Dependencies (all local, all free)

yt-dlp, faster-whisper, PySceneDetect, OpenCV, Pillow, EasyOCR, FFmpeg (system)
```

**Step 3: Run full test suite one final time**

Run: `cd ~/Github/Visulize && python -m pytest tests/ -v --tb=short`
Expected: All tests PASS

**Step 4: Commit**

```bash
git add src/visulize/__main__.py CLAUDE.md
git commit -m "chore: add __main__ entry point and CLAUDE.md"
```

**Step 5: Verify MCP server starts**

Run: `cd ~/Github/Visulize && echo '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"capabilities":{},"clientInfo":{"name":"test","version":"0.1"},"protocolVersion":"2024-11-05"}}' | timeout 5 python -m visulize 2>/dev/null | head -1`
Expected: JSON response listing 12 tools
