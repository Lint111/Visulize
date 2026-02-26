# Compile Documents + Frame Annotations Design

**Goal:** Add a `COMPILE_DOCUMENTS` cascade step that produces two final documents (knowledge.md + skill.md) from all processed pipeline data, with visual annotations extracted during initial frame analysis.

## Problem

The current export (`_handle_export_artifacts`) uses primitive templates that dump raw section data. The pipeline accumulates rich processed data across six cascade levels — analyses, summaries, annotations, compiled summaries, extracted skills, abstracted techniques — but none of this reaches the final output documents.

Additionally, the agent examining frames already identifies important visual regions (node groups, technique results, UI elements), but this spatial information is discarded. These observations should be captured as structured annotation metadata and rendered onto keyframes for the final documents.

## Architecture

### Annotation Flow

Frame annotations are a first-class output of `analyze_frames`. The agent returns structured coordinates alongside prose analysis:

```python
# analyze_frames result
{
    "analysis": {"description": "Shows scatter node group controlling placement"},
    "annotations": [
        {"type": "box", "x": 120, "y": 80, "w": 300, "h": 200,
         "label": "Scatter density control", "color": "green"},
    ]
}
```

This metadata propagates through the cascade via existing context passing — no schema changes needed. The `analysis` key in `annotate_section` context already carries the full analyze_frames result. Each downstream task inherits it.

Annotation rendering happens once, in the `COMPILE_DOCUMENTS` export module, which calls `draw_annotations()` to produce annotated frame copies alongside the output documents.

### Cascade (complete)

```
analyze_frames + summarize_transcript  (per section, level 0)
    -> annotate_section                (per section, level 1)
    -> compile_summary                 (once, level 2)
    -> extract_skill                   (once, level 3)
    -> abstract_knowledge              (once, level 4)
    -> compile_documents               (once, level 5 — NEW)
```

### COMPILE_DOCUMENTS Context

The scheduler gathers all cascade output into one context:

```python
{
    "abstract": abstract_knowledge_result,    # techniques, visual targets
    "skill": extract_skill_result,            # skill name, steps, parameters
    "summary": compile_summary_result,        # compiled overview
    "sections": [{                            # per-section evidence
        "section_index": 0,
        "keyframe_paths": ["/path/to/frame.png"],
        "analysis": {..., "annotations": [...]},
        "summary": {...},
        "annotations": annotate_section_result,
    }],
    "video_meta": {...},
}
```

### Output Documents

**knowledge.md** — Human reference guide:
- Title and overview from compile_summary
- Technique catalog from abstract_knowledge, each with inline annotated frame references
- Per-section timeline with visual evidence
- Algorithm descriptions and key parameters

**skill.md** — Agent cookbook in Claude Code skill format:
- YAML frontmatter (name, description)
- Prerequisites and setup
- Numbered workflow steps from extract_skill, cross-referenced with abstract_knowledge
- Evidence links to annotated frames
- Key parameters and thresholds

### Changes Required

| File | Change |
|------|--------|
| `models.py` | Add `COMPILE_DOCUMENTS` to `TaskType` |
| `scheduler.py` | Add `_try_spawn_compile_documents()`, wire `ABSTRACT_KNOWLEDGE` case in `evaluate()` |
| `export/documents.py` | New module: `compile_knowledge_doc()` and `compile_skill_doc()` |
| `server.py` | Update `_handle_export_artifacts` to use COMPILE_DOCUMENTS data |
| `test_scheduler.py` | Cascade test for compile_documents spawning |
| `test_integration.py` | Extend to 7-task cascade |

### What Does NOT Change

- `_try_spawn_annotate()` — already passes full analyze_result (including annotations) via the `analysis` context key
- `_try_spawn_compile()` — already passes `at.context.get("analysis")` per section
- `_try_spawn_abstract()` — already passes `at.context.get("analysis")` per section
- `annotate.py` / `draw_annotations()` — existing rendering infrastructure, used as-is by the export module
