# Streaming Pipeline + Parallel Processing Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Transform the sequential pipeline into a streaming architecture with progressive task spawning, batch claiming, per-job locking, and a REFINE_SCENES agent task for boundary refinement.

**Architecture:** Low-res pre-scan identifies rough chunks. The pipeline streams per-chunk extraction, spawning REFINE_SCENES tasks progressively. Agents batch-claim tasks and dispatch sub-agents. Per-job locks protect concurrent submit_result calls from corrupting shared state.

**Tech Stack:** Python, pytest, yt-dlp, ffmpeg, threading, existing Visulize work queue

---

### Task 1: Add REFINE_SCENES to TaskType enum

**Files:**
- Modify: `src/visulize/work/models.py:20-28`

**Step 1: Add the enum value**

In `src/visulize/work/models.py`, add one line before `ANALYZE_FRAMES` (it's the first cascade step):

```python
class TaskType(StrEnum):
    REFINE_SCENES = "refine_scenes"
    ANALYZE_FRAMES = "analyze_frames"
    SUMMARIZE_TRANSCRIPT = "summarize_transcript"
    OCR_REVIEW = "ocr_review"
    ANNOTATE_SECTION = "annotate_section"
    COMPILE_SUMMARY = "compile_summary"
    EXTRACT_SKILL = "extract_skill"
    ABSTRACT_KNOWLEDGE = "abstract_knowledge"
    COMPILE_DOCUMENTS = "compile_documents"
```

**Step 2: Verify existing tests still pass**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/ -v`
Expected: All PASS (no behavior changed)

**Step 3: Commit**

```bash
cd /home/liory/Github/Visulize
git add src/visulize/work/models.py
git commit -m "feat(models): add REFINE_SCENES and COMPILE_DOCUMENTS task types"
```

---

### Task 2: Write failing test for REFINE_SCENES scheduler handling

**Files:**
- Modify: `tests/test_scheduler.py`

**Step 1: Write the failing test**

Add to `tests/test_scheduler.py` at the end of `TestScheduler`:

```python
def test_completing_refine_scenes_spawns_analyze_and_summarize(self, tmp_path):
    """REFINE_SCENES completion spawns analyze + summarize for each sub-section."""
    store, job, queue, scheduler = self._setup(tmp_path)

    # Create a REFINE_SCENES task manually (normally created by streaming pipeline)
    refine = queue.create_task(
        job.id, TaskType.REFINE_SCENES,
        section_index=0,
        context={
            "chunk_index": 0,
            "frame_paths": ["/f0.png", "/f1.png"],
            "transcript": "hello world",
            "timestamp_range": [0, 60],
        },
    )

    # Agent completes REFINE_SCENES — decides chunk is one coherent section
    queue.claim(refine.id, job.id)
    queue.submit_result(refine.id, job.id, result={
        "sections": [
            {
                "frame_paths": ["/f0.png", "/f1.png"],
                "transcript": "hello world",
                "timestamp_range": [0, 60],
            },
        ],
    })
    new = scheduler.evaluate(job.id, refine)

    assert len(new) == 2
    types = {t.type for t in new}
    assert TaskType.ANALYZE_FRAMES in types
    assert TaskType.SUMMARIZE_TRANSCRIPT in types
    # Section index derived from chunk: 0 * 100 + 0 = 0
    assert all(t.section_index == 0 for t in new)

def test_refine_scenes_split_spawns_multiple_pairs(self, tmp_path):
    """REFINE_SCENES that splits a chunk spawns pairs for each sub-section."""
    store, job, queue, scheduler = self._setup(tmp_path)

    refine = queue.create_task(
        job.id, TaskType.REFINE_SCENES,
        section_index=0,
        context={
            "chunk_index": 0,
            "frame_paths": ["/f0.png", "/f1.png", "/f2.png"],
            "transcript": "first part. second part.",
            "timestamp_range": [0, 60],
        },
    )

    # Agent decides to split into 2 sub-sections
    queue.claim(refine.id, job.id)
    queue.submit_result(refine.id, job.id, result={
        "sections": [
            {"frame_paths": ["/f0.png"], "transcript": "first part.", "timestamp_range": [0, 30]},
            {"frame_paths": ["/f1.png", "/f2.png"], "transcript": "second part.", "timestamp_range": [30, 60]},
        ],
    })
    new = scheduler.evaluate(job.id, refine)

    assert len(new) == 4  # 2 analyze + 2 summarize
    analyze = [t for t in new if t.type == TaskType.ANALYZE_FRAMES]
    summarize = [t for t in new if t.type == TaskType.SUMMARIZE_TRANSCRIPT]
    assert len(analyze) == 2
    assert len(summarize) == 2
    # Sub-sections: chunk 0 → indices 0 and 1
    indices = sorted(t.section_index for t in new)
    assert indices == [0, 0, 1, 1]
```

**Step 2: Run tests to verify they fail**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/test_scheduler.py::TestScheduler::test_completing_refine_scenes_spawns_analyze_and_summarize tests/test_scheduler.py::TestScheduler::test_refine_scenes_split_spawns_multiple_pairs -v`
Expected: FAIL — scheduler.evaluate doesn't handle REFINE_SCENES yet

**Step 3: Commit failing tests**

```bash
cd /home/liory/Github/Visulize
git add tests/test_scheduler.py
git commit -m "test(scheduler): add failing tests for REFINE_SCENES handling"
```

---

### Task 3: Implement REFINE_SCENES handling in scheduler

**Files:**
- Modify: `src/visulize/work/scheduler.py:42-56` (evaluate method)
- Modify: `src/visulize/work/scheduler.py` (add new method)

**Step 1: Add the REFINE_SCENES case to evaluate()**

In `scheduler.py`, add a new elif branch at the top of the chain (before ANALYZE_FRAMES):

```python
def evaluate(self, job_id: str, completed_task: Task) -> list[Task]:
    """Check if completing this task unblocks new downstream tasks."""
    tasks = self._storage.load_tasks(job_id)
    spawned = []

    if completed_task.type == TaskType.REFINE_SCENES:
        spawned.extend(self._spawn_from_refined(job_id, completed_task))
    elif completed_task.type in (TaskType.ANALYZE_FRAMES, TaskType.SUMMARIZE_TRANSCRIPT):
        spawned.extend(self._try_spawn_annotate(job_id, tasks, completed_task.section_index))
    elif completed_task.type == TaskType.ANNOTATE_SECTION:
        spawned.extend(self._try_spawn_compile(job_id, tasks))
    elif completed_task.type == TaskType.COMPILE_SUMMARY:
        spawned.extend(self._try_spawn_extract(job_id, tasks))
    elif completed_task.type == TaskType.EXTRACT_SKILL:
        spawned.extend(self._try_spawn_abstract(job_id, tasks))
    elif completed_task.type == TaskType.ABSTRACT_KNOWLEDGE:
        spawned.extend(self._try_spawn_compile_documents(job_id, tasks))

    return spawned
```

**Step 2: Add _spawn_from_refined method**

Add after `spawn_initial_tasks`:

```python
def _spawn_from_refined(self, job_id: str, refine_task: Task) -> list[Task]:
    """Spawn analyze + summarize pairs from REFINE_SCENES result."""
    result = refine_task.result or {}
    sub_sections = result.get("sections", [])
    if not sub_sections:
        return []

    chunk_index = refine_task.context.get("chunk_index", refine_task.section_index or 0)
    created = []
    for i, sub in enumerate(sub_sections):
        section_index = chunk_index * 100 + i if len(sub_sections) > 1 else chunk_index
        t_analyze = self._queue.create_task(
            job_id, TaskType.ANALYZE_FRAMES,
            section_index=section_index,
            depends_on=[refine_task.id],
            context={
                "frame_paths": sub.get("frame_paths", []),
                "transcript": sub.get("transcript", ""),
                "section_index": section_index,
                "timestamp_range": sub.get("timestamp_range", []),
            },
        )
        t_summarize = self._queue.create_task(
            job_id, TaskType.SUMMARIZE_TRANSCRIPT,
            section_index=section_index,
            depends_on=[refine_task.id],
            context={
                "transcript": sub.get("transcript", ""),
                "section_index": section_index,
                "timestamp_range": sub.get("timestamp_range", []),
            },
        )
        created.extend([t_analyze, t_summarize])
    return created
```

**Step 3: Run the tests**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/test_scheduler.py::TestScheduler::test_completing_refine_scenes_spawns_analyze_and_summarize tests/test_scheduler.py::TestScheduler::test_refine_scenes_split_spawns_multiple_pairs -v`
Expected: PASS

**Step 4: Run all scheduler tests**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/test_scheduler.py -v`
Expected: All PASS

**Step 5: Commit**

```bash
cd /home/liory/Github/Visulize
git add src/visulize/work/scheduler.py
git commit -m "feat(scheduler): handle REFINE_SCENES completion — spawn analyze+summarize pairs"
```

---

### Task 4: Add per-job locking to server handlers

**Files:**
- Modify: `src/visulize/server.py:1-10` (imports)
- Modify: `src/visulize/server.py:75-92` (claim + submit handlers)

**Step 1: Add the locking infrastructure**

Add after the `_executor` line (line 29) in `server.py`:

```python
import threading

_job_locks: dict[str, threading.Lock] = {}
_locks_lock = threading.Lock()


def _get_job_lock(job_id: str) -> threading.Lock:
    """Get or create a per-job lock for concurrent access protection."""
    with _locks_lock:
        if job_id not in _job_locks:
            _job_locks[job_id] = threading.Lock()
        return _job_locks[job_id]
```

**Step 2: Wrap _handle_claim_task with locking**

Replace `_handle_claim_task`:

```python
def _handle_claim_task(task_id: str, job_id: str, storage: Storage) -> dict:
    with _get_job_lock(job_id):
        queue = WorkQueue(storage)
        task = queue.claim(task_id, job_id)
        return task.to_dict()
```

**Step 3: Wrap _handle_submit_result with locking**

Replace `_handle_submit_result`:

```python
def _handle_submit_result(
    task_id: str, job_id: str, result: dict, storage: Storage
) -> dict:
    with _get_job_lock(job_id):
        queue = WorkQueue(storage)
        task = queue.submit_result(task_id, job_id, result=result)
        scheduler = Scheduler(queue, storage)
        new_tasks = scheduler.evaluate(job_id, task)
        return {
            "status": "completed",
            "task_id": task_id,
            "spawned_tasks": [t.id for t in new_tasks],
        }
```

**Step 4: Run existing tests**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/ -v`
Expected: All PASS (locking is transparent to single-threaded tests)

**Step 5: Commit**

```bash
cd /home/liory/Github/Visulize
git add src/visulize/server.py
git commit -m "feat(server): add per-job locking for concurrent submit safety"
```

---

### Task 5: Add batch_claim to WorkQueue and MCP server

**Files:**
- Modify: `src/visulize/work/queue.py` (add method)
- Modify: `src/visulize/server.py` (add handler + MCP tool)
- Create: `tests/test_batch_claim.py`

**Step 1: Write the failing test**

Create `tests/test_batch_claim.py`:

```python
"""Tests for batch task claiming."""

from visulize.storage import Storage
from visulize.work.models import Job, TaskType, TaskStatus
from visulize.work.queue import WorkQueue


class TestBatchClaim:
    def test_batch_claim_multiple_tasks(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)

        t1 = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={"x": 1}, section_index=0)
        t2 = queue.create_task(job.id, TaskType.SUMMARIZE_TRANSCRIPT, context={"x": 2}, section_index=0)
        t3 = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={"x": 3}, section_index=1)

        claimed = queue.batch_claim([t1.id, t2.id, t3.id], job.id)
        assert len(claimed) == 3
        assert all(t.status == TaskStatus.CLAIMED for t in claimed)

        # Verify persisted state
        tasks = store.load_tasks(job.id)
        for t in tasks:
            assert t.status == TaskStatus.CLAIMED

    def test_batch_claim_partial_failure(self, tmp_path):
        """If one task doesn't exist, claim the rest and report the failure."""
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)

        t1 = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={}, section_index=0)

        claimed = queue.batch_claim([t1.id, "nonexistent"], job.id)
        assert len(claimed) == 1
        assert claimed[0].id == t1.id
        assert claimed[0].status == TaskStatus.CLAIMED

    def test_batch_claim_empty_list(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)

        claimed = queue.batch_claim([], job.id)
        assert claimed == []
