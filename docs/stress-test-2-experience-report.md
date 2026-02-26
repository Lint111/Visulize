# Visulize Pipeline Stress Test #2: Experience Report

**Date:** 2026-02-26
**Video:** "Anime Grass Tutorial | Blender (include Project Files)" (~18 min tutorial)
**Job ID:** `39a67c2d9712`
**Final status:** 57/57 tasks completed, 0 failed, 0 stale claims

---

## Pipeline Overview

Full cascade for an 18-minute tutorial:
```
6 refine_scenes → 16 analyze + 16 summarize → 16 annotate_sections
→ 1 compile_summary → 1 extract_knowledge → 1 compile_documents
= 57 total tasks
```

New 5-stage cascade (was 7): `compile_summary → extract_knowledge → compile_documents` replaces `compile_summary → extract_skill → abstract_knowledge → compile_documents`.

---

## Improvements Validated (from 8 implemented fixes)

### 1. compact mode on poll_work and batch_claim — EXCELLENT
The single biggest friction reduction. In stress test #1, `poll_work` and `batch_claim_tasks` returned 90K-170K character responses. Now:
- `poll_work(compact=true)` returns only id/type/section_index/status
- `batch_claim_tasks(compact=true)` returns the same
- 32-task batch_claim response: ~2KB (vs ~100KB+ without compact)
- Zero turns spent parsing oversized outputs

### 2. by_type breakdown in get_job_status — VERY USEFUL
`get_job_status` now returns per-type counts:
```json
"by_type": {
  "refine_scenes": {"completed": 6, "total": 6},
  "annotate_section": {"pending": 16, "completed": 0, "total": 16},
  ...
}
```
This eliminated the need to mentally reconstruct pipeline stage from aggregate numbers.

### 3. unlocked field in submit_result — ELIMINATES POLLING
Every `submit_result` response now shows exactly what tasks were spawned:
```json
"unlocked": [
  {"id": "abc", "type": "annotate_section", "section_index": 0}
]
```
This means:
- Zero polling needed between stages — you know immediately what unlocked
- The orchestrator can directly claim newly unlocked tasks
- Cascade visibility is immediate (knew annotate spawned before checking status)

### 4. Section grouping hints in poll_work — USEFUL FOR DISPATCH
`poll_work` returns `groups` mapping section_index to task IDs:
```json
"groups": {"0": ["analyze_id", "summarize_id"], "1": [...]}
```
This makes it trivial to dispatch paired tasks to the same agent.

### 5. compile_summary guard — CORRECT
The compile_summary task only spawned after ALL 16 annotate_section tasks completed. In stress test #1, it fired early (only covering sections 0-600 of 0-2001). The refine_scenes guard in `_try_spawn_compile` prevented premature triggering.

### 6. 5-stage cascade (extract_knowledge) — WORKING
Observed the correct cascade:
- compile_summary → extract_knowledge (not extract_skill)
- extract_knowledge → compile_documents
No legacy path triggered. The merged extract_knowledge task produced both skill and abstract data in one pass.

### 7. compile_documents result used in export — WORKING
`export_artifacts` correctly used the `_normalize_compile_documents_result` path. The knowledge.md overview, principles, and patterns sections all came from the compile_documents agent result, not from the raw context inputs. This was the #10 issue from stress test #1 ("compile_documents result is wasted") — now fixed.

### 8. Analytical prompts in schemas — WORKED
The `_prompt` directives in ANNOTATE_SECTION schema produced:
- Analytical section titles ("Cel-Shaded Shadows via Reversed Color Ramp") instead of "Section 301"
- Concrete key_techniques with specific node names and settings
- Much more actionable content than stress test #1's descriptive summaries

---

## Remaining Issues

### Issue A: claim_task has no compact parameter (FRICTION)
`claim_task` (single task) still returns the full payload. The compile_summary claim was 49.4KB and got persisted to disk. Workaround: use `batch_claim_tasks(compact=true)` with a single-element list. But `claim_task` itself should support `compact`.

### Issue B: skill.md shows "No steps extracted." (BUG)
The `compile_skill_doc` function looks for `skill.skill_tree.core_skills` or `skill.steps`, but the compile_documents `skill_reference` format uses `core_techniques` with `steps` arrays — a different schema than what `_normalize_skill` handles.

**Root cause:** `_normalize_compile_documents_result` passes `skill_reference` through to the export context as `skill`, but `compile_skill_doc` expects the `extract_skill` format (`skill_tree.core_skills`). The `_normalize_skill` function recognizes `skill_name` and returns as-is, but the export code never finds `skill_tree` or flat `steps` because the data is under `core_techniques[].steps`.

**Fix:** Either:
1. Make `_normalize_skill` handle `core_techniques` → `skill_tree.core_skills` conversion
2. Make `_normalize_compile_documents_result` reshape `skill_reference` into `extract_skill` format
3. Standardize the compile_documents result schema to use `skill_tree.core_skills`

### Issue C: Timestamps not rendering in section headings (BUG)
The `_timestamp_label` function calls `_unwrap_summary(section)` which returns `section["summary"]`, but the actual timestamp_range is nested one level deeper at `section["summary"]["summary"]["timestamp_range"]`. The `_unwrap_summary` function doesn't handle this double nesting.

Same bug affects `key_points` — they're inside `section["summary"]["summary"]["key_points"]` but `_unwrap_summary` only peels one layer.

**Note:** `_get_summary_text` handles this correctly (it chains `.get("summary")` then `.get("text")`), so summary text renders fine. Only timestamp_range and key_points are affected.

