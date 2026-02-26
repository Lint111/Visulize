# Topic Reference Index Design

**Date:** 2026-02-26
**Status:** Approved

## Problem

The Visulize pipeline extracts techniques independently per-task. When 16 sections each identify "Distribute Points on Faces" with slightly different suffixes, all variants survive into the final output. The current `_merge_techniques` function deduplicates per-section by exact lowercase match, but:

1. Semantically identical techniques with different wording pass the dedup ("...for object scattering" vs "...for surface scattering")
2. Tasks have no visibility into what prior tasks already identified
3. No global concept catalog exists -- technique lists in knowledge.md are verbose and repetitive
4. The compile/extract/export stages work with raw, undeduped technique lists

## Solution

A per-job **Topic Index** that accumulates during extraction via server-side heuristics and is consolidated by a dedicated agent task before synthesis.

## Data Model

The `TopicIndex` is a per-job dictionary stored at `{job_dir}/topic_index.json`:

```json
{
  "Distribute Points on Faces": {
    "id": "t_001",
    "canonical": "Distribute Points on Faces",
    "variants": [
      "Distribute Points on Faces for object scattering",
      "Distribute Points on Faces for surface scattering"
    ],
    "first_seen": {"task_id": "abc", "section_index": 0},
    "sections": [0, 2, 4],
    "category": null
  }
}
```

Fields:
- **id**: Stable identifier (auto-generated, e.g., `t_001`)
- **canonical**: The shortest/cleanest form of the topic name
- **variants**: All raw technique strings that matched this topic
- **first_seen**: Task and section where the topic first appeared
- **sections**: All section indices that reference this topic
- **category**: Set by the consolidation agent (`node`, `modifier`, `technique`, `workflow`, `principle`)

## Heuristic Matching Algorithm

Runs server-side on every `submit_result`, no agent involvement:

```
For each technique string in the submitted result:
  1. Normalize: strip whitespace, lowercase
  2. Exact match: if normalized form exists in index -> add variant, update sections
  3. Prefix match: tokenize into words. For each existing topic,
     if they share a common prefix of 4+ words -> merge into existing topic
  4. Containment: if an existing topic's canonical name is a substring
     of this technique (or vice versa) -> merge under the shorter name
  5. No match -> create new topic entry
```

What heuristics catch:
- `"Distribute Points on Faces for object scattering"` + `"...for surface scattering"` -> shared 5-word prefix -> merge
- `"Color Ramp"` + `"color ramp"` -> exact lowercase match

What heuristics miss (left for consolidation agent):
- `"Data Transfer modifier for vertex normal baking"` vs `"vertex normal baking concept"` -> different root phrases, same concept
- `"Cel shader workflow: color + value"` vs `"Cel-shading threshold"` -> related but not substring

## Pipeline Integration

### Updated Cascade (6 stages)

```
refine_scenes -> analyze + summarize -> annotate_section
  -> consolidate_topics -> compile_summary -> extract_knowledge -> compile_documents
```

### Integration Point 1: submit_result (scheduler.py)

After a task completes:
1. Normal processing (save result, check dependencies)
2. Extract techniques from result (`techniques_observed`, `key_techniques`)
3. For each technique: run heuristic matching against current index
4. Save updated index to `topic_index.json`

### Integration Point 2: Task context injection (scheduler _try_spawn_*)

When spawning downstream tasks (annotate_section, compile_summary, etc.), inject a compact `known_topics` list:

```json
{
  "known_topics": [
    {"name": "Distribute Points on Faces", "seen_in": 3},
    {"name": "Color Ramp", "seen_in": 2}
  ]
}
```

Agents receive this in context and can reference existing topics rather than re-describing them.

### Integration Point 3: CONSOLIDATE_TOPICS task

Spawned after all `annotate_section` tasks complete, before `compile_summary`. Uses the same guard mechanism as `_try_spawn_compile`.

The agent receives the full auto-matched index plus all raw techniques and:
- Merges semantically identical topics the heuristics missed
- Assigns categories to each topic
- Returns the cleaned canonical index

### Integration Point 4: Export rendering (documents.py)

`_merge_techniques` maps raw techniques to canonical names via the consolidated index. knowledge.md gets a new "Key Topics" section.

## CONSOLIDATE_TOPICS Task Schema

Context:
```python
{
    "auto_matched_index": {},      # the heuristic-matched topic index
    "unmatched_techniques": [],    # techniques that created new topics
    "all_sections": [],            # section summaries for context
    "_prompt": "Review the auto-matched topic index. Merge any semantically "
               "identical topics the heuristics missed. Assign a category to "
               "each topic: 'node', 'modifier', 'technique', 'workflow', or "
               "'principle'. Return the cleaned index."
}
```

Result schema:
```python
{
    "consolidated_index": {
        "<canonical_name>": {
            "category": "node|modifier|technique|workflow|principle",
            "variants": ["..."],
            "sections": [0, 1],
            "merged_from": ["topic_a", "topic_b"]
        }
    },
    "merge_log": [
        {"merged": ["topic_a", "topic_b"], "into": "canonical", "reason": "..."}
    ]
}
```

## Export Changes

### knowledge.md: New Key Topics section

After Overview, before Core Principles:

```markdown
## Key Topics

| Topic | Category | Sections |
|-------|----------|----------|
| Distribute Points on Faces | node | 1, 3, 5 |
| Color Ramp | node | 2, 4, 6, 7 |
| Vertex Normal Baking | technique | 3, 4 |
| Cel Shader Decomposition | workflow | 5, 6 |
```

### Per-section technique lists

Raw techniques mapped to canonical names via index. Duplicates within a section collapse. Technique strings use canonical form instead of full variant text.

### skill.md

Benefits indirectly -- compile_summary receives the consolidated index in context, producing cleaner input for extract_knowledge and compile_documents.

## Implementation Scope

### New files
- `src/visulize/topic_index.py` -- TopicIndex class (data model, heuristic matching, serialization)

### Modified files
- `src/visulize/storage.py` -- load/save topic index
- `src/visulize/work/scheduler.py` -- update index on submit, inject known_topics, spawn consolidate_topics
- `src/visulize/work/models.py` -- add CONSOLIDATE_TOPICS task type
- `src/visulize/work/schemas.py` -- add CONSOLIDATE_TOPICS result schema
- `src/visulize/export/documents.py` -- _merge_techniques uses index, render Key Topics section
- `src/visulize/server.py` -- no changes needed (scheduler handles everything)

### New tests
- `tests/test_topic_index.py` -- TopicIndex unit tests (add, match, merge, serialize)
- Updates to `tests/test_scheduler.py` -- index update on submit, context injection, consolidation spawn
- Updates to `tests/test_documents.py` -- canonical name mapping, Key Topics rendering

## Testing Strategy

1. **Unit: TopicIndex class** -- add/match/merge/serialize/deserialize
2. **Unit: Heuristic matching** -- prefix match, containment, edge cases
3. **Integration: submit_result updates index** -- verify topic_index.json gets written
4. **Integration: context injection** -- verify spawned tasks receive known_topics
5. **Integration: consolidation task spawns** -- verify trigger after all annotate_section, before compile_summary
6. **Export: _merge_techniques uses index** -- verify canonical name mapping and Key Topics section
