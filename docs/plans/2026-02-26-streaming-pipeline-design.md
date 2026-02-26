# Streaming Pipeline + Parallel Processing Design

**Goal:** Transform the sequential pipeline into a streaming architecture where agents begin processing sections while the pipeline still extracts later sections, with batch task claiming and concurrent sub-agent submission.

## Problem

The current pipeline blocks until all sections are extracted before spawning any agent tasks. A 2-hour video takes 10+ minutes of download/transcribe/segment/extract before the agent receives its first task. Agents process one task at a time, and the MCP server handles submissions sequentially.

## Architecture

### Streaming Pipeline (Producer Side)

The pipeline becomes a progressive producer that feeds chunks to the work queue as they become ready.

**Phase 0 — Low-res pre-scan (fast):**
1. Download a low-resolution copy of the video
2. Run scene detection on the low-res copy to identify rough chunk boundaries
3. Store rough chunks in the manifest

**Phase 1 — Per-chunk streaming:**
For each rough chunk, independently:
1. Extract the full-resolution segment for this chunk's time range
2. Transcribe this segment
3. Extract keyframes from this segment
4. Spawn a `REFINE_SCENES` task for this chunk

The pipeline spawns tasks as each chunk completes. Section 0's tasks appear while sections 5-19 are still being extracted.

### REFINE_SCENES Task

A new task type at the top of the cascade. The agent examines the rough chunk's keyframes and transcript, then decides whether the chunk contains one coherent section or should split into sub-sections.

- If the chunk is coherent: spawns one `analyze_frames` + `summarize_transcript` pair
- If the chunk needs splitting: spawns multiple pairs with adjusted boundaries

This makes the agent part of the segmentation process, correcting the rough low-res boundaries with full-resolution intelligence.

### Updated Cascade

```
REFINE_SCENES (per rough chunk — NEW)
    → analyze_frames + summarize_transcript (per section)
    → annotate_section (per section)
    → compile_summary (once — sync point, waits for ALL sections)
    → extract_skill (once)
    → abstract_knowledge (once)
    → compile_documents (once)
```

### Per-Task File Storage

Replace the single `work_log.json` with individual task files to eliminate write contention under concurrent access.

**Current:** `{job_dir}/work_log.json` — one file containing all tasks
**Proposed:** `{job_dir}/tasks/{task_id}.json` — one file per task

Operations:
- `save_task(task)` writes a single file
- `load_tasks(job_id)` globs `tasks/*.json`
- `claim` and `submit_result` touch only one file each

The `already_exists` guards in each scheduler method prevent duplicate spawning naturally. Two concurrent `evaluate` calls that both check "does annotate_section exist?" will both read the same task directory — one creates the task, the other finds it already exists.

### Batch Claim

New `batch_claim(task_ids, job_id)` operation. Claims multiple tasks atomically by writing all task files in sequence while holding a directory-level lock. This prevents two orchestrator agents from claiming the same tasks.

New MCP tool: `batch_claim_tasks(task_ids, job_id)` — returns list of claimed task payloads.

### Agent-Side Parallelism

```
Orchestrator Agent
    ├─ poll_work(job_id, limit=10)
    ├─ batch_claim_tasks(task_ids)
    ├─ spawn sub-agent(task_1) → submit_result(task_1)
    ├─ spawn sub-agent(task_2) → submit_result(task_2)
    ├─ spawn sub-agent(task_3) → submit_result(task_3)
    └─ wait, poll again
```

Sub-agents are stateless. Each receives the task context, processes it, and calls `submit_result` directly. The orchestrator handles only polling and dispatching.

### Sync Points

These tasks wait for ALL prior sections to complete before spawning:
- `compile_summary` — needs all `annotate_section` results
- `extract_skill` — needs `compile_summary`
- `abstract_knowledge` — needs `extract_skill`
- `compile_documents` — needs `abstract_knowledge`

Everything before `compile_summary` streams freely per-section.

## Changes Required

| Component | Change |
|-----------|--------|
| `models.py` | Add `REFINE_SCENES` task type |
| `storage.py` | Per-task file storage (`tasks/{id}.json`), backward-compatible `load_tasks` |
| `queue.py` | Add `batch_claim()`, update `claim`/`submit_result` for per-task files |
| `scheduler.py` | Handle `REFINE_SCENES` completion → spawn analyze + summarize pairs |
| `runner.py` | Split into `StreamingPipeline` with per-chunk processing |
| `pipeline/acquire.py` | Add low-res download option, segment-level transcription |
| `server.py` | Add `batch_claim_tasks` MCP tool |
| Tests | Streaming pipeline tests, concurrent submission tests, batch claim tests |

## What Does NOT Change

- The cascade logic from `annotate_section` onward — same dependency graph
- The `submit_result` MCP tool — sub-agents use it as-is
- The export pipeline — reads completed task data regardless of how tasks were processed
- The `poll_work` tool — already returns multiple pending tasks
