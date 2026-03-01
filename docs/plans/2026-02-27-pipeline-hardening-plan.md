# Pipeline Hardening & Quality Improvements

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Fix mermaid diagram rendering, add smart frame selection, harden the MCP pipeline against data loss and payload overflow, and wire up the visual frame tools so agents actually use them.

**Architecture:** Three workstreams: (1) fix mermaid syntax generation + rendering, (2) replace uniform keyframe extraction with agent-evaluated smart selection, (3) add MCP-level guardrails (schema validation, payload caps, task recovery). Each workstream is independent and can be parallelized.

**Tech Stack:** Python 3.12, mermaid.js (v11.12), FFmpeg, Pillow, FastMCP

---

## Workstream A: Mermaid Diagram Rendering Fixes

### Problem

All 17 mermaid blocks in the stress test output fail to render. Root cause: the ANALYZE_NODE_GRAPH prompt teaches agents to use `\n` for line breaks inside node labels (e.g., `noise[Noise Texture\nScale: 5.0]`), but mermaid.js requires `<br/>` for in-label line breaks. The `\n` is treated as a literal string, not a line break, and in many renderers it breaks the parser entirely.

**Reference:** [vscode-markdown-mermaid](https://github.com/mjbvz/vscode-markdown-mermaid) — uses mermaid.js 11.12.0. Supported syntax:
- Fenced code blocks: ` ```mermaid ... ``` `
- Node labels with HTML breaks: `node_id[Label<br/>Subtitle]`
- Edge labels via pipe syntax: `A -->|label| B`
- `graph LR` for left-to-right flowcharts
- `subgraph` blocks for node groups

### Task 1: Fix Mermaid Prompt + Add Syntax Reference

**Files:**
- Modify: `src/visulize/work/schemas.py:63-84`

**Step 1: Write the failing test**

```python
# tests/test_schemas.py
def test_analyze_node_graph_prompt_uses_br_not_newline():
    """Mermaid labels must use <br/> not \\n for line breaks."""
    from visulize.work.schemas import RESULT_SCHEMAS
    from visulize.work.models import TaskType

    schema = RESULT_SCHEMAS[TaskType.ANALYZE_NODE_GRAPH]
    prompt = schema["_prompt"]
    # Prompt must not teach agents to use \n in labels
    assert "\\n" not in prompt, "Prompt teaches \\n but mermaid requires <br/>"
    # Prompt must mention <br/> syntax
    assert "<br/>" in prompt, "Prompt must teach <br/> for mermaid line breaks"
    # Example in mermaid field must use <br/>
    mermaid_example = schema.get("mermaid", "")
    assert "\\n" not in mermaid_example
```

**Step 2: Run test to verify it fails**

Run: `cd /home/liory/Github/Visulize && python -m pytest tests/test_schemas.py::test_analyze_node_graph_prompt_uses_br_not_newline -v`
Expected: FAIL — prompt currently uses `\\n`

**Step 3: Update the prompt and example**

In `src/visulize/work/schemas.py`, replace the ANALYZE_NODE_GRAPH prompt (lines 65-83):

```python
    TaskType.ANALYZE_NODE_GRAPH: {
        "_description": "Analyze a node graph frame in detail and produce a mermaid diagram.",
        "_prompt": (
            "You are analyzing a high-resolution video frame showing a node graph. "
            "Produce an accurate mermaid flowchart diagram. "
            "STEPS: "
            "1. Identify all visible nodes by their title/label. "
            "2. Trace connections (noodles/wires) between node outputs and inputs. "
            "3. Identify the data flow direction (typically left-to-right). "
            "4. Note any grouped/framed nodes. "
            "5. For each node, identify key parameter values if readable. "
            "MERMAID SYNTAX (strict — diagrams WILL NOT RENDER if violated): "
            "- Use 'graph LR' for left-to-right flow. "
            "- Use descriptive node IDs: noise[Noise Texture] not A[Node]. "
            "- Label edges with socket names: A -->|Color| B "
            "- For multi-line node labels use <br/> NOT backslash-n: "
            "  noise[Noise Texture<br/>Scale: 5.0] "
            "- NEVER use \\n inside square brackets — it breaks the mermaid parser. "
            "- Use subgraph blocks for node groups/frames. "
            "- Avoid parentheses () inside square bracket labels — use <br/> instead. "
            "- Keep node IDs short alphanumeric with underscores: mix_rgb, noise_tex. "
            "- Be accurate to what is VISIBLE — do not invent nodes or connections. "
            "FIGURES: If you used crop_frame or composite_frame to create visual figures, "
            "list them in generated_figures with captions explaining what each shows."
        ),
```

Also fix the example `mermaid` field (line 88):

```python
        "mermaid": "```mermaid\ngraph LR\n  A[Node A] -->|output| B[Node B]\n```",
```

(This example is fine — no `\n` inside labels.)

**Step 4: Run test to verify it passes**

Run: `cd /home/liory/Github/Visulize && python -m pytest tests/test_schemas.py::test_analyze_node_graph_prompt_uses_br_not_newline -v`
Expected: PASS

**Step 5: Commit**

```bash
git add src/visulize/work/schemas.py tests/test_schemas.py
git commit -m "fix: use <br/> not \\n in mermaid node labels prompt"
```

### Task 2: Add Post-Processing Sanitizer for Mermaid Output

The prompt fix prevents future bad output, but agents may still produce `\n` in labels (LLMs are inconsistent). Add a sanitizer that runs at render time.

**Files:**
- Modify: `src/visulize/export/documents.py:902-923`
- Test: `tests/test_documents.py`

**Step 1: Write the failing test**

```python
# tests/test_documents.py — add to existing file
def test_normalize_node_graph_sanitizes_backslash_n():
    """Mermaid labels with \\n should be converted to <br/>."""
    from visulize.export.documents import _normalize_node_graph

    ng = {
        "graph_title": "Test Graph",
        "mermaid": "```mermaid\ngraph LR\n  a[Noise\\nScale: 5] -->|out| b[Mix\\nFac: 0.5]\n```",
    }
    result = _normalize_node_graph(ng)
    mermaid = result["mermaid"]
    # Must not contain \n inside square bracket labels
    import re
    bracket_labels = re.findall(r'\[([^\]]+)\]', mermaid)
    for label in bracket_labels:
        assert "\\n" not in label, f"Label still has \\n: {label}"
        if "Scale" in label or "Fac" in label:
            assert "<br/>" in label, f"Label missing <br/>: {label}"


def test_normalize_node_graph_preserves_valid_mermaid():
    """Valid mermaid with <br/> should pass through unchanged."""
    from visulize.export.documents import _normalize_node_graph

    ng = {
        "mermaid": "```mermaid\ngraph LR\n  a[Noise<br/>Scale: 5] -->|out| b[Mix]\n```",
    }
    result = _normalize_node_graph(ng)
    assert "<br/>" in result["mermaid"]
    assert "\\n" not in result["mermaid"].replace("\n", "")  # real newlines ok, \n literals not
```

**Step 2: Run test to verify it fails**

Run: `cd /home/liory/Github/Visulize && python -m pytest tests/test_documents.py::test_normalize_node_graph_sanitizes_backslash_n -v`
Expected: FAIL — `_normalize_node_graph` doesn't sanitize yet

**Step 3: Add sanitizer to `_normalize_node_graph`**

In `src/visulize/export/documents.py`, in `_normalize_node_graph()`, after the mermaid fence wrapping logic:

```python
def _normalize_node_graph(ng: dict) -> dict:
    mermaid = ng.get("mermaid", ng.get("mermaid_code", ng.get("diagram", "")))
    if mermaid and not mermaid.strip().startswith("```"):
        mermaid = f"```mermaid\n{mermaid}\n```"
    # Sanitize: replace \n inside square-bracket labels with <br/>
    if mermaid:
        mermaid = _sanitize_mermaid_labels(mermaid)
    return {
        "graph_title": ng.get("graph_title", ng.get("title", "Node Graph")),
        "graph_type": ng.get("graph_type", ng.get("type", "")),
        "software": ng.get("software", ""),
        "mermaid": mermaid,
        "nodes": ng.get("nodes", []),
        "connections": ng.get("connections", []),
        "data_flow_description": ng.get("data_flow_description", ng.get("description", "")),
        "generated_figures": ng.get("generated_figures", ng.get("figures", [])),
    }


def _sanitize_mermaid_labels(mermaid: str) -> str:
    """Replace \\n with <br/> inside square-bracket labels in mermaid diagrams."""
    import re
    def _fix_label(match):
        content = match.group(1).replace("\\n", "<br/>")
        return f"[{content}]"
    return re.sub(r'\[([^\]]+)\]', _fix_label, mermaid)
```

**Step 4: Run test to verify it passes**

Run: `cd /home/liory/Github/Visulize && python -m pytest tests/test_documents.py::test_normalize_node_graph_sanitizes_backslash_n tests/test_documents.py::test_normalize_node_graph_preserves_valid_mermaid -v`
Expected: PASS

**Step 5: Commit**

```bash
git add src/visulize/export/documents.py tests/test_documents.py
git commit -m "fix: sanitize \\n to <br/> in mermaid node labels at render time"
```

---

## Workstream B: Smart Frame Selection

### Problem

The current pipeline extracts exactly 3 uniformly-spaced keyframes per section via FFmpeg, then uses hamming-distance dedup on consecutive frames. For a 66-minute video split into 5 chunks with 7 sections each, this produces only 15 total frames (3 per chunk × 5 chunks) shared across 35 sections. Many sections reference the same image — zero visual diversity.

### Design

Replace uniform extraction with a two-phase approach:

1. **Over-sample:** Extract 10 candidate frames per section (cheap FFmpeg calls)
2. **Agent-evaluate:** Pass all 10 to the ANALYZE_FRAMES agent alongside the transcript. Agent returns a ranked selection indicating which frames to keep, which to drop, and why — based on visual uniqueness, alignment with transcript content, and information density.

This means ANALYZE_FRAMES gets more frames as input and gains a new output field: `selected_frames` with indices + rationale.

### Task 3: Increase Frame Extraction Count

**Files:**
- Modify: `src/visulize/pipeline/extract.py:66`
- Modify: `src/visulize/pipeline/runner.py` (where `max_frames` is passed)

**Step 1: Write the failing test**

```python
# tests/test_extract.py — add or create
import pytest
from pathlib import Path
from unittest.mock import patch, MagicMock


def test_extract_keyframes_default_count_is_10():
    """Default max_frames should be 10 for over-sampling."""
    import inspect
    from visulize.pipeline.extract import extract_keyframes
    sig = inspect.signature(extract_keyframes)
    assert sig.parameters["max_frames"].default == 10
```

**Step 2: Run test to verify it fails**

Run: `cd /home/liory/Github/Visulize && python -m pytest tests/test_extract.py::test_extract_keyframes_default_count_is_10 -v`
Expected: FAIL — default is currently 3

**Step 3: Change the default**

In `src/visulize/pipeline/extract.py:66`:
```python
def extract_keyframes(video_path, section, output_dir, max_frames=10):
```

In `src/visulize/pipeline/runner.py`, update the `max_frames` call site to use the job option or the new default:
```python
max_frames = job.options.get("max_frames", 10)
```

**Step 4: Run test to verify it passes**

Run: `cd /home/liory/Github/Visulize && python -m pytest tests/test_extract.py::test_extract_keyframes_default_count_is_10 -v`
Expected: PASS

**Step 5: Commit**

```bash
git add src/visulize/pipeline/extract.py src/visulize/pipeline/runner.py tests/test_extract.py
git commit -m "feat: increase default keyframe extraction from 3 to 10 per section"
```

### Task 4: Add `selected_frames` to ANALYZE_FRAMES Schema

**Files:**
- Modify: `src/visulize/work/schemas.py:28-61`

**Step 1: Write the failing test**

```python
# tests/test_schemas.py — add
def test_analyze_frames_schema_has_selected_frames():
    """ANALYZE_FRAMES result must include selected_frames field."""
    from visulize.work.schemas import RESULT_SCHEMAS
    from visulize.work.models import TaskType

    schema = RESULT_SCHEMAS[TaskType.ANALYZE_FRAMES]
    analysis = schema["analysis"]
    assert "selected_frames" in analysis, "Schema missing selected_frames"
    assert isinstance(analysis["selected_frames"], list)
    # Each entry should have index and reason
    entry = analysis["selected_frames"][0]
    assert "frame_index" in entry
    assert "keep" in entry
    assert "reason" in entry


def test_analyze_frames_prompt_mentions_frame_selection():
    from visulize.work.schemas import RESULT_SCHEMAS
    from visulize.work.models import TaskType

    prompt = RESULT_SCHEMAS[TaskType.ANALYZE_FRAMES]["_prompt"]
    assert "selected_frames" in prompt.lower() or "select" in prompt.lower()
```

**Step 2: Run test to verify it fails**

Run: `cd /home/liory/Github/Visulize && python -m pytest tests/test_schemas.py::test_analyze_frames_schema_has_selected_frames -v`
Expected: FAIL

**Step 3: Update ANALYZE_FRAMES schema**

In `src/visulize/work/schemas.py`, add to the `_prompt` (line 30-39):

```python
    TaskType.ANALYZE_FRAMES: {
        "_description": "Analyze video frames and produce structured visual analysis.",
        "_prompt": (
            "Write concisely. frame_descriptions: 1 sentence each, max 20 words. "
            "section_topic: 5-8 words, name the TECHNIQUE not the activity. "
            "techniques_observed: short canonical names only (e.g., 'Voronoi Texture', not "
            "'Using Voronoi Texture node to create organic patterns'). "
            "NODE GRAPH DETECTION: For each frame, set contains_node_graph=true if "
            "it shows a visual node graph (Blender Geometry Nodes, Shader Editor, "
            "UE Blueprints, Houdini VOPs, Substance Designer, etc.). Set node_graph_type "
            "and node_graph_software accordingly. If no node graph, set contains_node_graph=false "
            "and leave type/software as null. "
            "FRAME SELECTION: You receive 10 candidate frames. Evaluate each for: "
            "(a) visual uniqueness — does it show something different from other frames? "
            "(b) transcript alignment — does it illustrate what is being discussed? "
            "(c) information density — does it contain readable text, parameters, or UI details? "
            "Select 3-5 best frames. Mark the rest for dropping with a reason."
        ),
```

And add the `selected_frames` field to the analysis dict:

```python
        "analysis": {
            # ... existing fields ...
            "selected_frames": [
                {
                    "frame_index": 0,
                    "keep": True,
                    "reason": "Shows unique node graph not in other frames",
                },
                {
                    "frame_index": 1,
                    "keep": False,
                    "reason": "Near-identical to frame 0, same viewport angle",
                },
            ],
        },
```

**Step 4: Run test to verify it passes**

Run: `cd /home/liory/Github/Visulize && python -m pytest tests/test_schemas.py::test_analyze_frames_schema_has_selected_frames tests/test_schemas.py::test_analyze_frames_prompt_mentions_frame_selection -v`
Expected: PASS

**Step 5: Commit**

```bash
git add src/visulize/work/schemas.py tests/test_schemas.py
git commit -m "feat: add selected_frames to ANALYZE_FRAMES for agent-driven frame selection"
```

### Task 5: Apply Frame Selection in Scheduler

After ANALYZE_FRAMES completes, prune the section's `keyframe_paths` to only the selected frames before passing to downstream tasks.

**Files:**
- Modify: `src/visulize/work/scheduler.py`

**Step 1: Write the failing test**

```python
# tests/test_scheduler.py — add
def test_scheduler_prunes_frames_to_selected(tmp_path):
    """Scheduler should filter keyframe_paths based on selected_frames."""
    from visulize.work.scheduler import _apply_frame_selection

    section = {
        "keyframe_paths": [
            "sections/000/keyframes/frame_000.png",
            "sections/000/keyframes/frame_001.png",
            "sections/000/keyframes/frame_002.png",
            "sections/000/keyframes/frame_003.png",
            "sections/000/keyframes/frame_004.png",
        ],
    }
    selected = [
        {"frame_index": 0, "keep": True, "reason": "unique"},
        {"frame_index": 1, "keep": False, "reason": "duplicate"},
        {"frame_index": 2, "keep": True, "reason": "shows params"},
        {"frame_index": 3, "keep": False, "reason": "blurry"},
        {"frame_index": 4, "keep": True, "reason": "different view"},
    ]
    result = _apply_frame_selection(section, selected)
    assert len(result["keyframe_paths"]) == 3
    assert result["keyframe_paths"][0].endswith("frame_000.png")
    assert result["keyframe_paths"][1].endswith("frame_002.png")
    assert result["keyframe_paths"][2].endswith("frame_004.png")


def test_scheduler_frame_selection_handles_missing():
    """If selected_frames is absent, keep all frames."""
    from visulize.work.scheduler import _apply_frame_selection

    section = {"keyframe_paths": ["a.png", "b.png", "c.png"]}
    result = _apply_frame_selection(section, [])
    assert len(result["keyframe_paths"]) == 3


def test_scheduler_frame_selection_keeps_minimum():
    """Even if agent drops all, keep at least 1 frame."""
    from visulize.work.scheduler import _apply_frame_selection

    section = {"keyframe_paths": ["a.png", "b.png"]}
    selected = [
        {"frame_index": 0, "keep": False, "reason": "bad"},
        {"frame_index": 1, "keep": False, "reason": "bad"},
    ]
    result = _apply_frame_selection(section, selected)
    assert len(result["keyframe_paths"]) >= 1
```

**Step 2: Run test to verify it fails**

Run: `cd /home/liory/Github/Visulize && python -m pytest tests/test_scheduler.py::test_scheduler_prunes_frames_to_selected -v`
Expected: FAIL — `_apply_frame_selection` doesn't exist

**Step 3: Implement `_apply_frame_selection`**

In `src/visulize/work/scheduler.py`:

```python
def _apply_frame_selection(section: dict, selected_frames: list[dict]) -> dict:
    """Prune section keyframe_paths based on agent frame selection."""
    paths = section.get("keyframe_paths", [])
    if not selected_frames or not paths:
        return section

    kept_indices = {
        s["frame_index"] for s in selected_frames
        if s.get("keep", True) and s["frame_index"] < len(paths)
    }

    # If agent marked nothing to keep, keep all
    if not kept_indices:
        # Fallback: keep the first frame at minimum
        kept_indices = {0}

    pruned = [p for i, p in enumerate(paths) if i in kept_indices]
    result = dict(section)
    result["keyframe_paths"] = pruned
    return result
```

Then call it from `_try_spawn_annotate()` when building the annotate context — extract `selected_frames` from the ANALYZE_FRAMES result and apply pruning to the section dict before passing it to the annotate task.

**Step 4: Run tests**

Run: `cd /home/liory/Github/Visulize && python -m pytest tests/test_scheduler.py -k "frame_selection" -v`
Expected: PASS

**Step 5: Commit**

```bash
git add src/visulize/work/scheduler.py tests/test_scheduler.py
git commit -m "feat: apply agent-driven frame selection in scheduler"
```

---

## Workstream C: Visual Frame Tool Integration

### Problem

The pipeline has MCP tools (`crop_frame`, `annotate_frame`, `composite_frame`, `numbered_callouts`) but no agent in the pipeline actually uses them. The ANNOTATE_SECTION agent returns `annotations: []` every time because it has no instructions or incentive to produce visual annotations. The ANALYZE_NODE_GRAPH agent has `generated_figures: []` for the same reason — the tools exist but aren't available to the batch-processing subagents.

### Task 6: Add Frame Annotation Instructions to ANNOTATE_SECTION

**Files:**
- Modify: `src/visulize/work/schemas.py:128-146`

**Step 1: Write the failing test**

```python
# tests/test_schemas.py — add
def test_annotate_section_prompt_instructs_annotations():
    """ANNOTATE_SECTION prompt must instruct agents to produce annotations."""
    from visulize.work.schemas import RESULT_SCHEMAS
    from visulize.work.models import TaskType

    prompt = RESULT_SCHEMAS[TaskType.ANNOTATE_SECTION]["_prompt"]
    # Must mention producing annotations
    assert "annotation" in prompt.lower()
    # Must give specific guidance on WHAT to annotate
    assert any(word in prompt.lower() for word in ["highlight", "box", "region", "ui element"])
```

**Step 2: Run test to verify it fails**

Run: `cd /home/liory/Github/Visulize && python -m pytest tests/test_schemas.py::test_annotate_section_prompt_instructs_annotations -v`
Expected: FAIL

**Step 3: Update the ANNOTATE_SECTION prompt**

```python
    TaskType.ANNOTATE_SECTION: {
        "_description": "Combine analysis + summary into annotated section data.",
        "_prompt": (
            "Combine the visual analysis and transcript summary into a structured annotation. "
            "Extract CONCRETE key_techniques — specific tool operations, settings, or methods taught. "
            "Provide an analytical section_title (5-8 words) that captures WHAT is taught, not 'The speaker discusses...' "
            "Do NOT just describe what happens — extract the actionable knowledge. "
            "key_techniques: use short canonical names (3-6 words each). No verbose descriptions. "
            "ANNOTATIONS: For each keyframe, identify 1-3 regions of interest and produce "
            "annotation entries. Highlight: UI panels being discussed, node graphs, parameter "
            "values, viewport features, or any region the transcript references. Use: "
            "- type='box' for UI panels, property editors, parameter groups "
            "- type='highlight' for specific values, node labels, important text "
            "- type='arrow' for data flow direction or sequence indicators "
            "Coordinates are pixel-relative to the frame (estimate from visual context). "
            "Every section should have at least 1 annotation per keyframe."
        ),
```

**Step 4: Run test to verify it passes**

Run: `cd /home/liory/Github/Visulize && python -m pytest tests/test_schemas.py::test_annotate_section_prompt_instructs_annotations -v`
Expected: PASS

**Step 5: Commit**

```bash
git add src/visulize/work/schemas.py tests/test_schemas.py
git commit -m "feat: add frame annotation instructions to ANNOTATE_SECTION prompt"
```

---

## Workstream D: MCP Pipeline Hardening

### Task 7: Add Result Schema Validation to `submit_result`

**Files:**
- Modify: `src/visulize/server.py:144-164`
- Modify: `src/visulize/work/schemas.py` (add validation function)

**Step 1: Write the failing test**

```python
# tests/test_server.py — add
import pytest


def test_submit_result_rejects_empty_result(tmp_path):
    """submit_result should reject results that are empty dicts or missing required fields."""
    from visulize.work.schemas import validate_result
    from visulize.work.models import TaskType

    # Empty result for refine_scenes should fail
    errors = validate_result(TaskType.REFINE_SCENES, {})
    assert len(errors) > 0
    assert any("sections" in e.lower() for e in errors)

    # Valid result should pass
    errors = validate_result(TaskType.REFINE_SCENES, {"sections": [{"title": "test"}]})
    assert len(errors) == 0


def test_submit_result_warns_on_empty_list(tmp_path):
    """A result with an empty sections list should produce a warning."""
    from visulize.work.schemas import validate_result
    from visulize.work.models import TaskType

    errors = validate_result(TaskType.REFINE_SCENES, {"sections": []})
    assert len(errors) > 0
    assert any("empty" in e.lower() for e in errors)
```

**Step 2: Run test to verify it fails**

Run: `cd /home/liory/Github/Visulize && python -m pytest tests/test_server.py::test_submit_result_rejects_empty_result -v`
Expected: FAIL — `validate_result` doesn't exist

**Step 3: Implement `validate_result`**

In `src/visulize/work/schemas.py`, add at the bottom:

```python
def validate_result(task_type, result: dict) -> list[str]:
    """Validate a result dict against its schema. Returns list of error strings."""
    schema = RESULT_SCHEMAS.get(task_type)
    if schema is None:
        return []  # No schema to validate against

    errors = []
    # Skip private keys (_description, _prompt)
    required_keys = [k for k in schema if not k.startswith("_")]

    if not result:
        errors.append(f"Result is empty — expected keys: {required_keys}")
        return errors

    for key in required_keys:
        if key not in result:
            errors.append(f"Missing required field '{key}'")
        elif isinstance(schema[key], list) and isinstance(result[key], list) and len(result[key]) == 0:
            errors.append(f"Field '{key}' is an empty list — expected content")

    return errors
```

Then in `src/visulize/server.py`, in `_handle_submit_result`, add validation before accepting:

```python
from visulize.work.schemas import validate_result

def _handle_submit_result(task_id, job_id, result, storage):
    with _get_job_lock(job_id):
        queue = WorkQueue(storage)
        # Load task to get type for validation
        tasks = storage.load_tasks(job_id)
        task = next((t for t in tasks if t.id == task_id), None)
        if task is None:
            return {"error": f"Task {task_id} not found"}

        warnings = validate_result(task.type, result)
        if warnings:
            logger.warning("Result validation warnings for %s: %s", task_id, warnings)

        task = queue.submit_result(task_id, job_id, result=result)
        scheduler = Scheduler(queue, storage)
        new_tasks = scheduler.evaluate(job_id, task)
        return {
            "status": "completed",
            "task_id": task_id,
            "spawned_tasks": [t.id for t in new_tasks],
            "validation_warnings": warnings,
            # ... existing unlocked field ...
        }
```

**Step 4: Run tests**

Run: `cd /home/liory/Github/Visulize && python -m pytest tests/test_server.py -k "submit_result" -v`
Expected: PASS

**Step 5: Commit**

```bash
git add src/visulize/work/schemas.py src/visulize/server.py tests/test_server.py
git commit -m "feat: add result schema validation to submit_result MCP tool"
```

### Task 8: Add `revert_task` MCP Tool

**Files:**
- Modify: `src/visulize/server.py`
- Modify: `src/visulize/work/queue.py`

**Step 1: Write the failing test**

```python
# tests/test_server.py — add
def test_revert_task_resets_completed_to_pending():
    """revert_task should reset a completed task to pending and clear its result."""
    from visulize.work.queue import WorkQueue
    from visulize.work.models import Task, TaskType, TaskStatus
    from visulize.storage import Storage

    store = Storage(tmp_path)  # use pytest tmp_path fixture
    job_id = "test_job"
    task = Task.create(TaskType.ANALYZE_FRAMES, job_id=job_id, section_index=0)
    task.complete({"analysis": {"section_topic": "test"}})
    store.save_tasks(job_id, [task])

    queue = WorkQueue(store)
    reverted = queue.revert_task(task.id, job_id)
    assert reverted.status == TaskStatus.PENDING
    assert reverted.result is None
    assert reverted.completed_at is None
```

**Step 2: Run test to verify it fails**

Run: `cd /home/liory/Github/Visulize && python -m pytest tests/test_server.py::test_revert_task_resets_completed_to_pending -v`
Expected: FAIL — `revert_task` doesn't exist

**Step 3: Implement `revert_task`**

In `src/visulize/work/queue.py`:

```python
def revert_task(self, task_id: str, job_id: str) -> Task:
    """Revert a completed/failed task to pending, clearing its result."""
    tasks = self._storage.load_tasks(job_id)
    task = next((t for t in tasks if t.id == task_id), None)
    if task is None:
        raise ValueError(f"Task {task_id} not found")
    task.status = TaskStatus.PENDING
    task.result = None
    task.completed_at = None
    task.claimed_at = None
    task.error = None
    self._storage.update_task(job_id, task)
    return task
```

In `src/visulize/server.py`, add the MCP tool:

```python
@mcp.tool()
async def revert_task(task_id: str, job_id: str, cascade: bool = False) -> dict:
    """Revert a completed task to pending, clearing its result.

    Args:
        task_id: The task to revert.
        job_id: The job ID.
        cascade: If true, also delete any tasks spawned by this task's completion.
    """
    storage = _get_storage()
    return _handle_revert_task(task_id, job_id, cascade, storage)
```

```python
def _handle_revert_task(task_id, job_id, cascade, storage):
    with _get_job_lock(job_id):
        queue = WorkQueue(storage)
        reverted = queue.revert_task(task_id, job_id)

        deleted_ids = []
        if cascade:
            tasks = storage.load_tasks(job_id)
            # Find tasks that depend on this one (spawned by its completion)
            downstream = [t for t in tasks if task_id in (t.depends_on or [])]
            for dt in downstream:
                dt.status = TaskStatus.FAILED
                dt.error = f"Cascade-reverted: parent {task_id} was reverted"
                storage.update_task(job_id, dt)
                deleted_ids.append(dt.id)

        return {
            "status": "reverted",
            "task_id": task_id,
            "cascade_affected": deleted_ids,
        }
```

**Step 4: Run tests**

Run: `cd /home/liory/Github/Visulize && python -m pytest tests/test_server.py -k "revert" -v`
Expected: PASS

**Step 5: Commit**

```bash
git add src/visulize/server.py src/visulize/work/queue.py tests/test_server.py
git commit -m "feat: add revert_task MCP tool for pipeline recovery"
```

### Task 9: Add Response Size Cap to `poll_and_claim`

**Files:**
- Modify: `src/visulize/server.py` (the `_handle_poll_and_claim` function)

**Step 1: Write the failing test**

```python
# tests/test_server.py — add
def test_poll_and_claim_response_under_size_cap():
    """poll_and_claim response should be capped to avoid MCP buffer overflow."""
    import json
    # Create a mock response with huge context payloads
    tasks_data = []
    for i in range(10):
        tasks_data.append({
            "id": f"task_{i}",
            "type": "analyze_frames",
            "context": {"data": "x" * 50000},  # 50KB each
        })
    response = json.dumps({"tasks": tasks_data})
    # Should exceed 200KB
    assert len(response) > 200_000

    # The handler should truncate context when response > max_response_chars
    from visulize.server import _truncate_poll_response
    truncated = _truncate_poll_response({"tasks": tasks_data}, max_chars=200_000)
    assert len(json.dumps(truncated)) <= 200_000
```

**Step 2: Run test to verify it fails**

Expected: FAIL — `_truncate_poll_response` doesn't exist

**Step 3: Implement response truncation**

In `src/visulize/server.py`:

```python
import json

_MAX_POLL_RESPONSE_CHARS = 200_000  # 200KB safety cap


def _truncate_poll_response(response: dict, max_chars: int = _MAX_POLL_RESPONSE_CHARS) -> dict:
    """If response exceeds max_chars, progressively strip context from tasks."""
    serialized = json.dumps(response, default=str)
    if len(serialized) <= max_chars:
        return response

    # Phase 1: Strip context payloads, keep compact info
    for task in response.get("tasks", []):
        if "context" in task:
            ctx_keys = list(task["context"].keys()) if isinstance(task["context"], dict) else []
            task["context"] = {"_truncated": True, "keys": ctx_keys}

    serialized = json.dumps(response, default=str)
    if len(serialized) <= max_chars:
        return response

    # Phase 2: Remove context entirely
    for task in response.get("tasks", []):
        task.pop("context", None)

    return response
```

Then call it at the end of `_handle_poll_and_claim`:

```python
result = {"tasks": ..., "groups": ...}
return _truncate_poll_response(result)
```

**Step 4: Run tests**

Run: `cd /home/liory/Github/Visulize && python -m pytest tests/test_server.py -k "poll_and_claim" -v`
Expected: PASS

**Step 5: Commit**

```bash
git add src/visulize/server.py tests/test_server.py
git commit -m "fix: cap poll_and_claim response size to prevent MCP buffer overflow"
```

### Task 10: Add `batch_submit_from_file` MCP Tool

**Files:**
- Modify: `src/visulize/server.py`

**Step 1: Write the failing test**

```python
# tests/test_server.py — add
import json


def test_batch_submit_from_file_reads_results(tmp_path):
    """batch_submit_from_file should read results from a JSON file path."""
    results = {
        "task_1": {"section_title": "Test", "key_techniques": []},
        "task_2": {"section_title": "Test 2", "key_techniques": []},
    }
    results_file = tmp_path / "results.json"
    results_file.write_text(json.dumps(results))

    from visulize.server import _parse_batch_file
    parsed = _parse_batch_file(str(results_file))
    assert len(parsed) == 2
    assert parsed[0]["task_id"] == "task_1"
    assert parsed[1]["task_id"] == "task_2"
```

**Step 2: Run test to verify it fails**

Expected: FAIL — `_parse_batch_file` doesn't exist

**Step 3: Implement**

In `src/visulize/server.py`:

```python
def _parse_batch_file(file_path: str) -> list[dict]:
    """Parse a batch results file. Supports dict {task_id: result} or list [{task_id, result}]."""
    import json
    from pathlib import Path
    data = json.loads(Path(file_path).read_text())
    if isinstance(data, dict):
        return [{"task_id": tid, "result": result} for tid, result in data.items()]
    elif isinstance(data, list):
        return data
    raise ValueError(f"Unexpected batch file format: {type(data)}")


@mcp.tool()
async def batch_submit_from_file(file_path: str, job_id: str) -> dict:
    """Submit multiple task results from a local JSON file.

    The file should be a JSON dict mapping task_id -> result,
    or a JSON list of {task_id, result} objects.

    Args:
        file_path: Path to JSON file with results.
        job_id: The job ID.
    """
    storage = _get_storage()
    submissions = _parse_batch_file(file_path)
    return _handle_batch_submit(submissions, job_id, storage)
```

**Step 4: Run tests**

Run: `cd /home/liory/Github/Visulize && python -m pytest tests/test_server.py -k "batch_submit_from_file" -v`
Expected: PASS

**Step 5: Commit**

```bash
git add src/visulize/server.py tests/test_server.py
git commit -m "feat: add batch_submit_from_file MCP tool for large payload submissions"
```

### Task 11: Graceful TaskStatus Handling in `from_dict`

**Files:**
- Modify: `src/visulize/work/models.py`

**Step 1: Write the failing test**

```python
# tests/test_models.py — add or create
def test_task_from_dict_handles_unknown_status():
    """Unknown status values should not crash from_dict."""
    from visulize.work.models import Task, TaskStatus
    import json

    task_dict = {
        "id": "abc123",
        "job_id": "job1",
        "type": "analyze_frames",
        "status": "in_progress",  # Invalid — should gracefully handle
        "section_index": 0,
        "depends_on": [],
        "context": {},
        "result": None,
        "claimed_at": None,
        "completed_at": None,
        "error": None,
    }
    task = Task.from_dict(task_dict)
    # Should fallback to CLAIMED (closest match) or PENDING
    assert task.status in (TaskStatus.CLAIMED, TaskStatus.PENDING)
```

**Step 2: Run test to verify it fails**

Expected: FAIL — `from_dict` raises `ValueError: 'in_progress' is not a valid TaskStatus`

**Step 3: Fix `from_dict`**

In `src/visulize/work/models.py`, in the `from_dict` classmethod:

```python
@classmethod
def from_dict(cls, d: dict) -> "Task":
    try:
        status = TaskStatus(d["status"])
    except ValueError:
        logger.warning("Unknown task status '%s' for task %s, defaulting to PENDING", d["status"], d.get("id"))
        status = TaskStatus.PENDING
    return cls(
        id=d["id"],
        job_id=d.get("job_id", ""),
        type=TaskType(d["type"]),
        status=status,
        # ... rest unchanged
    )
```

**Step 4: Run test**

Run: `cd /home/liory/Github/Visulize && python -m pytest tests/test_models.py::test_task_from_dict_handles_unknown_status -v`
Expected: PASS

**Step 5: Commit**

```bash
git add src/visulize/work/models.py tests/test_models.py
git commit -m "fix: gracefully handle unknown TaskStatus values in from_dict"
```

---

## Workstream E: Existing Test Suite Verification

### Task 12: Run Full Test Suite

After all changes, verify nothing is broken.

**Step 1: Run all tests**

```bash
cd /home/liory/Github/Visulize && python -m pytest tests/ -x -v
```

Expected: All existing tests pass + all new tests pass.

**Step 2: Commit any fixes**

If any existing tests break, fix them before proceeding.

---

## Summary

| Task | Workstream | What | Files |
|------|-----------|------|-------|
| 1 | A: Mermaid | Fix prompt `\n` → `<br/>` | schemas.py |
| 2 | A: Mermaid | Add render-time sanitizer | documents.py |
| 3 | B: Frames | Increase extraction to 10/section | extract.py, runner.py |
| 4 | B: Frames | Add `selected_frames` to schema | schemas.py |
| 5 | B: Frames | Apply selection in scheduler | scheduler.py |
| 6 | C: Variants | Add annotation instructions to prompt | schemas.py |
| 7 | D: Hardening | Result schema validation | schemas.py, server.py |
| 8 | D: Hardening | `revert_task` MCP tool | server.py, queue.py |
| 9 | D: Hardening | Response size cap for `poll_and_claim` | server.py |
| 10 | D: Hardening | `batch_submit_from_file` MCP tool | server.py |
| 11 | D: Hardening | Graceful `TaskStatus` fallback | models.py |
| 12 | E: Verify | Run full test suite | — |

**Parallelization:** Tasks 1-2 (mermaid), 3-5 (frames), 6 (variants), 7-11 (hardening) are independent workstreams. All can run in parallel with a final merge at Task 12.