```

**Step 2: Run test to verify it fails**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/test_batch_claim.py -v`
Expected: FAIL — `WorkQueue` has no `batch_claim` method

**Step 3: Add batch_claim to WorkQueue**

In `src/visulize/work/queue.py`, add after the `claim` method:

```python
def batch_claim(self, task_ids: list[str], job_id: str) -> list[Task]:
    """Claim multiple tasks atomically. Skips tasks that don't exist."""
    if not task_ids:
        return []
    tasks = self._storage.load_tasks(job_id)
    claimed = []
    id_set = set(task_ids)
    for t in tasks:
        if t.id in id_set:
            t.claim()
            claimed.append(t)
    self._storage.save_tasks(job_id, tasks)
    return claimed
```

**Step 4: Run the test**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/test_batch_claim.py -v`
Expected: All PASS

**Step 5: Add _handle_batch_claim and MCP tool to server**

In `server.py`, add handler after `_handle_claim_task`:

```python
def _handle_batch_claim(task_ids: list[str], job_id: str, storage: Storage) -> list[dict]:
    with _get_job_lock(job_id):
        queue = WorkQueue(storage)
        claimed = queue.batch_claim(task_ids, job_id)
        return [t.to_dict() for t in claimed]
```

Add MCP tool after the `claim_task` tool definition:

```python
@mcp.tool()
async def batch_claim_tasks(task_ids: list[str], job_id: str) -> list[dict]:
    """Claim multiple pending tasks atomically. Returns claimed task payloads.

    Use this for batch processing — claim several tasks at once, then dispatch
    sub-agents to process them in parallel. Each sub-agent calls submit_result directly.

    Args:
        task_ids: List of task IDs to claim.
        job_id: The job these tasks belong to.
    """
    return _handle_batch_claim(task_ids, job_id, _get_storage())
