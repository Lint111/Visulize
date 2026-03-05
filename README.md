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
                                    ▼
                              Annotate sections
                                    │
                                    ▼
                              Consolidate topics
                                    │
                                    ▼
                              Compile summary
                                    │
                                    ▼
                              Extract knowledge (skill + abstract)
                                    │
                                    ▼
                              Extract operations (domain + abstract)
                                    │
                                    ▼
                              Compile documents ──► Export artifacts
```

The server manages the work queue. An AI agent (Claude, GPT, etc.) connects via MCP, polls for tasks, claims them, processes them, and submits results. The scheduler automatically spawns downstream tasks as dependencies complete.

## Install

Requires Python 3.11+, FFmpeg, and a CUDA GPU (optional, for faster Whisper transcription).

```bash
git clone https://github.com/Lint111/Visulize.git
cd Visulize
uv sync           # or: pip install -e ".[dev]"
```

## Usage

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
submit_video("https://youtube.com/watch?v=...")   # starts background processing
get_job_status("job_id")                           # check progress
poll_and_claim("job_id", limit=5)                  # get and claim available tasks
submit_result("task_id", "job_id", {...})           # submit completed work
export_artifacts("job_id")                          # generate final documents
```

### Run tests

```bash
uv run pytest tests/ -v
```

## MCP Tools (26)

| Tool | Description |
|------|-------------|
| `submit_video` | Start background video processing (YouTube URL or local file) |
| `get_job_status` | Check processing progress and task counts |
| `list_jobs` | List all tracked jobs with status |
| `poll_work` | Get pending tasks with satisfied dependencies |
| `claim_task` | Claim a single task for processing |
| `batch_claim_tasks` | Claim multiple tasks atomically |
| `poll_and_claim` | Poll + claim in one atomic call |
| `submit_result` | Submit completed work, triggers downstream tasks |
| `batch_submit` | Submit multiple results at once |
| `batch_submit_from_file` | Submit multiple results from a JSON file in the data directory |
| `unclaim_task` | Release a claimed task back to pending |
| `batch_unclaim_tasks` | Release multiple claimed tasks back to pending |
| `release_task` | Release with option to permanently fail |
| `revert_task` | Revert a completed task to pending, clearing its result |
| `fail_task` | Mark a task as permanently failed |
| `get_task` | Get full task details by ID |
| `search_tasks` | Search/filter tasks by type, status, section |
| `get_manifest` | Get video metadata and section breakdown |
| `annotate_frame` | Draw visual annotations on a keyframe |
| `crop_frame` | Crop a rectangular region from a frame |
| `grid_split_frame` | Split a frame into a grid of tiles |
| `composite_frame` | Apply a chain of visual operations to a frame |
| `run_ocr` | Extract text from a frame image |
| `export_artifacts` | Compile final knowledge/skill/operations documents |
| `cancel_job` | Cancel a running pipeline and kill child processes |
| `server_health` | Check server health: active pipelines and uptime |

## Task Pipeline

The scheduler manages a 10-stage cascading pipeline:

1. **refine_scenes** -- Split rough video chunks into logical sub-sections
2. **analyze_frames** -- Visual analysis of keyframes per section
3. **summarize_transcript** -- Concise transcript summaries per section
4. **annotate_section** -- Combine visual + transcript analysis (requires #2 + #3)
5. **consolidate_topics** -- Merge duplicate topics across sections (requires all #4)
6. **compile_summary** -- Synthesize all annotations into overview (requires #5)
7. **extract_knowledge** -- Extract skill tree + abstract principles (requires #6)
8. **extract_operations** -- Extract atomic operations with abstract layer (requires #7)
9. **compile_documents** -- Generate final export documents (requires #8)

Each stage auto-spawns the next when its dependencies complete.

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
      "steps": ["op_015", "op_016", "op_018", "..."],
      "abstract": {
        "name": "Stylized Color Gradient Material with Fake Depth",
        "workflow_pattern": "graph_construction"
      }
    }
  ]
}
```

This enables knowledge transfer: a Blender tutorial's operations can inform equivalent workflows in Houdini, Unreal, Substance, or any other tool with similar capabilities.

## Configuration

| Environment Variable | Default | Description |
|---------------------|---------|-------------|
| `VISULIZE_DATA_DIR` | `./data` | Directory for job data storage |
| `VISULIZE_MAX_WORKERS` | `8` | Max concurrent background pipeline threads |

Pipeline options (per-job, passed to `submit_video`):

| Option | Default | Description |
|--------|---------|-------------|
| `whisper_model` | `base` | Whisper model size (base/small/medium/large) |
| `scene_threshold` | `27.0` | Scene detection sensitivity |
| `max_frames` | `10` | Max keyframes per section |
| `chunk_seconds` | `240` | Chunk duration for progressive download (seconds) |
| `preset` | — | Named quality preset: `fast`, `default`, `detailed`, `ultra` |

## Architecture

```
src/visulize/
  server.py              # 18 MCP tools, thread pool, per-job locking
  storage.py             # Flat-file JSON with atomic writes
  topic_index.py         # Heuristic technique deduplication
  work/
    models.py            # Job, Task, Section dataclasses
    queue.py             # Task CRUD, state transitions, batch ops
    scheduler.py         # Dependency graph, cascading task spawning
    schemas.py           # Result schemas with LLM prompts per task type
  pipeline/
    runner.py            # Download/transcribe/segment orchestration
    acquire.py           # yt-dlp download, faster-whisper transcription
    segment.py           # Scene detection, section merging
    extract.py           # FFmpeg keyframe extraction, deduplication
    ocr.py               # EasyOCR text extraction
    annotate.py          # Frame annotation rendering
  export/
    documents.py         # knowledge.md + skill.md compilation
    operations.py        # operations.json compilation
    summary.py           # Legacy summary export
    instructions.py      # Legacy instructions export
    skill.py             # Legacy skill export
```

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
