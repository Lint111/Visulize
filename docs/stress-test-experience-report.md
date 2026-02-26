# Visulize Pipeline Stress Test: Experience Report

**Date:** 2026-02-26
**Video:** "Creating Procedural Anime Grass in Blender | Comfee Mug" (2h 9m livestream)
**Job ID:** `5c619f188af9`
**Final status:** 180/181 tasks completed, 1 stale claim, 0 failed

---

## Pipeline Overview

The full cascade for a 2-hour video:
```
21 refine_scenes → ~80 analyze+summarize pairs → ~50 annotate_sections
→ 1 compile_summary → 1 extract_skill → 1 abstract_knowledge → 1 compile_documents
= 181 total tasks
```

## What Worked Well

### 1. Cascade dependency model is solid
The producer-consumer work queue with dependency tracking works correctly. Tasks only become available when their upstream dependencies complete. The cascade unfolds naturally: refine_scenes → analyze/summarize → annotate → compile stages. No race conditions observed in task state transitions.

### 2. Batch claiming prevents contention
`batch_claim_tasks` is a good primitive. Being able to atomically claim 10-20 tasks at once prevents the overhead of individual claim round-trips and avoids contention between parallel agents.

### 3. Haiku model for downstream tasks
Using haiku-tier agents for analyze/summarize/annotate tasks was the right call. These tasks are formulaic (read context, produce structured output) and don't need frontier-model reasoning. This kept cost and latency down significantly.

### 4. Task isolation
Each task has a clean contract: input context, expected output format. Sub-agents can work independently without shared state. This maps perfectly to parallel dispatch.

---

## Points of Friction

### 1. MCP output size explosions (CRITICAL)
**The single biggest friction point.** `poll_work`, `batch_claim_tasks`, and `get_task` regularly returned 90K-170K character responses that exceeded Claude's tool output limits. These got auto-saved to disk files, requiring extra steps to read and parse them.

**Root cause:** Task payloads include the full context (transcript text, frame paths, accumulated annotations) in every response. A single `batch_claim_tasks` call for 15 tasks returns ALL their context inline.

**Impact:** 30-40% of orchestrator turns were spent dealing with oversized outputs — reading saved files, extracting IDs with Python scripts, parsing JSON to find what we need.

**Suggested fixes:**
- Add a `compact=true` parameter to `poll_work` and `batch_claim_tasks` that returns only task IDs, types, and section indices (no payload). The orchestrator can then call `get_task` selectively for only the tasks it needs context for.
- Add pagination: `poll_work(limit=5, offset=0)` already has `limit`, but even 5 tasks can be huge. Consider a `fields` parameter to control which fields are returned.
- Return task IDs separately from task payloads. The claim operation should return `{"claimed": ["id1", "id2", ...]}` and let the caller fetch details on demand.

### 2. No way to list claimed tasks
Once tasks are claimed, there is no `list_claimed_tasks(job_id)` endpoint. If the orchestrator loses track of claimed task IDs (e.g., context compaction, session restart), there is no way to discover them again.

**Impact:** We had 16 tasks claimed in a previous context window that were impossible to rediscover without grep-searching the JSONL transcript file. This took 20+ minutes of detective work.

**Suggested fix:** Add `list_tasks(job_id, status="claimed")` or include claimed task IDs in `get_job_status` response.

### 3. No task search/filter endpoint
There's no way to query tasks by type, section_index, or status. The only way to find a specific task is to know its ID. When debugging the pipeline, you end up doing things like "which annotate_section task handles section 1200?" and there's no API for that.

**Suggested fix:** Add `search_tasks(job_id, type="annotate_section", section_index=1200, status="claimed")`.

### 4. Empty section handling
Sections 1600-1602 had empty transcripts and no frame paths — artifacts of the video chunking process where chunk 16 was split but produced no content for sub-sections. The pipeline still created analyze+summarize+annotate tasks for these empty sections, generating unnecessary work.

**Suggested fix:** Either skip task creation for empty sections during refine_scenes, or auto-complete them with a "no content" marker.

### 5. Context loss across session boundaries
When Claude's context window compacts or a session restarts, all in-flight state is lost. The orchestrator had to reconstruct:
- Which tasks were claimed but not dispatched
- Which sub-agents were running and what they were working on
- What task IDs map to what sections

**This is partly a Claude limitation, not Visulize's fault**, but the pipeline design can help by making state recoverable (see fix for #2 above).

### 6. `compile_summary` only covers sections 0-600
The first `compile_summary` task only received annotated sections 0-600 (the first batch completed). Later annotate_sections for 700-2001 fed into downstream tasks but it's unclear if the final compile_documents incorporated all of them or just the first compile_summary's scope.

**Suggested fix:** Make compile_summary wait for ALL annotate_sections to complete before becoming available, or support incremental compilation.

### 7. No progress visibility per-stage
`get_job_status` returns aggregate counts (pending/claimed/completed/failed) but doesn't break down by task type. During orchestration, the most useful question is "how many annotate_sections are done vs pending?" not "how many of the 181 total tasks are done?"

