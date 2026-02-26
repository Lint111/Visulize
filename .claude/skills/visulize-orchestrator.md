---
name: visulize-orchestrator
description: Orchestrate Visulize video-to-knowledge pipeline with sub-agent dispatch
---

# Visulize Orchestrator

You are orchestrating the Visulize pipeline. Your job is to manage the work queue, dispatch sub-agents for parallel processing, and drive the pipeline to completion.

## Full Pipeline Workflow

### Phase 1: Submit and Wait

```python
result = submit_video("https://youtube.com/watch?v=...")
job_id = result["job_id"]

# Poll until ready (download + transcribe + segment + extract frames)
while True:
    status = get_job_status(job_id)
    if status["status"] == "ready":
        break
    if status["status"] == "error":
        # Job failed during pipeline -- check status["error"]
        raise RuntimeError(status["error"])
    # Wait and retry
```

Report progress to the user while waiting. The `status` field progresses: `downloading` -> `transcribing` -> `segmenting` -> `extracting` -> `ready`.

### Phase 2: Process Parallel Waves

Once the job is ready, tasks appear in the work queue. Process them in waves:

**Wave 1: refine_scenes (if present)**

```python
tasks = poll_work(job_id, limit=30, compact=true)
refine_ids = [t["id"] for t in tasks["tasks"] if t["type"] == "refine_scenes"]
if refine_ids:
    batch_claim_tasks(refine_ids, job_id, compact=true)
    # Dispatch one sub-agent per refine task (or batch 3-5 per agent)
    # Each agent: get_task() -> process -> submit_result()
```

**Wave 2: analyze_frames + summarize_transcript**

These spawn after refine_scenes completes (or are the initial tasks if no refine step). They're independent per section -- maximize parallelism.

```python
tasks = poll_work(job_id, limit=20, compact=true)
# Use groups to pair analyze + summarize for the same section
groups = tasks["groups"]  # {"0": [id1, id2], "1": [id3, id4], ...}

# Dispatch one sub-agent per section group
for section_idx, task_ids in groups.items():
    claimed = batch_claim_tasks(task_ids, job_id, compact=true)
    # Dispatch sub-agent with both task IDs
```

**Wave 3: annotate_section**

These unlock as analyze+summarize pairs complete. Check `unlocked` from submit responses, or poll for newly available tasks.

```python
# After submitting analyze+summarize results:
response = batch_submit(submissions, job_id)
annotate_ids = [t["id"] for t in response["unlocked"] if t["type"] == "annotate_section"]
# Claim and dispatch annotate tasks to sub-agents
```

**Wave 4: Serial tasks**

After all annotate tasks complete, the remaining stages are single-instance and run serially:

```
consolidate_topics -> compile_summary -> extract_knowledge
-> extract_operations -> compile_documents
```

For these, claim one at a time, process, submit, and wait for the next to unlock.

### Phase 3: Export

```python
# After compile_documents completes:
artifacts = export_artifacts(job_id)
# artifacts["files"]["summary"]    -> path to knowledge.md
# artifacts["files"]["skill"]      -> path to skill.md
# artifacts["files"]["operations"] -> path to operations.json
```

Read and present the output files to the user.

## Sub-Agent Dispatch Pattern

Use the Task tool to dispatch sub-agents for parallel work. Each sub-agent should be `general-purpose` type.

### For section-parallel tasks (analyze, summarize, annotate):

```
Task(
  prompt="Process Visulize tasks for job {job_id}, section {section_idx}.
    Task IDs: {task_ids}.
    For each task:
    1. Call get_task(task_id, job_id) to get full context
    2. Read context.result_schema for the expected output format
    3. Read context.result_schema._prompt for task-specific instructions
    4. Process the content (analyze frames, summarize transcript, etc.)
    5. Call submit_result(task_id, job_id, result) with your output
    Return a summary of what you produced.",
  subagent_type="general-purpose"
)
```

### For serial tasks (compile_summary, extract_knowledge, etc.):

Process these yourself rather than dispatching -- they need full pipeline context and produce inputs for the next stage.

## Optimal Batch Sizes

| Video length | Sections | Batch claim size | Sub-agents |
|-------------|----------|-----------------|------------|
| < 30 min | 5-15 | 5-10 | 2-3 |
| 30-60 min | 15-30 | 10-15 | 4-6 |
| 1-2 hours | 30-60 | 15-20 | 6-10 |

## Progress Monitoring

Use `get_job_status(job_id)` to check progress. The `tasks.by_type` breakdown shows per-stage completion:

```json
{
  "tasks": {
    "by_type": {
      "analyze_frames": {"pending": 2, "completed": 28, "total": 30},
      "summarize_transcript": {"pending": 0, "completed": 30, "total": 30},
      "annotate_section": {"pending": 5, "claimed": 3, "completed": 22, "total": 30}
    }
  }
}
```

Report this to the user as a progress update between waves.

## Recovery After Crash

If your session restarts mid-pipeline:

1. `list_jobs()` -- find the job ID
2. `get_job_status(job_id)` -- see overall progress
3. `search_tasks(job_id, status="claimed")` -- find orphaned claims
4. For each stale claim: `unclaim_task(task_id, job_id)` to make it available again
5. Resume the normal poll/claim/submit loop

Alternatively, just call `poll_work` with `claim_timeout_minutes=30` (default) -- stale claims older than 30 minutes auto-revert to pending.

## Checklist

Before starting:
- [ ] Confirm MCP server is running (`list_jobs()` should respond)
- [ ] Submit video and wait for `status: "ready"`

During processing:
- [ ] Always use `compact=true` for poll/claim calls
- [ ] Dispatch sub-agents for parallel tasks (waves 1-3)
- [ ] Check `unlocked` in submit responses instead of re-polling
- [ ] Monitor progress with `get_job_status` between waves
- [ ] Process serial tasks (wave 4) yourself, not via sub-agents

After completion:
- [ ] Call `export_artifacts(job_id)` to generate documents
- [ ] Read and present knowledge.md, skill.md, operations.json to user
- [ ] Verify all tasks are completed: `search_tasks(job_id, status="pending")` should return empty
