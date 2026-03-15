# Orchestrator Guide

How to efficiently process videos with Visulize using AI agent workers.

## Quick Start

```python
# 1. Submit a video
result = submit_video("https://youtube.com/watch?v=...", preset="detailed")
job_id = result["job_id"]

# 2. Wait for pipeline to produce tasks
status = get_job_status(job_id)
# status["status"] progresses: downloading → transcribing → segmenting → partial_ready → ready

# 3. Poll and claim tasks
tasks = poll_and_claim(job_id, limit=5, compact=True, agent_model="opus")

# 4. Process each task and submit results
for task in tasks["tasks"]:
    full_task = get_task(task["id"], job_id)
    result = process_task(full_task)  # your agent logic
    submit_result(task["id"], job_id, result)

# 5. Export when all tasks complete
export_artifacts(job_id)
```

## Worker Dispatch Patterns

### Single Agent (Simple)

One agent processes all tasks sequentially:

```
while True:
    tasks = poll_and_claim(job_id, limit=1)
    if not tasks["tasks"]:
        break
    task = tasks["tasks"][0]
    result = process(task)
    submit_result(task["id"], job_id, result)
```

### Parallel Workers (Recommended)

Dispatch multiple sub-agents, each claiming a batch of tasks:

```
# Orchestrator claims a batch
tasks = poll_and_claim(job_id, limit=10, compact=True, agent_model="sonnet")

# Dispatch to workers (5 tasks each)
for chunk in chunks(tasks["tasks"], 5):
    dispatch_worker(chunk, job_id)

# Workers process and submit results directly
```

**Batch sizing recommendations:**
- Short videos (<30 min, ~10 sections): 2-3 workers, 3-5 tasks each
- Medium videos (30-90 min, ~25 sections): 4-5 workers, 5-8 tasks each
- Long videos (2+ hours, ~45 sections): 5-6 workers, 8-16 tasks each

### Wave-Based Processing

Tasks spawn in waves as dependencies complete. An efficient orchestrator monitors waves:

```
Wave 1: analyze_frames + summarize_transcript (per section, parallel)
Wave 2: annotate_section (per section, parallel, needs Wave 1)
Wave 3: generate_variants + extract_section_operations (parallel)
Wave 4: consolidate_topics (single task, needs all Wave 2)
Wave 5: compile_summary → extract_knowledge (sequential)
Wave 6: compile_documents → export (sequential)
```

Between waves, poll for newly available tasks:

```
# After submitting all Wave 1 results:
status = get_job_status(job_id)
# Check status["tasks"]["pending"] for new tasks
new_tasks = poll_and_claim(job_id, limit=20)
```

## Progress Monitoring

### Job Status

```python
status = get_job_status(job_id)
# {
#   "job_id": "abc123",
#   "status": "ready",
#   "tasks": {
#     "total": 150, "pending": 30, "claimed": 5, "completed": 115, "failed": 0,
#     "by_type": {"analyze_frames": {"total": 46, "completed": 46, ...}, ...}
#   }
# }
```

### Task Search

```python
# Find all failed tasks
failed = search_tasks(job_id, status="failed")

# Find pending tasks of a specific type
pending = search_tasks(job_id, status="pending", task_type="annotate_section", compact=True)
```

## Recovery Procedures

### Stale Claims

Tasks claimed but never completed (agent crash, timeout) are automatically reverted to pending when you set `claim_timeout_minutes`:

```python
# Auto-revert claims older than 30 minutes
tasks = poll_and_claim(job_id, claim_timeout_minutes=30)
```

Or manually unclaim:

```python
unclaim_task(task_id, job_id)
batch_unclaim_tasks([id1, id2, id3], job_id)
```

### Failed Tasks

Tasks now auto-retry up to `max_retries` times (default 2). After all retries exhausted, the task is permanently failed.

To manually retry a failed task:

```python
revert_task(task_id, job_id)  # Resets to pending, clears retry count
```

### Pipeline Failures

If the video pipeline crashes mid-processing:

```python
# Check job status
status = get_job_status(job_id)
# status["status"] == "error"

# Resume from last completed stage
resume_pipeline(job_id)
```

### Job Cleanup

```python
# Delete a specific job and all its data
delete_job(job_id)

# Auto-clean ERROR jobs older than 30 days
cleanup_jobs(max_age_days=30)
```

## Task Type Reference

### Per-Section Tasks (Parallel)

| Type | Input | Output |
|------|-------|--------|
| `analyze_frames` | Keyframe images + transcript | Frame descriptions, annotations, detection flags |
| `summarize_transcript` | Section transcript | Concise summary |
| `annotate_section` | Frame analysis + summary | Combined section annotation |
| `generate_variants` | Section annotation | Frame variant suggestions |
| `analyze_variant` | Generated variant | Variant analysis |
| `extract_section_operations` | Section annotation | Per-section atomic operations |
| `analyze_node_graph` | Node graph frames | Mermaid diagram |
| `extract_code_blocks` | Code-containing frames | Extracted code with language |
| `extract_equations` | Equation-containing frames | LaTeX equations |

### Aggregation Tasks (Sequential)

| Type | Input | Output |
|------|-------|--------|
| `consolidate_topics` | All section annotations | Deduplicated technique index |
| `distill_chunk` | Group of ~10 section annotations | Chunk summary (pyramid only) |
| `compile_summary` | All topics + annotations | Synthesized overview |
| `extract_knowledge` | Compiled summary | Skill tree + abstract principles |
| `consolidate_operations` | All section operations | Merged operations catalog |
| `compile_documents` | Knowledge + operations | Final document structure |

## Configuration

### Presets

| Preset | Chunk Size | Frames | Whisper | Scene Threshold | Use Case |
|--------|-----------|--------|---------|----------------|----------|
| `fast` | 900s | 5 | tiny | 35.0 | Quick overview |
| `default` | 240s | 10 | base | 27.0 | Standard processing |
| `detailed` | 240s | 12 | small | 24.0 | Thorough analysis |
| `ultra` | 120s | 15 | medium | 20.0 | Maximum detail |

### Environment Variables

All configuration can be overridden via environment variables:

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

### Strict Validation

Enable strict mode to reject task results with missing required fields:

```python
submit_video(url, options={"strict_validation": True})
```

In strict mode, `submit_result` raises an error if the result doesn't match the expected schema. Without strict mode (default), validation warnings are logged but results are accepted.
