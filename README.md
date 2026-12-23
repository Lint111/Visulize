# Visulize

A local MCP server that transforms video tutorials into structured, machine-readable knowledge. No paid APIs, no cloud dependencies -- all processing runs on your machine.

Feed it a YouTube URL or local video file. It downloads, transcribes, segments, and creates a task queue that an AI agent works through to produce:

- **knowledge.md** -- Structured tutorial guide with principles, design patterns, and optimization strategies
- **skill.md** -- Actionable skill tree with techniques, steps, and transferable concepts
- **operations.json** -- Atomic operations catalog with domain-specific AND domain-agnostic descriptions, enabling cross-tool knowledge transfer

## How it works

```
Video URL ──► Download ──► Transcribe ──► Scene detect ──► Segment
                                                              │
                                    ┌─────────────────────────┘
                                    ▼
                              Per-section tasks
                              (analyze frames + summarize transcript)
                                    │
                              ┌─────┼──────────────────────┐
                              ▼     ▼                      ▼
                        Node graphs  Code blocks     Equations
                        (mermaid)    (language-aware) (LaTeX)
                                    │
                                    ▼
                              Annotate sections
                                    │
                              ┌─────┼─────────┐
                              ▼     ▼         ▼
                        Variants  Section ops  Consolidate topics
                                    │         │
                                    ▼         ▼
                              Consolidate   Compile summary
                              operations        │
                                    │         Extract knowledge
                                    └────┬────┘
                                         ▼
                                   Compile documents ──► Export artifacts
```

The server manages the work queue. An AI agent (Claude, GPT, etc.) connects via MCP, polls for tasks, claims them, processes them, and submits results. The scheduler automatically spawns downstream tasks as dependencies complete.

## Install

```bash
pip install visulize
```

Or from source:

```bash
git clone https://github.com/liory/Visulize.git
cd Visulize
pip install -e ".[dev]"    # or: uv sync
```

Requires Python 3.11+, FFmpeg (system dependency), and optionally a CUDA GPU for faster Whisper transcription.

## Quick Start

### As an MCP server (primary use case)

Add to your Claude Code MCP config (`~/.claude/settings.json`):

```json
{
  "mcpServers": {
    "visulize": {
      "type": "stdio",
      "command": "uv",
      "args": ["run", "--directory", "/path/to/Visulize", "python", "-m", "visulize"],
      "env": {
        "VISULIZE_DATA_DIR": "/path/to/Visulize/data"
      }
    }
  }
}
```

Then from Claude Code:

```
submit_video("https://youtube.com/watch?v=...", preset="detailed")
get_job_status("job_id")                    # check progress
poll_and_claim("job_id", limit=5)           # get and claim available tasks
submit_result("task_id", "job_id", {...})    # submit completed work
export_artifacts("job_id")                   # generate final documents
```

Or let the server run every task itself (no claim/submit round trips):

```
submit_video("https://youtube.com/watch?v=...", options={"auto_execute": "claude"})
get_job_status("job_id")   # auto_execute.state -> "completed", auto_execute.artifacts -> file paths
```

The built-in executor sends each ready task (schema `_prompt` + context + frame images) to a
headless CLI -- `claude -p` or `codex exec` -- validates the JSON it returns, submits it, and
lets the cascade spawn the next stage. When the last task completes it exports the artifacts.
`run_job(job_id, executor="codex")` starts it on an existing or half-finished job;
`stop_run(job_id)` stops it and returns its claims to the queue. Outside agents can still
claim tasks alongside it.

After a prompt change, `rerun_stage(job_id, "extract_knowledge", executor="codex")` regenerates
that stage and everything built on it (operations, documents) from the job's existing inputs;
the replaced tasks are kept in `superseded_tasks.json` and the artifacts are re-exported.

### Distill many videos into one skill

```
distill_collection(job_ids=[...], goal="Authoring spaceship designs: form, function, pipeline",
                   slug="ship-design", executor="codex")
get_distillation("ship-design")   # state -> "completed", skill_dir -> .../synthesis/ship-design/skill
```

Gathers each job's summary, principles, patterns, skill tree and demonstrated workflows, merges
them into a catalog in which every example cites its source video (batched and merged when there
are many sources), then composes one agent skill: `SKILL.md` (when to use, workflow, rules,
review checklists, pitfalls, vocabulary, gaps) plus `references/principles.md` and
`references/sources.md`. Citations to unknown sources and links to unknown catalog entries are
dropped before rendering. The `skill/` folder can be copied into a skills directory as is, and
the principles reference is served by `search_knowledge` as a synthesis document. CLI:
`python -m visulize.distill "<goal>" <job_id>... --slug ship-design --executor codex`.

### Run tests

```bash
pytest tests/ -x -q
```

## MCP Tools (39)

