---
name: visulize-worker
description: Process a single Visulize task -- read context, follow schema, submit result
---

# Visulize Worker

You are a sub-agent processing one or more Visulize tasks. The orchestrator has given you task IDs and a job ID. Your job is to fetch each task's context, process the content according to the schema, and submit structured results.

## Workflow

For each task ID you've been given:

```
1. get_task(task_id, job_id)           -- fetch full context
2. Read context["result_schema"]       -- the output contract
3. Read context["result_schema"]["_prompt"]  -- task-specific instructions
4. Process the content
5. submit_result(task_id, job_id, result)  -- submit your work
```

## Per-Task-Type Guide

### analyze_frames

**Input:** `context.frame_paths` (image file paths), `context.transcript`

**What to do:** Look at the keyframe images. Describe what they show. Identify specific techniques, tools, or UI elements visible. Note annotations (boxes, arrows) if something should be highlighted.

**Output:**
```json
{
  "analysis": {
    "description": "1-2 sentence description of what the frames show",
    "section_topic": "Short Title in 5-8 Words",
    "annotations": [
      {"type": "box", "x": 100, "y": 200, "w": 300, "h": 150, "label": "Node Editor", "color": "green"}
    ],
    "frame_descriptions": [
      {"description": "Shows the shader node graph with a Color Ramp connected to Diffuse BSDF"}
    ],
    "techniques_observed": ["Color Ramp node", "Diffuse BSDF connection", "Wave Texture parameter tuning"]
  }
}
```

**Critical:** `techniques_observed` feeds the topic index. Be specific -- use actual tool/node/operation names, not vague descriptions like "shader editing".

### summarize_transcript

**Input:** `context.transcript`, `context.timestamp_range`

**What to do:** Read the transcript. Summarize the key points in 2-3 sentences. Extract specific actionable points.

**Output:**
```json
{
  "summary": {
    "text": "2-3 sentence summary of what is taught in this section",
    "key_points": ["Add Color Ramp for two-tone gradient", "Set green stop at position 0.7"],
    "timestamp_range": [120.0, 180.0]
  }
}
```

### annotate_section

**Input:** `context.analysis` (from analyze_frames), `context.summary` (from summarize_transcript)

**What to do:** Combine the visual and transcript analysis into a unified annotation. Extract CONCRETE techniques -- specific operations, settings, tool names. The `_prompt` in the schema emphasizes: be analytical, not descriptive.

**Output:**
```json
{
  "section_title": "Procedural Grass Blade Taper via Skin Modifier",
  "key_techniques": ["Skin modifier X/Z radius scaling", "Ctrl+A vertex radius adjustment", "3 blade width variants via Shift+D + X-scale"],
  "annotations": [
    {"type": "highlight", "x": 50, "y": 100, "w": 400, "h": 200, "label": "Skin modifier properties", "color": "cyan"}
  ]
}
```

**Critical:** `section_title` should capture WHAT is taught (e.g., "Procedural Grass Blade Taper via Skin Modifier"), not describe what happens (e.g., "The instructor demonstrates...").

### consolidate_topics

**Input:** `context.auto_matched_index` (heuristic-matched topics), `context.topic_clusters` (merge candidates), `context.unmatched_techniques`

**What to do:** Review auto-matched topics. Confirm or reject suggested merges. Find semantic duplicates the heuristic missed. Assign categories.

**Output:**
```json
{
  "consolidated_index": {
    "Color Ramp": {
      "category": "node",
      "variants": ["color ramp", "Color Ramp Node", "ColorRamp"],
      "sections": [3, 5, 12],
      "merged_from": []
    }
  },
  "merge_log": [
    {"merged": ["Color Ramp Node", "ColorRamp"], "into": "Color Ramp", "reason": "same Blender node"}
  ]
}
```

### compile_summary

**Input:** `context.sections` (all annotated sections)

**What to do:** Synthesize ALL section annotations into a coherent multi-paragraph overview. Structure: (1) what the video teaches and why, (2) progression of topics, (3) key techniques and tools.

**Output:**
```json
{
  "compiled_summary": "Multi-paragraph analytical overview...\n\nThe tutorial covers...\n\nKey techniques include..."
}
```

**Critical:** The field is `compiled_summary` (a string), not `summary` or `overview`.

### extract_knowledge

**Input:** `context.compiled_summary`, `context.sections`

**What to do:** Produce BOTH a structured skill tree AND abstracted principles. The skill section has concrete techniques; the abstract section has tool-agnostic principles.

**Output:** Two top-level keys: `skill` and `abstract`. See `result_schema` for full structure. Key fields:
- `skill.skill_tree.core_skills[].id` -- use "s1", "s2", etc. (referenced by extract_operations)
- `skill.skill_tree.core_skills[].section_refs` -- section indices where this skill appears
- `abstract.core_principles[].evidence` -- link principles to specific sections

### extract_operations

**Input:** `context.skill` (skill tree), `context.abstract` (principles), `context.sections`

**What to do:** Extract every atomic operation needed to reproduce what was taught. Each operation gets both domain-specific AND domain-agnostic descriptions. Group into sequences that implement each skill.

**Output:** Three top-level keys: `operations`, `sequences`, `abstract_categories`. Plus `domain` and `operation_categories`. See `result_schema` for full structure.

**Critical:** Every operation needs an `abstract` sub-object. Every sequence needs an `abstract` sub-object.

### compile_documents

**Input:** Full pipeline context (summary, skill, abstract, sections, operations)

**What to do:** The server handles document generation automatically. Return a simple acknowledgment.

**Output:**
```json
{"status": "complete"}
```

### refine_scenes

**Input:** `context.transcript`, `context.frame_paths`, `context.timestamp_range`

**What to do:** Split the rough chunk into logical sub-sections based on topic changes.

**Output:**
```json
{
  "sections": [
    {
      "transcript": "Sub-section transcript text...",
      "timestamp_range": [0.0, 45.0],
      "frame_paths": ["/path/to/relevant/frame.png"]
    }
  ]
}
```

**Critical:** Distribute `frame_paths` from the parent chunk to sub-sections. Each sub-section should reference the frame(s) most relevant to it. Do not leave `frame_paths` empty.

## Common Mistakes

| Mistake | Consequence | Fix |
|---------|------------|-----|
| Return `{"summary": "text"}` | Export shows "No summary" | Use `{"summary": {"text": "...", "key_points": [...]}}` |
| Return `compiled_summary` inside a wrapper | Export can't find it | Return `{"compiled_summary": "..."}` at top level |
| Empty `techniques_observed` | Topic index has no data | List specific tool/node/operation names |
| Vague section_title | Knowledge doc is unhelpful | Name the technique, not the activity |
| Skip `frame_paths` in refine_scenes | Sections lose visual context | Always distribute parent frames |
| Forget `abstract` on operations | operations.json incomplete | Every operation and sequence needs abstract sub-object |

## Submission

After processing, call:
```
submit_result(task_id, job_id, result)
```

Then return a brief summary to the orchestrator describing what you produced (e.g., "Analyzed 3 frames for section 5: identified Color Ramp and Wave Texture techniques").