**Suggested fix:** Add per-type breakdowns to `get_job_status`:
```json
{
  "by_type": {
    "refine_scenes": {"completed": 21, "total": 21},
    "analyze_frames": {"completed": 38, "pending": 2, "total": 40},
    ...
  }
}
```

---

## Parallelism and Speed Improvements

### 1. Decouple claiming from context fetching
The biggest parallelism bottleneck is that claiming returns full payloads. If claiming just returned IDs, the orchestrator could:
1. Batch-claim 20 tasks in one call (tiny response)
2. Fan out 20 parallel `get_task` calls (each moderate-sized)
3. Dispatch agents as each context arrives

Currently step 1 returns a 170K response that has to be parsed before any agents can start.

### 2. Pre-dispatch task grouping hints
The pipeline knows which tasks are logically related (e.g., analyze + summarize for the same section). If `poll_work` returned grouping hints, the orchestrator could dispatch paired tasks to the same agent, reducing overhead.

**Example:** `{"groups": [{"section": 700, "tasks": ["analyze_id", "summarize_id"]}, ...]}`

### 3. Webhook/callback on task completion
Currently the orchestrator must poll to discover newly available tasks. A callback mechanism (`on_task_complete(job_id, callback_url)`) would eliminate polling delays and let the orchestrator dispatch the next wave immediately.

### 4. Agent-side cascading
Instead of the orchestrator polling after each wave, let agents themselves trigger downstream work. When an agent submits an analyze+summarize result, the server could auto-claim and return the now-unblocked annotate_section task in the same response:

```json
// submit_result response
{
  "submitted": "analyze_abc123",
  "unlocked": [{"id": "annotate_xyz", "type": "annotate_section", "auto_claimed": true}]
}
```

This would eliminate entire orchestrator polling rounds and let agents chain directly.

### 5. Streaming task availability
For long videos with many chunks, tasks become available in waves as upstream processing completes. A streaming/SSE endpoint that pushes newly available tasks would be far more efficient than repeated `poll_work` calls.