```

**Step 6: Run all tests**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/ -v`
Expected: All PASS

**Step 7: Commit**

```bash
cd /home/liory/Github/Visulize
git add src/visulize/work/queue.py src/visulize/server.py tests/test_batch_claim.py
git commit -m "feat(queue): add batch_claim for atomic multi-task claiming + MCP tool"
```

---

### Task 6: Add low-res download to acquire.py

**Files:**
- Modify: `src/visulize/pipeline/acquire.py:14-37`

**Step 1: Add download_lowres function**

Add after `download_video` in `acquire.py`:

```python
def download_lowres(source: str, output_dir: Path) -> dict:
    """Download a low-resolution copy for fast scene pre-scanning."""
    output_dir.mkdir(parents=True, exist_ok=True)
    is_url = source.startswith("http")

    if not is_url:
        # Local file — just return it, no low-res needed
        local_path = Path(source)
        return {"id": local_path.stem, "title": local_path.stem, "local_path": str(local_path)}

    cmd = [
        "yt-dlp",
        "--format", "worst[ext=mp4]/worst",
        "--write-info-json",
        "--merge-output-format", "mp4",
        "-o", str(output_dir / "%(id)s_lowres.%(ext)s"),
        source,
    ]
    logger.info("Downloading low-res for pre-scan: %s", source)
    subprocess.run(cmd, check=True, capture_output=True, text=True)
    info_files = list(output_dir.glob("*.info.json"))
    if info_files:
        return json.loads(info_files[0].read_text())
    return {"id": "unknown", "title": "Unknown"}
```

