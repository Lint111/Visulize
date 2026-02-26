# Visulize Design Document

**Date**: 2026-02-26
**Status**: Approved

## Purpose

Visulize is a local, subscription-free MCP server that transforms videos (YouTube, local files) into structured knowledge for AI agents. It downloads, transcribes, segments, and extracts frames from video, then presents work items to an agent via a work queue. The agent analyzes frames with its native vision, writes structured analyses, and the server compiles everything into summaries, step-by-step instructions, and Claude Code skill files.

Primary use case: process Unity tutorial videos into actionable reference material and extractable skills.

## Constraints

- No paid APIs or subscriptions — all processing is local
- No local vision model — the calling agent provides vision analysis
- Flat file storage — no database for v0.1
- Python 3.11+, MCP SDK

## Architecture: Async Work Queue

The MCP server and agent operate independently, connected by a shared work queue on disk.

```
MCP SERVER (producer)              AGENT (consumer)
─────────────────────              ─────────────────
process_video()                    poll_work()
  ↓ background thread                ↓
  download ──────────→ task        picks up task
  transcribe ────────→ task        reads frames/text
  segment ───────────→ task        analyzes
  extract frames ────→ task        submit_result()
                                     ↓
  on result received               poll again...
    ↓ spawns downstream
    tasks
```

### Work Item Lifecycle

```
pending → claimed → completed
                  → failed
```

### Task Types

| Task type | Produced when | Agent does |
|-----------|--------------|------------|
| `analyze_frames` | Frames extracted for a section | Read frames (vision), write structured analysis |
| `summarize_transcript` | Transcript chunk ready | Read text, write summary |
| `ocr_review` | OCR extracted UI text | Verify/correct OCR against frame |
| `annotate_section` | Analysis + summary both done | Mark up key frames with boxes/labels |
| `compile_summary` | All sections annotated | Write overall summary.md |
| `extract_skill` | Summary completed | Generate skill.md |

### Dependency Graph (Cascading Tasks)

```
process_video
  ├─→ [per section] analyze_frames    (parallel)
  ├─→ [per section] summarize_transcript (parallel)
  │
  └─→ [per section] annotate_section  (after both above done)
       │
       └─→ compile_summary            (after ALL sections annotated)
            │
            └─→ extract_skill         (after summary done)
```

## MCP Tool Surface (12 tools)

### Job Management (3)

1. **`submit_video(url_or_path, options?)`** — Start background processing. Returns `job_id`. Options: `whisper_model` (default "base"), `max_frames` (default 3), `scene_threshold` (default 27.0).

2. **`get_job_status(job_id)`** — Returns phase (`downloading`|`transcribing`|`segmenting`|`extracting`|`ready`|`error`), progress (0.0-1.0), task counts (pending/completed/total).

3. **`list_jobs()`** — All tracked jobs with status. Supports managing multiple videos.

### Work Queue (5)

4. **`poll_work(job_id, limit?)`** — Returns up to N `pending` tasks, oldest first. Includes type, section index, context payload. Does NOT auto-claim.

5. **`claim_task(task_id)`** — Marks task `claimed` with timestamp. Returns full task payload.

6. **`submit_result(task_id, result)`** — Stores result, marks `completed`, evaluates dependency graph, spawns unblocked downstream tasks. Returns list of newly spawned task IDs.

7. **`fail_task(task_id, reason)`** — Marks task `failed` with reason string.

8. **`get_task(task_id)`** — Full task details: type, status, context, dependencies, result, timestamps.

### Utilities (4)

9. **`annotate_frame(frame_path, annotations)`** — Draws bounding boxes, arrows, highlights, text labels on a frame via OpenCV. Returns annotated frame path. Annotation format: `[{"type": "box|arrow|highlight", "x", "y", "w", "h", "label", "color"}]`.

10. **`run_ocr(frame_path)`** — Runs EasyOCR locally. Returns `[{text, bbox, confidence}]`.

11. **`get_manifest(job_id)`** — Full video manifest: title, URL, duration, section list with timestamps/transcript/frame counts.

12. **`export_artifacts(job_id)`** — Compiles all completed results into `summary.md`, `instructions.md`, `skill.md`. Returns file paths.

## Data Models