### Issue D: Technique deduplication is case-sensitive only (MINOR)
The `_merge_techniques` function deduplicates by lowercase comparison, but the analyze_frames and annotate_section results often contain techniques that are semantically identical but worded differently:
- "Distribute Points on Faces for object scattering" vs "Distribute Points on Faces for surface scattering"
- "Data Transfer modifier for vertex normal baking" vs "Data Transfer modifier with Source = detailed mesh"

These pass the lowercase dedup and both appear, creating verbose technique lists (10-11 items per section when 5-6 would suffice).

### Issue E: Frame redistribution only triggers when ALL sub-sections lack frames
The `_redistribute_frames` function in scheduler.py has an all-or-nothing check: `if any_have_frames: return`. This means if an agent distributes frames to 3 of 4 sub-sections, the 4th gets nothing. Section index 3 (chunk 0, sub-section 3) had no frame in knowledge.md because it was the 4th of 4 sub-sections and I only assigned frames to the first 3.

**Fix:** Redistribute to ONLY the sub-sections that lack frames, not all-or-nothing.

### Issue F: No search_tasks integration into orchestrator flow
The `search_tasks` endpoint exists and works, but the natural orchestrator flow never uses it because `poll_work(compact=true)` + `unlocked` in `submit_result` provide sufficient visibility. The search endpoint would be most useful for debugging/recovery scenarios that didn't occur in this test.

---

## Comparison: Stress Test #1 vs #2

| Metric | Test #1 (2h livestream) | Test #2 (18m tutorial) |
|--------|------------------------|------------------------|
| Video length | 2h 9m | 18m 28s |
| Total tasks | 181 | 57 |
| Completed | 180 | 57 |
| Failed | 0 | 0 |
| Stale claimed | 1 | 0 |
| Cascade stages | 7 | 5 |
| Empty/wasted tasks | 6 | 0 |
| Time lost to MCP output parsing | ~30-40% of turns | ~0% |
| Time lost to recovering state | ~20 min | 0 |
| Polling rounds needed | ~8 waves | 0 (unlocked field) |
| Overview in knowledge.md | "No summary available." | Full multi-paragraph |
| Principles in knowledge.md | Empty | 4 principles with evidence |
| Section titles | "Section 0", "Section 100" | Analytical titles |
| Steps in skill.md | "No steps extracted." | "No steps extracted." (BUG) |
| Frame coverage | 40% of sections | 94% of sections (15/16) |

### Issues from Test #1 — Resolution Status

| # | Issue | Status |
|---|-------|--------|
| 1 | Schema mismatch (agents vs export) | **FIXED** — schemas in task context, normalization functions |
| 2 | 60% sections have no images | **FIXED** — frame redistribution in scheduler |
| 3 | Redundant/identical keyframes | **IMPLEMENTED** — perceptual hash dedup in extract.py |
| 4 | Shared frames across sub-sections | **IMPROVED** — redistribution helps, still shared |
| 5 | Empty sections in output | **FIXED** — empty transcript filter in scheduler |
| 6 | compile_summary premature triggering | **FIXED** — refine_scenes guard in _try_spawn_compile |
| 7 | skill.md nearly empty | **PARTIALLY FIXED** — has summary but steps still broken (Issue B) |
| 8 | No section titles in headings | **FIXED** — analytical titles from annotate schema |
| 9 | No timestamp labels | **NOT FIXED** — _unwrap_summary nesting bug (Issue C) |
| 10 | compile_documents result wasted | **FIXED** — export uses result via _normalize_compile_documents_result |

---

## Quantitative Summary

| Metric | Value |
|--------|-------|
| Total tasks | 57 |
| Completed | 57 |
| Failed | 0 |
| Stale claimed | 0 |
| Cascade stages | 5 (was 7) |
| Agent dispatch waves | 4 (refine, analyze+summarize, annotate, compile chain) |
| MCP output size issues | 1 (claim_task for compile_summary, 49.4KB) |
| Empty/wasted tasks | 0 |
| knowledge.md lines | 353 |
| skill.md lines | 88 |
| Sections with frames | 15/16 (94%) |
| Sections with analytical titles | 16/16 (100%) |
| Sections with timestamps | 0/16 (bug) |

---

## Recommended Next Fixes (Priority Order)

### Output Quality
1. **Fix _unwrap_summary nesting** — make timestamp_range and key_points accessible (Issue C)
2. **Fix skill.md steps rendering** — normalize `core_techniques` to `skill_tree.core_skills` (Issue B)
3. **Improve technique deduplication** — use fuzzy matching or semantic dedup (Issue D)
4. **Per-sub-section frame redistribution** — redistribute to ONLY empty sub-sections (Issue E)

### Orchestration
5. **Add compact parameter to claim_task** — parity with batch_claim_tasks (Issue A)

---

## Output Quality: Detailed Assessment

### knowledge.md — GOOD (major improvement)
- **Overview:** Full multi-paragraph analytical summary covering all 5 tutorial steps
- **Core Principles:** 4 tool-agnostic principles with evidence links to sections
- **Design Patterns:** 2 reusable patterns with examples
- **Sections:** 16 sections with analytical titles, visual descriptions, techniques
- **Weaknesses:** Duplicate techniques, no timestamps, section 3 missing frame

### skill.md — PARTIAL (needs fix)
- **Summary:** Correct, pulled from compile_documents
- **Steps:** "No steps extracted." — schema mismatch (Issue B)
- **Evidence:** 15/16 sections with frame links, analytical section names
- **Metadata:** Difficulty, skill name correct
- **Missing:** Skill breakdown, core techniques, transferable concepts (all present in extract_knowledge result but not reaching skill.md due to schema path issue)