**Step 2: Write a basic test**

Create `tests/test_acquire.py`:

```python
"""Tests for video acquisition helpers."""

from unittest.mock import patch, MagicMock
from visulize.pipeline.acquire import download_lowres


class TestDownloadLowres:
    def test_local_file_returns_immediately(self, tmp_path):
        result = download_lowres("/path/to/video.mp4", tmp_path / "out")
        assert result["id"] == "video"
        assert "local_path" in result

    @patch("visulize.pipeline.acquire.subprocess.run")
    def test_url_calls_ytdlp_with_worst_format(self, mock_run, tmp_path):
        mock_run.return_value = MagicMock(returncode=0)
        out_dir = tmp_path / "out"
        download_lowres("https://youtube.com/watch?v=test", out_dir)
        args = mock_run.call_args[0][0]
        assert "worst[ext=mp4]/worst" in args
        assert any("lowres" in str(a) for a in args)
```

**Step 3: Run the test**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/test_acquire.py -v`
Expected: All PASS

**Step 4: Commit**

```bash
cd /home/liory/Github/Visulize
git add src/visulize/pipeline/acquire.py tests/test_acquire.py
git commit -m "feat(acquire): add download_lowres for fast scene pre-scanning"
```

---

### Task 7: Refactor run_pipeline into streaming pipeline

**Files:**
- Modify: `src/visulize/pipeline/runner.py`

**Step 1: Add streaming pipeline function**

Keep the existing `run_pipeline` as-is (backward compatible). Add a new function after it:

```python
def run_streaming_pipeline(job_id: str, storage: Storage) -> None:
    """Streaming pipeline — spawns tasks progressively per chunk.

    1. Download low-res → scene detect → rough chunks
    2. Download full-res
    3. Transcribe
    4. For each chunk: extract keyframes → spawn REFINE_SCENES
    """
    from visulize.pipeline.acquire import download_lowres

    job = storage.load_job(job_id)
    if job is None:
        logger.error("Job %s not found", job_id)
        return

    queue = WorkQueue(storage)

    try:
        job_dir = storage.get_job_dir(job_id)

        # Phase 0: Low-res pre-scan
        job.update_status(JobStatus.DOWNLOADING, progress=0.0)
        storage.save_job(job)
        logger.info("[%s] Downloading low-res for pre-scan: %s", job_id, job.source)
        lowres_info = download_lowres(job.source, job_dir)

        lowres_path = _find_video(job_dir, job.source, suffix="_lowres")
        if lowres_path is None:
            lowres_path = _find_video(job_dir, job.source)

        logger.info("[%s] Scene detection on low-res...", job_id)
        threshold = job.options.get("scene_threshold", 27.0)
        scenes = detect_scenes(lowres_path, threshold=threshold)
        logger.info("[%s] Found %d rough chunks", job_id, len(scenes))

        # Phase 1: Download full-res
        job.update_status(JobStatus.DOWNLOADING, progress=0.1)
        storage.save_job(job)
        logger.info("[%s] Downloading full-res: %s", job_id, job.source)
        info = download_video(job.source, job_dir)
        video_path = _find_video(job_dir, job.source)

        # Phase 2: Transcribe
        job.update_status(JobStatus.TRANSCRIBING, progress=0.2)
        storage.save_job(job)
        whisper_model = job.options.get("whisper_model", "base")
        transcript = get_transcript(job_dir, video_path, whisper_model)
        storage.save_transcript(job_id, transcript)

        # Build rough section list from scenes
        rough_sections = build_sections(scenes, transcript)
        if not rough_sections:
            rough_sections = build_sections([], transcript)

        # Save manifest with rough sections
        section_models = [
            Section(
                index=s["index"], start=s["start"], end=s["end"],
                transcript=s["transcript"], keyframe_paths=[],
            )
            for s in rough_sections
        ]
        storage.save_manifest(
            job_id, section_models,
            {
                "title": info.get("title", lowres_info.get("title", "")),
                "url": job.source if job.source.startswith("http") else "",
                "duration": info.get("duration"),
                "total_sections": len(rough_sections),
                "streaming": True,
            },
        )

        # Phase 3: Stream per-chunk — extract keyframes and spawn REFINE_SCENES
        job.update_status(JobStatus.EXTRACTING, progress=0.3)
        storage.save_job(job)
        max_frames = job.options.get("max_frames", 3)

        for i, section in enumerate(rough_sections):
            section_dir = job_dir / "sections" / section["dir_name"] / "keyframes"
            logger.info("[%s] Extracting frames for chunk %d/%d", job_id, i + 1, len(rough_sections))
            frames = extract_keyframes(video_path, section, section_dir, max_frames=max_frames)
            frame_paths = [f["path"] for f in frames]

            # Spawn REFINE_SCENES immediately for this chunk
            queue.create_task(
                job_id, TaskType.REFINE_SCENES,
                section_index=i,
                context={
                    "chunk_index": i,
                    "frame_paths": frame_paths,
                    "transcript": section["transcript"],
                    "timestamp_range": section.get("timestamp_range", [section["start"], section["end"]]),
                },
            )
            logger.info("[%s] Spawned REFINE_SCENES for chunk %d", job_id, i)

            progress = 0.3 + 0.7 * ((i + 1) / len(rough_sections))
            job.update_status(JobStatus.EXTRACTING, progress=progress)
            storage.save_job(job)

        job.update_status(JobStatus.READY, progress=1.0)
        storage.save_job(job)
        logger.info("[%s] Streaming pipeline complete. %d chunks queued.", job_id, len(rough_sections))

    except Exception as e:
        logger.exception("[%s] Streaming pipeline failed: %s", job_id, e)
        job.update_status(JobStatus.ERROR)
        job.error = str(e)
        storage.save_job(job)