```python
@dataclass
class Job:
    id: str                     # UUID or yt video ID
    source: str                 # URL or local path
    status: str                 # downloading|transcribing|segmenting|extracting|ready|error
    progress: float             # 0.0 → 1.0
    options: dict               # whisper_model, max_frames, scene_threshold
    created_at: str             # ISO timestamp
    updated_at: str
    error: str | None

@dataclass
class Section:
    index: int
    start: float                # seconds
    end: float
    transcript: str
    keyframe_paths: list[str]

@dataclass
class Task:
    id: str                     # UUID
    job_id: str
    type: str                   # analyze_frames|summarize_transcript|ocr_review|
                                # annotate_section|compile_summary|extract_skill
    status: str                 # pending|claimed|completed|failed
    section_index: int | None   # null for job-level tasks
    depends_on: list[str]       # task IDs that must complete first
    context: dict               # type-specific payload
    result: dict | None
    claimed_at: str | None
    completed_at: str | None
    error: str | None
```

### Task Context Payloads

| Task type | `context` contains |
|-----------|--------------------|
| `analyze_frames` | `frame_paths`, `transcript`, `section_index`, `timestamp_range` |
| `summarize_transcript` | `transcript`, `section_index`, `timestamp_range`, `word_timestamps` |
| `ocr_review` | `frame_paths`, `ocr_results` |
| `annotate_section` | `frame_paths`, `analysis`, `summary` (from upstream tasks) |
| `compile_summary` | `sections` (all completed section results) |
| `extract_skill` | `summary`, `instructions`, `video_meta` |

## File Structure

### Project Layout

```
~/Github/Visulize/
├── pyproject.toml
├── README.md
├── LICENSE                     # MIT
├── docs/plans/
├── src/visulize/
│   ├── __init__.py
│   ├── server.py               # MCP server — tool definitions + handlers
│   ├── pipeline/
│   │   ├── __init__.py
│   │   ├── acquire.py          # yt-dlp download + whisper transcribe
│   │   ├── segment.py          # PySceneDetect + transcript alignment
│   │   ├── extract.py          # FFmpeg keyframe extraction
│   │   ├── ocr.py              # EasyOCR wrapper
│   │   └── annotate.py         # OpenCV/Pillow frame annotation
│   ├── work/
│   │   ├── __init__.py
│   │   ├── queue.py            # Task CRUD, state transitions
│   │   ├── scheduler.py        # Dependency graph, spawn downstream tasks
│   │   └── models.py           # Job, Section, Task dataclasses
│   ├── export/
│   │   ├── __init__.py
│   │   ├── summary.py          # Compile → summary.md
│   │   ├── instructions.py     # Compile → instructions.md
│   │   └── skill.py            # Compile → skill.md
│   └── storage.py              # Flat file read/write helpers
├── tests/
│   ├── test_queue.py
│   ├── test_scheduler.py
│   ├── test_pipeline.py
│   └── fixtures/
└── data/                       # Default output root
    └── {job-id}/               # Per-video output
```

### Per-Video Output

```
data/{job-id}/
├── job.json
├── video.mp4
├── transcript.json
├── manifest.json
├── work_log.json
├── sections/
│   └── {NNN}/
│       ├── keyframes/frame_000.png ...
│       ├── annotated/frame_000_annotated.png ...
│       ├── ocr.json
│       ├── analysis.json
│       └── summary.json
└── output/
    ├── summary.md
    ├── instructions.md
    └── skill.md
```

## Dependencies

```toml
dependencies = [
    "mcp>=1.0",
    "yt-dlp>=2024.0",
    "faster-whisper>=1.0",
    "scenedetect[opencv]>=0.6",
    "opencv-python-headless>=4.8",
    "Pillow>=10.0",
    "easyocr>=1.7",
]
```

System requirement: `ffmpeg`.

## Concurrency Model

- MCP tool handlers: async, single-threaded (MCP protocol)
- Background pipeline: runs in ThreadPoolExecutor (max 2 workers)
- No lock contention: pipeline creates tasks and updates job.json; agent reads/updates tasks in work_log.json. Pipeline finishes writing tasks before setting status to `ready`.
- Early start: agent can `poll_work` while status is `extracting` — early sections already have tasks available.

## Claude Code Integration

```json
{
  "mcpServers": {
    "visulize": {
      "command": "python",
      "args": ["-m", "visulize"],
      "env": {
        "VISULIZE_DATA_DIR": "/home/liory/Github/Visulize/data"
      }
    }
  }
}
```