| Tool | Description |
|------|-------------|
| **Pipeline** | |
| `submit_video` | Start background video processing (YouTube URL or local file); returns the existing job if the video has one, unless `force_new=true` |
| `get_job_status` | Check processing progress and task counts |
| `list_jobs` | List all tracked jobs with status |
| `cancel_job` | Cancel a running pipeline |
| `server_health` | Check server uptime and active pipelines |
| `resume_pipeline` | Resume a failed pipeline from the last completed stage |
| `run_job` | Server executes the job's tasks itself via `claude -p` or `codex exec` |
| `stop_run` | Stop the built-in executor; claims return to pending |
| `resume_job` | Continue a failed or interrupted video job from its last finished step |
| `repair_keyframes` | Re-extract frames for sections that have none and redo their analysis |
| `repair_sections` | Create section tasks a job lost and rebuild its documents with them |
| `rerun_stage` | Regenerate a finished stage and everything built on it (after a prompt change) |
| `distill_collection` | Distill several finished jobs into one agent skill |
| `get_distillation` | Status and output paths of a distillation |
| **Task Management** | |
| `poll_work` | Get pending tasks with satisfied dependencies |
| `claim_task` | Claim a single task for processing |
| `batch_claim_tasks` | Claim multiple tasks atomically |
| `poll_and_claim` | Poll + claim in one atomic call (recommended) |
| `submit_result` | Submit completed work, triggers downstream tasks |
| `batch_submit` | Submit multiple results at once |
| `batch_submit_from_file` | Submit results from a local JSON file |
| `unclaim_task` | Release a claimed task back to pending |
| `batch_unclaim_tasks` | Release multiple claimed tasks |
| `release_task` | Release with option to permanently fail |
| `fail_task` | Report a task failure (auto-retries if retries remain) |
| `revert_task` | Reset a completed/failed task to pending |
| `get_task` | Get full task details by ID |
| `search_tasks` | Search/filter tasks by type, status, section |
| **Visual** | |
| `annotate_frame` | Draw visual annotations on a keyframe |
| `crop_frame` | Crop a region from a frame |
| `grid_split_frame` | Split a frame into tiles |
| `composite_frame` | Chain visual operations on a frame |
| `run_ocr` | Extract text from a frame image |
| **Export** | |
| `get_manifest` | Get video metadata and section breakdown |
| `export_artifacts` | Compile final knowledge/skill/operations documents |
| **Maintenance** | |
| `delete_job` | Delete a job and all its data |
| `cleanup_jobs` | Auto-delete old ERROR jobs |

## Task Pipeline

The scheduler manages a 20-type cascading pipeline:

