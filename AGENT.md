# AGENT.md -- Visulize MCP Integration Guide

This file teaches AI agents how to interact with the Visulize MCP server. If you have access to Claude Code skills, use `visulize-orchestrator` for pipeline management and `visulize-worker` for task processing.

## What Visulize Does

Visulize transforms video tutorials into structured knowledge through a 10-stage cascading task pipeline. You submit a video, it downloads/transcribes/segments automatically, then creates a work queue of tasks for you to process. Your job is to claim tasks, analyze the content, and submit structured results. The server handles all dependency resolution and downstream task spawning.

## Pipeline Stages

```
submit_video ──► [automatic: download, transcribe, segment, extract frames]
                                        │
                                        ▼
Wave 1 (parallel):    analyze_frames + summarize_transcript  (per section)
                                        │
Wave 2 (parallel):    annotate_section  (per section, needs both above)
                                        │
Wave 3 (single):      consolidate_topics  (needs all annotations)
                                        │
Wave 4 (serial):      compile_summary ──► extract_knowledge
                       ──► extract_operations ──► compile_documents
                                        │
                                        ▼
                      export_artifacts ──► knowledge.md + skill.md + operations.json
```

Waves 1-2 are parallelizable across sections. Waves 3-4 are serial single-instance tasks.

## MCP Tools Quick Reference

### Job lifecycle
| Tool | Purpose |
|------|---------|
| `submit_video(url_or_path, options?, force_new?)` | Start processing. Returns `job_id`. A video that already has a job returns that job (`existing_job: true`) unless `force_new=true`. |
| `get_job_status(job_id)` | Check progress. Wait for `status: "ready"`. |
| `list_jobs()` | List all jobs with status. |

### Work queue (core loop)
| Tool | Purpose |
|------|---------|
| `poll_work(job_id, limit?, compact?, claim_timeout_minutes?)` | Get pending tasks. Use `compact=true`. |
| `poll_and_claim(job_id, limit?, compact?)` | Poll + claim atomically. |
| `claim_task(task_id, job_id, compact?)` | Claim one task. |
| `batch_claim_tasks(task_ids, job_id, compact?)` | Claim multiple atomically. |
| `get_task(task_id, job_id, compact?)` | Fetch full task context. |
| `search_tasks(job_id, status?, task_type?, section_index?, task_id?)` | Filter tasks. |

### Submission
| Tool | Purpose |
|------|---------|
| `submit_result(task_id, job_id, result)` | Complete a task. Check `unlocked` in response. |
| `batch_submit(submissions, job_id)` | Submit multiple results at once. |
| `fail_task(task_id, job_id, reason)` | Mark task as permanently failed. |

### Recovery
| Tool | Purpose |
|------|---------|
| `unclaim_task(task_id, job_id)` | Revert claimed task to pending. |
| `release_task(task_id, job_id, permanent?, reason?)` | Release or fail a task. |

### Utilities
| Tool | Purpose |
|------|---------|
| `get_manifest(job_id)` | Get video sections, timestamps, frame paths. |
| `annotate_frame(frame_path, annotations)` | Draw visual annotations on a frame. |
| `run_ocr(frame_path)` | Extract text from a frame image. |
| `export_artifacts(job_id)` | Generate final documents. |

## Task Lifecycle

```
PENDING ──claim──► CLAIMED ──submit_result──► COMPLETED ──► spawns downstream
                      │                                      tasks automatically
                      ├──unclaim──► PENDING (retry)
                      └──fail────► FAILED (terminal)
```

- Claim timeout: 30 minutes by default. Stale claims auto-revert to pending.
- Dependencies: Tasks only appear in `poll_work` when all their dependencies are completed.
- Cascading: `submit_result` returns an `unlocked` field listing newly available tasks. No polling needed between stages.

## Result Schema Contract

Every task's context includes `result_schema` -- the exact JSON structure you must return. This is the contract between your output and the export code.

```
task.context["result_schema"]  -->  your result must match this shape
task.context["result_schema"]["_prompt"]  -->  instructions for how to approach the task
```

If your result doesn't match the schema, the export will fall back to defaults and produce empty or incorrect documents.

## Rules

1. **Always use `compact=true`** when polling or claiming in bulk. Full payloads can exceed 100KB per batch.
2. **Read `result_schema` before processing.** It defines both the expected output shape and the `_prompt` with task-specific instructions.
3. **Check `unlocked` after every submit.** It tells you exactly what tasks became available -- no polling needed.
4. **Distribute frame_paths in refine_scenes.** If you split a chunk into sub-sections, each sub-section must reference its relevant frames. The scheduler will auto-redistribute if you omit them, but it's imprecise.
5. **Use `batch_submit` for paired tasks.** Submit analyze_frames + summarize_transcript together to get annotate_section unlocked in one call.
6. **Never submit malformed results.** Match the schema exactly. Wrong nesting (e.g., `summary: "text"` instead of `summary: {text: "..."}`) causes silent export failures.

## Anti-Patterns

| Don't | Do instead |
|-------|------------|
| Poll without `compact=true` | `poll_work(job_id, compact=true)` -- 50-100x smaller response |
| Claim tasks one at a time | `batch_claim_tasks([ids], compact=true)` -- single lock, single call |
| Poll after every submit | Check `response["unlocked"]` -- it lists spawned tasks |
| Ignore `_prompt` in schema | Read it -- it contains critical task-specific instructions |
| Submit empty `techniques_observed` | Extract concrete technique names -- they feed the topic index |
| Let claimed tasks sit idle | Claim timeout is 30 min -- process or unclaim |

## Configuration

| Environment Variable | Default | Description |
|---------------------|---------|-------------|
| `VISULIZE_DATA_DIR` | `./data` | Job data directory |
| `VISULIZE_MAX_WORKERS` | `8` | Background pipeline thread pool size |
