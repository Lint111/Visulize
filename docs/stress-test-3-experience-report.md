# Visulize Pipeline Stress Test #3: Experience Report

**Date:** 2026-02-26
**Video:** "Creating Procedural Anime Grass in Blender | Comfee Mug Live Stream" (2h 9m livestream) — same video as Stress Test #1
**Job ID:** `b74fc3ada64d`
**Final status:** 205/205 tasks completed, 0 failed, 0 stale claims

---

## Pipeline Overview

Full cascade for a 2-hour livestream (re-run with all improvements):
```
21 refine_scenes → 60 analyze + 60 summarize → 60 annotate_sections
→ 1 consolidate_topics (NEW) → 1 compile_summary → 1 extract_knowledge → 1 compile_documents
= 205 total tasks
```

New 6-stage cascade (was 5 in test #2, 7 in test #1): adds `consolidate_topics` between annotate and compile stages.

---

## New Features Validated

### 1. Topic Reference Index — WORKING
The auto-matching heuristic collected **391 topics** across 60 sections during annotate_section processing. The `known_topics` field was correctly injected into annotate_section task contexts.

**Heuristic matching statistics:**
- 391 unique topic entries created
- 50 topics auto-matched to existing entries (heuristic dedup worked)
- 15 topics appeared in multiple sections (cross-section reuse)

**Assessment:** The heuristic matching catches case-insensitive and suffix variations (e.g., "Iterative shader development" ↔ "Iterative Shader Development Process" ↔ "Iterative shader development workflow"). This is a solid foundation. However, 391 topics for a 2-hour video is too many — the consolidation step is essential.

### 2. CONSOLIDATE_TOPICS Task — EXCELLENT
The new cascade stage merged **391 → 66 topics** (83% reduction, 55 merges). This is the first time testing this stage at scale.

**Key merges (largest clusters):**
- Reference/inspiration gathering: 21 variants → 1 canonical
- Procedural shader graph: 24 variants → 1 canonical
- Level-of-detail stratification: 15 variants → 1 canonical
- 3D-2D layering: 14 variants → 1 canonical
- Visual-based shader replication: 17 variants → 1 canonical

**Category breakdown of 66 consolidated topics:**
- technique: 37
- workflow: 16
- principle: 6
- node: 4
- modifier: 3

**Friction:** The consolidation task context was **119KB** — too large for non-compact batch_claim. Had to read it via agent. Also, the consolidation agent took **754 seconds** (12.5 minutes) — by far the longest single task.

### 3. Topic Index in Key Topics Table — PARTIAL
The Key Topics table renders in knowledge.md with category labels and topic names, but **all section references show `0`** instead of actual section indices. The consolidated topic index doesn't propagate section mappings back from the original auto-matched index.

**Root cause:** The `consolidate_topics` agent produced a new index structure, but the section indices from the original auto_matched_index were not carried forward during the merge. The `TopicIndex.from_dict()` path loads the consolidated result, which has section `0` for all entries.

**Fix:** Either (a) carry section indices through the consolidation merge, or (b) have the scheduler update the stored topic index with the consolidated result while preserving section mappings from the original.

---

## Improvements Validated (from Stress Test #2 fixes)

### 4. compact mode on poll_work and batch_claim — CONFIRMED EXCELLENT
Still the single biggest friction reduction. All batch claims used `compact=true`. Zero turns spent parsing oversized outputs for routine orchestration.

### 5. by_type breakdown in get_job_status — CONFIRMED USEFUL
Essential for monitoring pipeline progress across 8 task types and 205 total tasks.

### 6. unlocked field in submit_result — CONFIRMED EXCELLENT
Zero polling needed between stages. Annotate tasks appeared immediately after analyze+summarize completions. The consolidate_topics task spawned on the last annotate_section completion without any polling.

### 7. Section grouping hints in poll_work — CONFIRMED USEFUL
Used for dispatching paired analyze+summarize tasks to the same agent.

### 8. compile_summary guard — CONFIRMED CORRECT
The compile_summary task only spawned after ALL 60 annotate_sections completed (via the consolidate_topics dependency chain). No premature triggering.

### 9. Analytical prompts in schemas — CONFIRMED WORKING
60/60 sections have analytical titles (e.g., "Sculpting and Subdividing Grass Blade Topology", "Multiply Blend Texture Overlay and Colorization"). Zero "Section N" fallbacks.

### 10. Timestamps in section headings — FIXED (from Issue C in test #2)
All 60 sections render with timestamp ranges (e.g., "(48:33–58:27)"). The `_unwrap_summary` nesting fix works correctly.

### 11. skill.md steps rendering — FIXED (from Issue B in test #2)
skill.md now has **8 core skills** with concrete step-by-step techniques, tool names, and parameter values. No "No steps extracted." The `_normalize_skill` core_techniques → skill_tree conversion works.

---

## New Issues Found

### Issue A: Export crashes on string evidence items (BUG — FIXED IN SESSION)
`compile_knowledge_doc` line 582 calls `ev.get("section_index")` on evidence items, but the extract_knowledge agent returns evidence as plain strings (e.g., `"Section 12: Shaded areas between grass clumps..."`) instead of `{"section_index": 12, "technique": "..."}` dicts.

**Fix applied:** Added `isinstance(ev, str)` check — renders string evidence as-is.

### Issue B: Design patterns named "Unnamed" (BUG — FIXED IN SESSION)
`compile_knowledge_doc` line 613 uses `pat.get("name")` but the extract_knowledge agent uses `pat.get("pattern")` for design pattern names.

**Fix applied:** Added fallback: `pat.get("name", pat.get("pattern", "Unnamed"))`.

### Issue C: Optimization strategies named "Unnamed" (BUG — FIXED IN SESSION)
Same issue as B: `strat.get("name")` should also try `strat.get("strategy")`.

**Fix applied:** Added fallback: `strat.get("name", strat.get("strategy", "Unnamed"))`.

### Issue D: Principle names not rendering (BUG — FIXED IN SESSION)
`compile_knowledge_doc` line 569 uses `p.get("name", p.get("id"))` but the extract_knowledge agent uses `p.get("principle")` for principle names.

**Fix applied:** Added fallback: `p.get("name", p.get("principle", p.get("id", "Unnamed")))`.

### Issue E: Topic index section references all show `0` (BUG)
The Key Topics table in knowledge.md renders with categories but all section references are `0`. The consolidated topic index lost the original section mappings during the merge.

**Root cause:** The consolidation agent's result contains `sections: [0]` for all topics instead of the accumulated section indices from the auto_matched_index.

**Fix:** The consolidate_topics result schema should require section indices to be carried forward from the source entries being merged. Or the scheduler should merge consolidated categories/merges back into the existing auto_matched_index rather than replacing it.

### Issue F: consolidate_topics context is 119KB (FRICTION)
The consolidate_topics task context includes ALL section annotations and the full auto_matched_index. This exceeds the MCP tool output limit when using non-compact batch_claim. Had to dispatch an agent to handle it.

**Fix:** Add a `compact` parameter to `get_task` (not just batch_claim), or provide the consolidated_topics context in a more compact format (just topics + section indices, not full section annotations).

### Issue G: Single agent with 5+ frame analysis tasks stalls (FRICTION)
A haiku agent dispatched with 5 sections (10 tasks) ran for 20+ minutes with zero completions. The agent used `claim_task` (non-compact) for each task, receiving ~50KB payloads per claim, and processed frames sequentially. Killing and redistributing across 5 separate agents (1 section each) completed all 10 tasks in under 30 seconds.

**Root cause:** Sequential `claim_task` calls without compact mode + sequential frame reading creates an O(n²) latency problem for multi-section agents. Each claim returns the full task context including transcript and frame paths, which dominates the context window.

**Fix:** (a) Always use `batch_claim_tasks(compact=true)` even from within agents, then `get_task` selectively. (b) Limit batch size to 2-3 sections per haiku agent for frame analysis tasks. (c) Add `compact` parameter to `claim_task` (Issue A from test #2, still not fixed).

### Issue H: MCP server requires restart for code changes (MINOR FRICTION)
After fixing the export bug in `documents.py`, the MCP server still used the cached old code. Had to run export directly via Python to test the fix. The `export_artifacts` MCP tool continued to fail until the server would be restarted.

**Workaround:** Run export functions directly via PYTHONPATH=src python3.

### Issue I: consolidated_topics takes 12+ minutes (PERFORMANCE)
The sonnet agent processing consolidate_topics (391 topics → 66) took **754 seconds** (12.5 minutes). This is the longest single task in the entire pipeline, longer than all 60 annotate_section tasks combined.

**Root cause:** The task context is 119KB, requiring multiple `get_task` reads. The semantic merging of 391 topics requires comparing every pair, which is O(n²) in LLM reasoning.

**Fix:** Pre-cluster topics by word overlap before sending to the agent. Group obviously similar topics (same first 3 words, or >70% word overlap) and present clusters to the agent for confirmation rather than requiring full pairwise comparison.

---

## Comparison: Stress Test #1 vs #2 vs #3

| Metric | Test #1 (same video) | Test #2 (18m tutorial) | Test #3 (same video) |
|--------|---------------------|------------------------|---------------------|
| Video length | 2h 9m | 18m 28s | 2h 9m |
| Total tasks | 181 | 57 | 205 |
| Completed | 180 | 57 | 205 |
| Failed | 0 | 0 | 0 |
| Stale claimed | 1 | 0 | 0 |
| Cascade stages | 7 | 5 | 6 |
| Empty/wasted tasks | 6 | 0 | 0 |
| Time lost to MCP output parsing | ~30-40% of turns | ~0% | ~0% |
| Time lost to recovering state | ~20 min | 0 | 0 |
| Polling rounds needed | ~8 waves | 0 | 0 |
| Agent stall/recovery incidents | 0 | 0 | 1 (killed+redistributed) |
| Overview in knowledge.md | "No summary available." | Full multi-paragraph | Full multi-paragraph |
| Principles in knowledge.md | Empty | 4 principles | 8 principles |
| Design patterns | Empty | 2 patterns | 5 patterns (fixed naming) |
| Section titles | "Section 0", "Section 100" | Analytical titles | Analytical titles |
| Timestamps in sections | None | 0/16 (bug) | 60/60 (100%) |
| Steps in skill.md | "No steps extracted." | "No steps extracted." | 8 skills with steps |
| Frame coverage | 40% of sections | 94% (15/16) | 100% (60/60) |
| Topic index | N/A | N/A | 391 → 66 consolidated |
| knowledge.md lines | ~200 | 353 | 2057 |
| skill.md lines | ~50 | 88 | 387 |

### Issues from Previous Tests — Resolution Status

| # | Issue (Test #1/#2) | Status in Test #3 |
|---|-------------------|-------------------|
| 1 | Schema mismatch (agents vs export) | **MOSTLY FIXED** — 4 remaining field-name mismatches fixed in this session |
| 2 | 60% sections have no images | **FIXED** — 100% frame coverage |
| 3 | Redundant/identical keyframes | **FIXED** — perceptual hash dedup |
| 4 | Shared frames across sub-sections | **IMPROVED** — redistribution works |
| 5 | Empty sections in output | **FIXED** — no empty sections |
| 6 | compile_summary premature triggering | **FIXED** — cascade guard works |
| 7 | skill.md nearly empty | **FIXED** — 8 skills with steps, 9 transferable concepts |
| 8 | No section titles in headings | **FIXED** — 60/60 analytical titles |
| 9 | No timestamp labels | **FIXED** — 60/60 timestamps |
| 10 | compile_documents result wasted | **FIXED** — result used via normalization |
| A | claim_task has no compact | **NOT FIXED** — still causes agent stalls |
| B | skill.md shows "No steps extracted." | **FIXED** — core_techniques normalization works |
| C | Timestamps not rendering | **FIXED** — _unwrap_summary handles nesting |
| D | Technique deduplication case-only | **IMPROVED** — topic index provides canonical mapping |
| E | Frame redistribution all-or-nothing | **NOT TESTED** — all sections had frames this run |

---

## Quantitative Summary

| Metric | Value |
|--------|-------|
| Total tasks | 205 |
| Completed | 205 |
| Failed | 0 |
| Stale claimed | 0 |
| Cascade stages | 6 (was 5 in test #2, 7 in test #1) |
| Agent dispatch waves | 6 (refine, analyze+summarize x2, annotate x3, consolidate, compile chain) |
| Sub-agents spawned | ~30 (7 refine + 12 analyze/summarize + 8 annotate + 1 consolidate + 3 compile) |
| MCP output size issues | 2 (consolidate_topics 119KB, claim_task stall) |
| Empty/wasted tasks | 0 |
| knowledge.md lines | 2057 |
| skill.md lines | 387 |
| Sections with frames | 60/60 (100%) |
| Sections with analytical titles | 60/60 (100%) |
| Sections with timestamps | 60/60 (100%) |
| Topics auto-matched | 391 |
| Topics after consolidation | 66 (83% reduction) |
| Export bugs found & fixed | 4 (evidence str, principle name, pattern name, strategy name) |

---

## Recommended Next Fixes (Priority Order)

### Output Quality
1. **Fix topic index section references** — carry section indices through consolidation merge (Issue E)
2. **Pre-cluster topics before consolidation** — reduce O(n²) agent reasoning time (Issue I)
3. **Fix frame redistribution for partial gaps** — still all-or-nothing (Issue E from test #2, untested)

### Schema Resilience
4. **Standardize evidence format** — define whether evidence is `[{section_index, technique}]` or `["Section N: description"]` in result_schema and handle both (Issue A)
5. **Standardize field naming** — use consistent `name` field across principles/patterns/strategies, or add all variants to normalization (Issues B-D, now fixed but fragile)

### Orchestration
6. **Add compact parameter to claim_task** — parity with batch_claim_tasks (Issue A from test #2, still blocking)
7. **Add compact parameter to get_task** — needed for large consolidation contexts (Issue F)
8. **Limit agent batch size for frame analysis** — 2-3 sections max per haiku agent (Issue G)

---

## Output Quality: Detailed Assessment

### knowledge.md — EXCELLENT (major improvement over all previous tests)
- **Overview:** Full multi-paragraph analytical summary (18 paragraphs covering full tutorial arc)
- **Key Topics:** 66 consolidated topics with categories (section refs broken — Issue E)
- **Core Principles:** 8 named principles with string evidence citations
- **Design Patterns:** 5 named patterns with descriptions
- **Optimization Strategies:** 4 named strategies
- **Sections:** 60 sections with analytical titles, timestamps, summaries, key points, techniques, frame links
- **Length:** 2057 lines (vs 353 in test #2, ~200 in test #1)

### skill.md — EXCELLENT (first time fully working)
- **Summary:** Concise first-paragraph extraction from compiled summary
- **Skill Breakdown:** 8 core skills with concrete step-by-step techniques
- **Techniques:** Specific tool names (Ctrl+R, Shift+D, F12), parameter values (0.50, 0.130, 0.7, 0.1), node names (Color Ramp, Wave Texture, Mix Color)
- **Transferable Concepts:** 9 concepts that generalize beyond Blender
- **Evidence:** 60 sections with frame links and timestamps
- **Metadata:** Difficulty level (intermediate), YAML frontmatter
- **Length:** 387 lines (vs 88 in test #2, ~50 in test #1)
