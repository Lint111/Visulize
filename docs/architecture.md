# Architecture

Visulize is a video-to-knowledge pipeline that runs as an MCP (Model Context Protocol) server. It manages a work queue of AI-processable tasks, where an external agent connects, claims tasks, processes them, and submits results. The server handles scheduling, dependency resolution, and final document compilation.

## Pipeline Flow

```mermaid
graph TD
    A[submit_video] --> B[Download Video]
    B --> C[Transcribe Audio]
    C --> D[Scene Detection]
    D --> E[Segment into Sections]
    E --> F[Spawn Per-Section Tasks]

    F --> G[analyze_frames]
    F --> H[summarize_transcript]

    G --> I{Node graph?}
    I -->|yes| J[analyze_node_graph]
    G --> K{Code block?}
    K -->|yes| L[extract_code_blocks]
    G --> M{Equation?}
    M -->|yes| N[extract_equations]

    G --> O[annotate_section]
    H --> O

    O --> P[generate_variants]
    O --> Q[extract_section_operations]
    P --> R[analyze_variant]

    O -->|all sections done| S[consolidate_topics]

    S -->|≤20 sections| T[compile_summary]
    S -->|>20 sections| U[distill_chunk]
    U -->|all chunks done| T

    T --> V[extract_knowledge]
    V --> W[compile_documents]
    Q -->|all done + knowledge done| X[consolidate_operations]
    X --> W

    W --> Y[export_artifacts]
```

## Progressive Pipeline (Default)

The pipeline operates in two phases for faster time-to-first-task:

### Phase 1: Low-Resolution Fast Start
1. Download low-resolution video (fastest available format)
2. Transcribe audio via faster-whisper (auto-detects CUDA)
3. Run scene detection on low-res video
4. Segment into sections based on scene boundaries and transcript alignment
5. Spawn text-only tasks: `summarize_transcript` per section
6. Job status: `PARTIAL_READY`

### Phase 2: High-Resolution Visual Analysis
1. Download high-resolution video chunks (time-ranged)
2. Extract keyframes from each chunk at full resolution
3. Spawn visual tasks: `analyze_frames` per section
4. Job status: `READY` when all chunks processed

This two-phase approach means text analysis begins within minutes while the full video downloads in the background.

## Storage Layout

```
data/
├── ref_assets/                  # Shared across jobs
│   └── {video_id}/
│       ├── video.mp4            # Full-resolution video
│       ├── video.info.json      # yt-dlp metadata
│       └── transcript.json      # Whisper transcript
├── {job_id}-{slug}/             # Per-job directory
│   ├── job.json                 # Job metadata and status
│   ├── work_log.json            # All tasks and their results
│   ├── manifest.json            # Sections, timestamps, frame paths
│   ├── transcript.json          # Job-specific transcript copy
│   ├── topic_index.json         # Cross-section technique dedup
│   ├── operation_index.json     # Per-section operation accumulator
│   ├── sections/
│   │   └── {NNN}/
│   │       └── keyframes/
│   │           ├── frame_001.jpg
│   │           └── variants/
│   │               └── manifest.json
│   └── output/
│       ├── knowledge.md
│       ├── skill.md
│       └── operations.json
```

All writes are atomic (temp file + `os.replace` + `fsync`) to prevent corruption on crash.

### Shared Reference Assets

Videos and transcripts are cached in `ref_assets/{video_id}/` and reused across jobs processing the same video. This avoids re-downloading and re-transcribing when re-processing with different presets.

## Threading Model

```
Main Thread (MCP event loop)
├── FastMCP server (stdio transport)
├── Per-job locks (_job_locks dict)
│   └── Prevents concurrent access to same job's work_log.json
└── ThreadPoolExecutor (8 workers, configurable)
    └── Pipeline threads (download, transcribe, extract)
```

- The MCP server runs on the main thread's asyncio event loop
- Pipeline operations (download, transcribe, scene detect) run in the thread pool
- Task operations (poll, claim, submit) are synchronous with per-job locking
- The process registry tracks background futures and child processes for crash recovery

## Task Lifecycle

```
                  ┌──────────────────────────┐
                  │                          │
                  ▼                          │
PENDING ──► CLAIMED ──► COMPLETED           │
    ▲          │            │               │
    │          │            └── triggers ──► scheduler.evaluate()
    │          │                                spawns downstream tasks
    │          ▼
    │       FAILED
    │          │
    └──────────┘  (auto-retry if retry_count < max_retries)
```

- Tasks are created with `PENDING` status and a list of dependency task IDs
- `poll()` returns tasks whose dependencies are all `COMPLETED`
- `claim()` atomically sets status to `CLAIMED` with timestamp
- `submit_result()` sets `COMPLETED` and triggers cascade scheduling
- `fail()` increments retry count; reverts to `PENDING` if retries remain
- Stale claims (configurable timeout) auto-revert to `PENDING`

## Cascade Scheduling

The `Scheduler.evaluate()` method runs after each task completion. It:

1. Checks the completed task's type
2. Looks for tasks that depend on it
3. If all dependencies are satisfied, spawns downstream tasks
4. Handles special cases:
   - `consolidate_topics` waits for ALL `annotate_section` tasks
   - `compile_documents` waits for both knowledge extraction and operations
   - Pyramid distillation groups >20 sections into ~10-section chunks

### Context Trimming

Downstream tasks receive trimmed context to reduce token costs:
- `annotate_section` gets frame descriptions and transcript summary (not raw frames)
- `compile_summary` gets annotations only (not frame paths or raw transcripts)
- `compile_documents` gets the full synthesized knowledge

### Topic Index

The `TopicIndex` tracks techniques across sections to prevent duplication. It uses heuristic matching (exact, prefix, containment) to merge similar technique names. Updated after each `annotate_section` completion.

## MCP Tool Surface

The server exposes 26 tools organized into categories:

| Category | Tools |
|----------|-------|
| Pipeline | `submit_video`, `get_job_status`, `list_jobs`, `cancel_job`, `server_health` |
| Task Management | `poll_work`, `claim_task`, `batch_claim_tasks`, `poll_and_claim`, `unclaim_task`, `batch_unclaim_tasks`, `revert_task`, `release_task`, `submit_result`, `batch_submit`, `batch_submit_from_file`, `fail_task`, `get_task`, `search_tasks` |
| Visual | `annotate_frame`, `crop_frame`, `grid_split_frame`, `composite_frame`, `run_ocr` |
| Export | `get_manifest`, `export_artifacts` |
| Maintenance | `delete_job`, `cleanup_jobs` |

All handler logic is in `_handle_*` functions, separated from the MCP transport layer for testability.