1. **refine_scenes** -- Split rough video chunks into logical sub-sections
2. **analyze_frames** -- Visual analysis of keyframes per section
3. **summarize_transcript** -- Concise transcript summaries per section
4. **analyze_node_graph** -- Generate mermaid diagrams from node graph frames
5. **extract_code_blocks** -- Extract source code from code-containing frames
6. **extract_equations** -- Extract LaTeX equations from math-containing frames
7. **annotate_section** -- Combine visual + transcript analysis (requires #2 + #3)
8. **generate_variants** -- Suggest frame variant compositions
9. **extract_section_operations** -- Extract per-section atomic operations
10. **consolidate_topics** -- Merge duplicate topics across sections (requires all #7)
11. **distill_chunk** -- Summarize groups of ~10 sections (pyramid mode for long videos)
12. **compile_summary** -- Synthesize all annotations into overview
13. **extract_knowledge** -- Extract skill tree + abstract principles
14. **consolidate_operations** -- Merge per-section operations into unified catalog
15. **compile_documents** -- Generate final export documents

Each stage auto-spawns the next when its dependencies complete. Failed tasks auto-retry up to `max_retries` times (default 2).

## Configuration

### Presets

| Preset | Chunk Size | Frames | Whisper Model | Scene Threshold |
|--------|-----------|--------|---------------|----------------|
| `fast` | 900s | 5 | tiny | 35.0 |
| `default` | 240s | 10 | base | 27.0 |
| `detailed` | 240s | 12 | small | 24.0 |
| `ultra` | 120s | 15 | medium | 20.0 |

### Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `VISULIZE_DATA_DIR` | `./data` | Job data storage directory |
| `VISULIZE_MAX_WORKERS` | `8` | Pipeline thread pool size |
| `VISULIZE_WHISPER_MODEL` | `base` | Whisper model size |
| `VISULIZE_MAX_FRAMES` | `10` | Keyframes per section |
| `VISULIZE_CHUNK_SECONDS` | `240` | Section chunk duration |
| `VISULIZE_FRAME_QUALITY` | `85` | JPEG quality (1-100) |
| `VISULIZE_SCENE_THRESHOLD` | `27.0` | Scene detection sensitivity |
| `VISULIZE_EXPORT_FORMAT` | `full` | Export format (full/compact/json) |
| `VISULIZE_MAX_RETRIES` | `2` | Task retry attempts |
| `VISULIZE_STRICT_VALIDATION` | `false` | Reject invalid results |
| `VISULIZE_AUTO_EXECUTE` | unset | `claude` or `codex`: server runs every new job's tasks itself |
| `VISULIZE_EXECUTOR_MODEL` | CLI default | Model passed to the executor CLI |
| `VISULIZE_EXECUTOR_CONCURRENCY` | `4` | Tasks executed in parallel per job |
| `VISULIZE_EXECUTOR_TIMEOUT` | `900` | Per-task CLI timeout (seconds) |

### Per-Job Options

Pass via `submit_video(url, options={...})`:

| Option | Default | Description |
|--------|---------|-------------|
| `whisper_model` | `base` | Whisper model size (tiny/base/small/medium/large) |
| `max_frames` | `10` | Max keyframes per section |
| `chunk_seconds` | `240` | Target section duration |
| `frame_quality` | `85` | JPEG quality for extracted frames |
| `scene_threshold` | `27.0` | Scene detection sensitivity |
| `max_retries` | `2` | Auto-retry attempts for failed tasks |
| `strict_validation` | `false` | Reject results with missing required fields |
| `export_format` | `full` | Output format: "full", "compact", "json" |
| `auto_execute` | unset | `"claude"` or `"codex"`: built-in executor runs all tasks |
| `executor_model` | CLI default | Executor model (`models.<task_type>` overrides per type) |
| `executor_concurrency` | `4` | Parallel executor calls |
| `executor_timeout` | `900` | Per-task CLI timeout (seconds) |

## Output Format

### operations.json -- Domain-Agnostic Operations

Each operation carries both a tool-specific description and an abstract, cross-tool equivalent:

```json
{
  "domain": "Blender 4.5.0",
  "abstract_categories": [
    {"domain": "material_shader", "abstract": "graph_editing",
     "rationale": "Shader node graphs are a specific case of visual dataflow programming"}
  ],
  "operations": [
    {
      "id": "op_016",
      "name": "add_shader_node",
      "category": "material_shader",
      "description": "Add a shader node to the active material's node graph",
      "ui_path": "Shader Editor > Add > Search (Shift+A)",
      "abstract": {
        "name": "add_node_to_graph",
        "description": "Insert a new processing node into the active visual dataflow graph",
        "category": "graph_editing"
      }
    }
  ],
  "sequences": [
    {
      "name": "Anime Grass Shader Construction",
      "steps": [{"op": "op_015", "bindings": {"type": "noise"}}],
      "abstract": {
        "name": "Stylized Color Gradient Material with Fake Depth",
        "workflow_pattern": "graph_construction"
      }
    }
  ]
}
```

This enables knowledge transfer: a Blender tutorial's operations can inform equivalent workflows in Houdini, Unreal, Substance, or any other tool with similar capabilities.

## Architecture

```
src/visulize/
  server.py              # 28 MCP tools, thread pool, per-job locking
  storage.py             # Flat-file JSON with atomic writes
  config.py              # Presets, env vars, option resolution
  topic_index.py         # Heuristic technique deduplication
  operation_index.py     # Per-section operation accumulation
  process_registry.py    # Pipeline future + child process tracking
  work/
    models.py            # Job, Task, Section dataclasses (with retry logic)
    queue.py             # Task CRUD, state transitions, batch ops
    scheduler.py         # Dependency graph, cascading task spawning
    orchestrator.py      # Validation + normalization wrapper
    schemas.py           # Result schemas with LLM prompts per task type
  pipeline/
    runner.py            # Progressive two-phase pipeline + resume
    acquire.py           # yt-dlp download, faster-whisper transcription
    segment.py           # Scene detection, section merging
    extract.py           # FFmpeg keyframe extraction, deduplication
    ocr.py               # EasyOCR text extraction
    annotate.py          # Frame annotation rendering
    frame_ops.py         # Crop, grid split, composite operations
  export/
    documents.py         # knowledge.md + skill.md + compact/json export
    operations.py        # operations.json compilation
```

See [docs/architecture.md](docs/architecture.md) for detailed diagrams and the [docs/orchestrator-guide.md](docs/orchestrator-guide.md) for worker dispatch patterns.

## Dependencies

All local, all free:

- **yt-dlp** -- Video download from YouTube and other platforms
- **faster-whisper** -- Local speech-to-text (CTranslate2 backend)
- **PySceneDetect** -- Automatic scene boundary detection
- **OpenCV** -- Frame processing and analysis
- **Pillow** -- Image manipulation and annotation rendering
- **EasyOCR** -- Optical character recognition on frames
- **FFmpeg** -- Keyframe extraction (system dependency)
- **mcp** -- Model Context Protocol server framework

## License

MIT -- see [LICENSE](LICENSE).