```

**Step 2: Update _find_video to support suffix filtering**

Replace the existing `_find_video`:

```python
def _find_video(job_dir: Path, source: str, suffix: str = "") -> Path | None:
    """Find a video file in the job directory, optionally filtered by suffix."""
    for mp4 in job_dir.glob("*.mp4"):
        if suffix and suffix not in mp4.stem:
            continue
        if not suffix and "_lowres" in mp4.stem:
            continue
        return mp4
    if not suffix:
        local = Path(source)
        if local.exists():
            return local
    return None
```

Note: The existing `run_pipeline` calls `_find_video` which now returns `Path | None`. Update the call in `run_pipeline` to handle this:

```python
video_path = _find_video(job_dir, job.source)
if video_path is None:
    raise FileNotFoundError(f"No video found in {job_dir} or at {source}")
```

**Step 3: Wire streaming option into submit_video MCP tool**

In `server.py`, modify the `submit_video` tool to accept a `streaming` option:

```python
@mcp.tool()
async def submit_video(url_or_path: str, options: dict | None = None) -> dict:
    """Start background video processing. Downloads, transcribes, segments, and extracts frames.

    Args:
        url_or_path: YouTube URL or local video file path.
        options: Optional dict with whisper_model (default "base"), max_frames (default 3),
                 scene_threshold (default 27.0), streaming (default false).
    """
    storage = _get_storage()
    job = Job.create(source=url_or_path, options=options)
    storage.save_job(job)
    loop = asyncio.get_event_loop()
    opts = options or {}
    if opts.get("streaming", False):
        from visulize.pipeline.runner import run_streaming_pipeline
        loop.run_in_executor(_executor, run_streaming_pipeline, job.id, storage)
    else:
        loop.run_in_executor(_executor, run_pipeline, job.id, storage)
    logger.info("Submitted video job %s: %s (streaming=%s)", job.id, url_or_path, opts.get("streaming", False))
    return {"job_id": job.id, "status": "downloading"}