### 6. Reduce cascade depth
The current 7-stage cascade means a section must pass through 7 serial stages even if later stages are fast. Consider:
- Merge `analyze_frames` + `summarize_transcript` into a single `process_section` task (they're always dispatched together anyway)
- Merge `extract_skill` + `abstract_knowledge` + `compile_documents` into a single `compile_final` task

This would reduce the cascade from 7 stages to 4: `refine → process → annotate → compile`

### 7. Parallel compile stages
`compile_summary`, `extract_skill`, `abstract_knowledge`, and `compile_documents` all run sequentially. If `extract_skill` and `abstract_knowledge` don't depend on `compile_summary`, they could run in parallel from the annotated sections.

---

## Quantitative Summary

| Metric | Value |
|--------|-------|
| Total tasks | 181 |
| Completed | 180 |
| Failed | 0 |
| Stale claimed | 1 |
| Agent dispatch waves | ~8 |
| Sub-agents spawned | ~20 |
| Orchestrator sessions | 2 (context compaction boundary) |
| Time lost to MCP output parsing | ~30-40% of orchestrator turns |
| Time lost to recovering lost state | ~20 minutes (16 orphaned tasks) |
| Empty/wasted tasks | 6 (sections 1600-1602, analyze+summarize pairs) |

---

## Output Quality Issues (knowledge.md & skill.md)

### Issue 1: Schema Mismatch — Agent Results vs Export Code (CRITICAL)

The export code (`documents.py`) expects specific result schemas, but there are **no prompt templates or schema contracts** telling agents what format to return. Agents invented their own schemas, and the export code silently fell through to empty defaults.

**Concrete mismatches:**

| Task | Export expects | Agent returned | Result |
|------|--------------|----------------|--------|
| `compile_summary` | `result.compiled_summary` (string) | `result.summary.overview` (nested dict) | "No summary available." in both docs |
| `extract_skill` | `result.skill_name`, `result.skill_tree`, `result.steps` | `result.skills` (flat list of 8 skills) | "No steps extracted." in skill.md |
| `abstract_knowledge` | `result.core_principles`, `result.design_patterns`, `result.optimization_strategies` | `result.knowledge` (flat list of 10 items) | No principles/patterns/strategies rendered |
| `compile_documents` | N/A (export reads context, not result) | `result.documents` (tutorial_guide dict) | Result is wasted, never used |

**Impact:** The overview, skill breakdown, principles, patterns, and strategies sections are all empty or say "No X available." The only useful content comes from the per-section summaries from `annotate_section`, which use simpler schemas.

### Issue 2: 60% of Sections Have No Images

Out of ~50 sections, only the first 7 chunks (sections 0-600) have keyframe images. **All sections 700+ have empty `frame_paths` arrays.**

**Root cause:** The `refine_scenes` agent inconsistently propagated frame paths. Chunks 0-6 distributed their 3 parent keyframes across sub-sections. Chunks 7-20 returned `frame_paths: []` for their sub-sections, losing all visual context.

**Evidence:**
- Chunks 0-6: sub-sections have 1-3 frames each (properly distributed from parent's 3 keyframes)
- Chunks 7-20: all sub-sections have 0 frames (agent didn't include `frame_paths` in result)
- This means 33+ sections in knowledge.md have no visual evidence at all

### Issue 3: Redundant/Identical Keyframes

The 3 keyframes per chunk are extracted at evenly-spaced timestamps. For chunks with slow visual changes (e.g., title card visible for 60+ seconds), multiple keyframes capture nearly identical frames.

**Evidence:**
- Section 000: `frame_000.png` and `frame_001.png` are both the "Today's Stream" title card with mascot — virtually identical
- Sections 1 and 2 both reference `sections/000/keyframes/frame_001.png` — exact same image
- Sections 300 and 301 both reference `sections/003/keyframes/frame_000.png` — same image

**Root cause:** Fixed 3-frame extraction with even spacing doesn't account for visual similarity. No deduplication step exists.

### Issue 4: Shared Frames Across Sub-Sections

After `refine_scenes` splits a chunk into sub-sections, all sub-sections share frames from the same pool of 3 chunk-level keyframes. With 4-5 sub-sections per chunk, frame reuse is unavoidable.

**Example:** Chunk 5 has 5 sub-sections (500-504) but only 3 frames. Sections 501 and 503 share `frame_001.png`. Section 502 and 503 both have `frame_001.png`.

### Issue 5: Empty Sections in Output

Sections 1600-1602 appear in knowledge.md with "No transcript content available" — pipeline artifacts from chunk segmentation that should have been filtered.

### Issue 6: Sections Are Description-Only, Not Analytical

The section content in knowledge.md is purely descriptive summarization ("The speaker discusses...") rather than analytical extraction. No key_points, techniques, or visual analysis appear in the per-section detail — just flat paragraphs.

**Root cause:** The `_get_summary_text()` function retrieves `summary.text` or `summary.summary`, but the annotate/summarize agents returned the summary text directly without structured key_points or techniques fields, so the export code's key_points/techniques loops produce nothing.

### Issue 7: skill.md Is Nearly Empty

The skill.md file has:
- "No summary available." (schema mismatch)
- "No steps extracted." (schema mismatch)
- Evidence section only lists frames for sections 0-600 (frame_paths empty for the rest)
- No skill breakdown, no techniques, no transferable concepts

This is a direct consequence of Issues 1 and 2 compounding.

### Issue 8: No Section Titles in Headings

All section headings in knowledge.md default to "Section {N}" (e.g., "### Section 700") because `_section_title()` couldn't find a `section_topic` or `section_title` in the agent results. The annotate agents returned titles in different field names.

### Issue 9: No Timestamp Labels

No sections show timestamp ranges (e.g., "### Section 500 (12:30-15:45)") because `_timestamp_label()` looks for `summary.timestamp_range` but the summarize agents didn't always include this field, or it's nested differently.

### Issue 10: compile_documents Result Is Wasted

The `compile_documents` agent produced a well-structured `result.documents` containing a full tutorial guide with sections, skills, and knowledge base. But `export_artifacts()` ignores the result entirely — it reads from `compile_documents.context` (the inputs) not `compile_documents.result` (the output).

---

## Root Cause Analysis

All output quality issues trace back to **two fundamental problems:**

1. **No schema contracts between agents and export code.** The export code (`documents.py`) expects specific JSON structures (`compiled_summary`, `skill_tree`, `core_principles`, etc.) but nothing tells agents what schema to use. Each task type needs a formal result schema — either enforced by validation or communicated via prompt templates in the task context.

2. **Frame path propagation breaks at refine_scenes boundary.** The `_spawn_from_refined()` method correctly reads `sub.get("frame_paths", [])` from the refine result, but the refine agent inconsistently includes frame_paths. Chunks 0-6 distributed frames; chunks 7-20 didn't. The system needs either: (a) automatic frame redistribution in the scheduler when agents omit frame_paths, or (b) per-sub-section keyframe extraction after refinement.

---

## Recommendations Priority

### Output Quality (highest impact)

1. **Add result schema contracts** — define expected JSON schemas per task type, include them in task context so agents know what to return. Add validation on `submit_result` to warn on schema violations.
2. **Make export code schema-resilient** — `documents.py` should try multiple field name patterns (e.g., `compiled_summary` OR `summary.overview`) to handle agent schema variation gracefully.
3. **Auto-redistribute parent frame_paths** — when `_spawn_from_refined()` finds empty `frame_paths` in a sub-section, fall back to distributing the parent chunk's frames evenly.
4. **Add frame deduplication** — compare keyframes by perceptual hash before including in output; drop near-duplicates.
5. **Filter empty sections** — skip task creation for sections with empty transcripts and no frames.

### Orchestration (friction reduction)

6. **Compact claim responses** — immediate quality-of-life win, fixes the #1 friction
7. **List claimed tasks endpoint** — essential for session recovery
8. **Per-type progress in job status** — cheap to implement, high observability value
9. **Agent-side cascading** — biggest parallelism win, eliminates polling rounds
10. **Reduce cascade depth** — simplifies orchestration, fewer serial bottlenecks
