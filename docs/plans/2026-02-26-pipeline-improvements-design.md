# Pipeline Improvements Design

**Date:** 2026-02-26
**Source:** Stress test experience report (`docs/stress-test-experience-report.md`)
**Scope:** 8 improvements across 3 waves, ordered by dependency and impact

## Context

A 2-hour livestream stress test (job `5c619f188af9`, 181 tasks) exposed bugs, output quality gaps, and parallelism bottlenecks. The first fix pass (commit `f6e2faf`) addressed schema resilience, frame redistribution, empty section filtering, compact API responses, search_tasks, and per-type progress. This design covers everything that remains.

## Already Implemented (Prior Session)

- Schema normalization functions in `documents.py`
- `_redistribute_frames()` in scheduler
- Empty transcript section filtering
- `compact` mode on `poll_work` / `batch_claim_tasks`
- `search_tasks` MCP tool
- `by_type` breakdown in `get_job_status`
- `result_schema` injected into task context via `schemas.py`

---

## Wave 1: Bug Fixes

### E: compile_summary Premature Triggering

**Problem:** `_try_spawn_compile` fires when all existing annotate_sections are complete, but late-finishing refine_scenes tasks may spawn more annotate_sections afterward. This caused compile_summary to only include sections 0-600.

**Fix:** Guard compile_summary creation on all refine_scenes being completed first.

```python
# In _try_spawn_compile:
refine_tasks = [t for t in tasks if t.type == TaskType.REFINE_SCENES]
if refine_tasks and not all(t.status == TaskStatus.COMPLETED for t in refine_tasks):
    return []  # More annotate_sections may still appear
```

**Files:** `scheduler.py`
**Tests:** Multi-section scenario where refine_scenes complete after some annotate_sections.

### H: Stale Claim Expiry + Manual Unclaim

**Problem:** If an orchestrator session dies, claimed tasks are stuck forever. No way to recover without manually editing work_log.json.

**Fix (two mechanisms):**

1. **Auto-expiry:** Add `claimed_at: float` to Task model. On `poll_work`, scan claimed tasks older than a configurable timeout (default 30 min) and revert them to pending.
2. **Manual unclaim:** New `unclaim_task(task_id, job_id)` MCP tool that sets a claimed task back to pending.

**Files:** `models.py`, `queue.py`, `server.py`
**Tests:** Claim expiry with mocked timestamps; unclaim state transition.

---

## Wave 2: Output Quality

### G: Use compile_documents Result

**Problem:** `export_artifacts` reads from `compile_docs_task.context` (raw inputs) and ignores `compile_docs_task.result` (the agent's synthesized output).

**Fix:** Try result first, normalize it with `_normalize_compile_documents_result()`, fall back to context-based export. The result shape from the stress test was `{documents: {tutorial_guide: {overview, sections}, skill_reference: {...}, knowledge_base: {...}}}`.

**Files:** `documents.py`, `server.py`
**Tests:** Export with result-based path; export with context fallback.

### F: Analytical Section Prompts

**Problem:** Sections in knowledge.md are descriptive ("The speaker discusses...") rather than analytical. Agents produced flat text without key_points, techniques, or section_topic because the schema hints were passive.

**Fix:** Add `_prompt` field to each schema in `schemas.py` with explicit instructions. Make the prompts directive: "Extract concrete key_points", "Do NOT just describe what the speaker says", "List specific techniques taught".

**Files:** `schemas.py`
**Tests:** Verify prompt field present in task context.

### A: Frame Deduplication

**Problem:** Evenly-spaced keyframe extraction captures near-identical frames when visual content is static (e.g., title cards).

**Fix:** After extracting N frames, compare consecutive pairs using Pillow average hash (imagehash library or manual implementation). If hamming distance < threshold (default 5), drop the duplicate and extract a replacement at a different timestamp (midpoint between the kept frame and the dropped frame's neighbor).

**Files:** `extract.py`
**Dependencies:** Pillow (already a dependency)
**Tests:** Synthetic test with identical images; test with sufficiently different images.

---

## Wave 3: Parallelism

### B: Agent-Side Cascading Info

**Problem:** After submit_result, the orchestrator must poll to discover newly available tasks, adding a round-trip delay per wave.

**Fix:** Expand submit_result response to include compact info for spawned tasks:

```json
{
    "status": "completed",
    "task_id": "abc123",
    "spawned_tasks": ["def456"],
    "unlocked": [
        {"id": "def456", "type": "annotate_section", "section_index": 700}
    ]
}
```

No auto-claiming. The orchestrator sees what was unlocked and can immediately claim/dispatch without polling.

**Files:** `server.py`
**Tests:** Verify unlocked field in submit_result response.

### C: Reduce Cascade Depth (7 → 5 stages)

**Problem:** 7 serial stages means long critical paths even when individual stages are fast.

**Fix:** Merge `extract_skill` + `abstract_knowledge` into a single `extract_knowledge` task. The new task produces both skill and abstract output in one result.

```
Before: refine → analyze+summarize → annotate → compile_summary → extract_skill → abstract_knowledge → compile_documents
After:  refine → analyze+summarize → annotate → compile_summary → extract_knowledge → compile_documents
```

Backward-compatible: `_normalize_skill` and `_normalize_abstract` already handle various shapes. The new schema combines both. Old `extract_skill` and `abstract_knowledge` task types remain in the enum for reading old work_logs.

**Files:** `models.py`, `scheduler.py`, `schemas.py`, `documents.py`
**Tests:** Full cascade drives through with new task type; export still works.

### D: Pre-Dispatch Grouping Hints

**Problem:** Orchestrator doesn't know which tasks are logically paired (analyze + summarize for same section).

**Fix:** Add `groups` field to `poll_work` response that clusters pending tasks by section_index:

```json
{
    "tasks": [...],
    "groups": {"700": ["id_a", "id_b"], "800": ["id_c", "id_d"]}
}
```

**Files:** `queue.py`, `server.py`
**Tests:** Verify groups field clusters correctly.

---

## Execution Order

| Step | Item | Files Changed | Risk |
|------|------|--------------|------|
| 1 | E: compile_summary guard | scheduler.py | Low |
| 2 | H: Stale claim expiry | models.py, queue.py, server.py | Low |
| 3 | G: Use compile_docs result | documents.py, server.py | Low |
| 4 | F: Analytical prompts | schemas.py | None |
| 5 | A: Frame deduplication | extract.py | Medium |
| 6 | B: Agent-side cascade info | server.py | Low |
| 7 | C: Reduce cascade depth | models.py, scheduler.py, schemas.py, documents.py | Medium |
| 8 | D: Grouping hints | queue.py, server.py | Low |

## Success Criteria

- All existing 131 tests pass
- New tests cover each improvement
- Re-export of stress test job produces improved output (overview, skills, principles all populated)
- No regressions in task cascade for new jobs