```

**Step 4: Run existing tests**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/ -v`
Expected: All PASS (streaming pipeline is opt-in, existing flow unchanged)

**Step 5: Commit**

```bash
cd /home/liory/Github/Visulize
git add src/visulize/pipeline/runner.py src/visulize/server.py
git commit -m "feat(pipeline): add streaming pipeline with progressive REFINE_SCENES spawning"
```

---

### Task 8: Write integration test for streaming pipeline + REFINE_SCENES

**Files:**
- Modify: `tests/test_integration.py`

**Step 1: Add the streaming integration test**

Add a new test class at the end of `tests/test_integration.py`:

```python
class TestStreamingPipeline:
    @patch("visulize.pipeline.runner.extract_keyframes")
    @patch("visulize.pipeline.runner.build_sections")
    @patch("visulize.pipeline.runner.detect_scenes")
    @patch("visulize.pipeline.runner.get_transcript")
    @patch("visulize.pipeline.runner.download_video")
    @patch("visulize.pipeline.runner.download_lowres")
    def test_streaming_spawns_refine_scenes_per_chunk(
        self, mock_lowres, mock_dl, mock_tr, mock_sc, mock_sect, mock_ex, tmp_path
    ):
        from visulize.pipeline.runner import run_streaming_pipeline

        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="https://youtube.com/watch?v=test", options={"streaming": True})
        store.save_job(job)

        job_dir = store.get_job_dir(job.id)
        (job_dir / "test.mp4").write_bytes(b"\x00")
        (job_dir / "test_lowres.mp4").write_bytes(b"\x00")

        mock_lowres.return_value = {"id": "test", "title": "Test"}
        mock_dl.return_value = {"id": "test", "title": "Test", "duration": 120}
        mock_tr.return_value = {
            "language": "en",
            "segments": [
                {"start": 0, "end": 60, "text": "first chunk"},
                {"start": 60, "end": 120, "text": "second chunk"},
            ],
        }
        mock_sc.return_value = [(0.0, 60.0), (60.0, 120.0)]
        mock_sect.return_value = [
            {"index": 0, "start": 0.0, "end": 60.0, "transcript": "first chunk",
             "dir_name": "000", "timestamp_range": [0.0, 60.0]},
            {"index": 1, "start": 60.0, "end": 120.0, "transcript": "second chunk",
             "dir_name": "001", "timestamp_range": [60.0, 120.0]},
        ]
        mock_ex.return_value = [{"path": "/f.png", "timestamp": 30.0}]

        # Run streaming pipeline
        run_streaming_pipeline(job.id, store)

        # Should have 2 REFINE_SCENES tasks (one per chunk)
        tasks = store.load_tasks(job.id)
        assert len(tasks) == 2
        assert all(t.type == TaskType.REFINE_SCENES for t in tasks)
        assert {t.section_index for t in tasks} == {0, 1}

        # Complete both REFINE_SCENES (no splitting)
        queue = WorkQueue(store)
        scheduler = Scheduler(queue, store)

        for t in tasks:
            _handle_claim_task(t.id, job.id, store)
            r = _handle_submit_result(t.id, job.id, {
                "sections": [{
                    "frame_paths": t.context["frame_paths"],
                    "transcript": t.context["transcript"],
                    "timestamp_range": t.context["timestamp_range"],
                }],
            }, store)
            # Each REFINE_SCENES spawns 2 tasks (analyze + summarize)
            assert len(r["spawned_tasks"]) == 2

        # Should now have 2 REFINE + 4 (2 analyze + 2 summarize) = 6 tasks
        all_tasks = store.load_tasks(job.id)
        assert len(all_tasks) == 6
```

