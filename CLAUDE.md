# CLAUDE.md

## Project Overview

**Visulize** -- A local MCP server that transforms videos into structured knowledge for AI agents. No paid APIs, no subscriptions, all processing runs locally.

## Quick Start

```bash
cd ~/Github/Visulize
uv sync                    # install deps
uv run pytest tests/ -v    # run tests (~840 tests)
uv run python -m visulize  # start MCP server (stdio transport)
```

## Architecture

MCP server with async work queue. Background thread pool handles download/transcribe/segment/extract. Agent consumes tasks via poll/claim/submit cycle. Cascading dependencies auto-spawn downstream tasks through a 10-stage pipeline.

Built-in executor (`work/executor.py`): with `auto_execute="claude"|"codex"` (job option, env `VISULIZE_AUTO_EXECUTE`, or the `run_job` tool) a `JobAutoRunner` thread runs that same poll/claim/submit cycle in-process — each task becomes a prompt from its schema + context, goes to `claude -p` / `codex exec`, the JSON is validated and submitted (invalid results go through `fail` and retry), and the job's artifacts are exported when the last task completes. `rerun_stage` replaces a finished stage (extract_knowledge, extract_operations, consolidate_operations, compile_documents) and its dependents with freshly spawned tasks, archiving the old ones to `superseded_tasks.json`. `resume_job` continues a failed or interrupted video job from its last finished step.

Distillation (`distill.py`): `distill_collection` merges many finished jobs into one agent skill — gather source cards → LLM catalog (map-reduce, every example cites a source) → LLM composition → deterministic render that drops unbacked citations and links. Output: `data/synthesis/<slug>/skill/` (SKILL.md + references/) plus synthesis.md for search_knowledge.

### Pipeline stages (in dependency order)

```
refine_scenes → analyze_frames + summarize_transcript → annotate_section
→ consolidate_topics → compile_summary → extract_knowledge
→ extract_operations → compile_documents → export
```

## Key Files

| File | Purpose |
|------|---------|
| `src/visulize/server.py` | MCP tools, thread pool, per-job locking, auto-runner registry |
| `src/visulize/work/executor.py` | Built-in executor: prompt build, claude/codex backends, JobAutoRunner |
| `src/visulize/distill.py` | Multi-job distillation into one agent skill (also `python -m visulize.distill`) |
| `src/visulize/storage.py` | Flat-file JSON with atomic writes, JSON error recovery |
| `src/visulize/work/queue.py` | Task CRUD, state transitions, batch ops |
| `src/visulize/work/scheduler.py` | Dependency graph, cascading task spawning |
| `src/visulize/work/schemas.py` | Result schemas with LLM prompts per task type |
| `src/visulize/work/models.py` | Job, Task, Section, TaskType dataclasses |
| `src/visulize/pipeline/` | acquire, segment, extract, ocr, annotate |
| `src/visulize/export/documents.py` | knowledge.md + skill.md compilation |
| `src/visulize/export/operations.py` | operations.json compilation (domain + abstract) |
| `src/visulize/topic_index.py` | Heuristic technique name deduplication |

## Dependencies (all local, all free)

yt-dlp, faster-whisper, PySceneDetect, OpenCV, Pillow, EasyOCR, FFmpeg (system)

## Configuration

| Env Variable | Default | Purpose |
|-------------|---------|---------|
| `VISULIZE_DATA_DIR` | `./data` | Job data directory |
| `VISULIZE_MAX_WORKERS` | `8` | Background pipeline threads |
| `VISULIZE_AUTO_EXECUTE` | unset | `claude`/`codex`: server executes tasks itself |
| `VISULIZE_EXECUTOR_MODEL` / `_CONCURRENCY` / `_TIMEOUT` | CLI default / `4` / `900` | Executor tuning |

## Tests

```bash
uv run pytest tests/ -v           # all tests
uv run pytest tests/test_server.py -v  # server handler tests only
```

## Conventions

- Flat-file JSON storage with atomic writes (tempfile + os.replace)
- Per-job threading locks (`Storage.job_lock`, re-entrant) for all state mutations; `WorkQueue` methods take it themselves
- A running pipeline holds `.pipeline.lock` in its job directory (`pipeline_claim`), so another server process never treats it as stale
- Subprocess calls have explicit timeouts (300s-7200s)
- JSON deserialization wrapped with error recovery (returns defaults, never crashes)
- Task schemas include `_prompt` directives guiding agent output
- Export layer normalizes multiple agent output variations