**Step 2: Add import for the new mock**

At the top of the test file, make sure `download_lowres` is importable. The mock patches it at `visulize.pipeline.runner.download_lowres`, which requires the import in `runner.py`. The streaming pipeline already imports it inside the function.

For the test to work, the patch path must match. Since `run_streaming_pipeline` imports `download_lowres` inside the function with `from visulize.pipeline.acquire import download_lowres`, the mock needs to patch `visulize.pipeline.acquire.download_lowres` OR the function needs a module-level import.

Update the patch decorator to:
```python
@patch("visulize.pipeline.acquire.download_lowres")
```

Actually, since the import is local (inside the function), we should patch at the source: `visulize.pipeline.acquire.download_lowres`.

Wait, this gets tricky with local imports. Simpler to make it a module-level import in runner.py. Update runner.py line 12 to:
```python
from visulize.pipeline.acquire import download_video, download_lowres, get_transcript
```

And remove the local import from `run_streaming_pipeline`.

**Step 3: Run the test**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/test_integration.py::TestStreamingPipeline -v`
Expected: PASS

**Step 4: Run all tests**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/ -v`
Expected: All PASS

**Step 5: Commit**

```bash
cd /home/liory/Github/Visulize
git add tests/test_integration.py src/visulize/pipeline/runner.py
git commit -m "test(integration): add streaming pipeline test with REFINE_SCENES flow"
```

---

### Task 9: Run full test suite and verify green

**Step 1: Run all tests**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/ -v`
Expected: All PASS

**Step 2: Verify the streaming cascade**

The complete streaming flow:
```
Low-res download → scene detect → rough chunks
Full-res download → transcribe → save manifest
Per chunk:
    Extract keyframes → spawn REFINE_SCENES
    ↓ (agent processes)
    REFINE_SCENES → analyze_frames + summarize_transcript (per sub-section)
    → annotate_section → compile_summary → extract_skill
    → abstract_knowledge → compile_documents
```

New capabilities:
- `REFINE_SCENES` task type — agent-driven scene boundary refinement
- `batch_claim_tasks` MCP tool — atomic multi-task claiming
- Per-job locking — concurrent submit_result safety
- `run_streaming_pipeline` — progressive task spawning
- `download_lowres` — fast low-res video for pre-scanning

No further commits needed if green.
