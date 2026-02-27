# Visual Frame Pipeline Design

## Problem

Node graph frames (Blender Geometry Nodes, Shader Editor, etc.) show many nodes on screen simultaneously. At 1080p, each node occupies roughly 50x30 pixels — too small for reliable parameter value and socket name extraction. The pipeline needs the ability to crop, zoom, and annotate frame regions for denser inspection, then use the resulting visual variants as explanatory figures in output documents.

## Approach: Hybrid Visual Operations Layer

Composable image processing operations available both as pre-computation (scheduler-triggered) and on-demand (agent-requested via MCP tools). All generated variants are tracked in per-section storage and flow through to document export.

## 1. Visual Operations Module

**File:** `src/visulize/pipeline/frame_ops.py`

Composable image processing functions. Each returns the output path and is a pure function on images with no pipeline knowledge.

### Phase 1 Operations

| Operation | Signature | Output |
|-----------|-----------|--------|
| `crop` | `(frame, x, y, w, h)` | Cropped region at full resolution |
| `grid_split` | `(frame, rows, cols)` | List of tile paths |
| `annotate` | `(frame, annotations)` | Annotated frame (refactored from annotate.py) |
| `numbered_callouts` | `(frame, points[(x,y,label)])` | Frame with numbered circles + legend |

### Phase 2 Operations (future)

| Operation | Description |
|-----------|-------------|
| `zoom_inset` | Magnified region rendered as an inset on the original frame |
| `side_by_side` | Two frames combined horizontally with labels |
| `label_overlay` | Text box overlay at specified position |

### Composite Chain

A `composite(frame, operations)` function applies a sequence of operations in order. Each operation is a dict: `{"type": "crop", "x": 100, ...}`. The output of each step feeds into the next.

## 2. Frame Variants Storage

Generated variants live in a `variants/` subfolder alongside their source frames:

```
sections/005/keyframes/
├── frame_001.png                      # original
└── variants/
    ├── frame_001_crop_0.png           # cropped region
    ├── frame_001_tile_0_0.png         # grid tile
    ├── frame_001_callouts.png         # numbered callouts
    └── manifest.json                  # variant metadata
```

### manifest.json

Tracks provenance for each variant:

```json
{
  "frame_001.png": [
    {
      "variant": "frame_001_crop_0.png",
      "operation": "crop",
      "params": {"x": 100, "y": 50, "w": 800, "h": 600},
      "purpose": "node_graph_region",
      "source_task": "task-abc123"
    }
  ]
}
```

Storage helper functions in `storage.py`:
- `save_variant(job_id, section_index, source_frame, variant_path, metadata)`
- `load_variants(job_id, section_index, source_frame) -> list[dict]`
- `get_best_variant(job_id, section_index, source_frame, purpose) -> Path | None`

## 3. MCP Tools

### New Tools

**`crop_frame(frame_path, x, y, w, h)`**
Crops a region from a frame. Returns `{"cropped_path": "...", "dimensions": [w, h]}`.

**`grid_split_frame(frame_path, rows, cols)`**
Splits a frame into a grid of tiles. Returns `{"tiles": [{"path": "...", "row": 0, "col": 0}, ...]}`.

**`composite_frame(frame_path, operations)`**
Applies a chain of operations in sequence. Each operation: `{"type": "crop|annotate|numbered_callout|...", ...params}`. Returns `{"output_path": "...", "operations_applied": [...]}`.

### Existing Tools (unchanged)

- `annotate_frame` — stays as-is for backward compatibility
- `run_ocr` — unchanged

## 4. Pipeline Integration

### Pre-Split Trigger (Heuristic + Agent)

When ANALYZE_NODE_GRAPH is spawned, the scheduler runs a lightweight density heuristic on flagged frames:

1. Apply Canny edge detection
2. Count edge pixels as a fraction of total pixels
3. If edge density > threshold (e.g., 0.15), pre-split into 2x2 tiles
4. Include tile paths in task context

The agent always has access to `grid_split_frame` and `crop_frame` tools to request finer splits on its own.

### Task Context Enhancement

ANALYZE_NODE_GRAPH context with pre-split tiles:

```json
{
  "flagged_frames": [{
    "frame_path": "/path/frame_001.png",
    "tiles": [
      "/path/variants/frame_001_tile_0_0.png",
      "/path/variants/frame_001_tile_0_1.png",
      "/path/variants/frame_001_tile_1_0.png",
      "/path/variants/frame_001_tile_1_1.png"
    ],
    "node_graph_type": "geometry_nodes",
    "node_graph_software": "Blender"
  }]
}
```

### ANALYZE_NODE_GRAPH Agent Workflow

1. Read full frame for overall structure (data flow direction, node groups)
2. Read tiles for detail (node labels, parameter values, socket names)
3. Call `composite_frame` to produce explanation figures (cropped + callouts)
4. Return mermaid diagram + `generated_figures` in result

### Result Schema Extension

```python
TaskType.ANALYZE_NODE_GRAPH: {
    # ... existing fields ...
    "generated_figures": [
        {
            "path": "path to generated figure",
            "caption": "What this figure shows",
            "purpose": "overview|detail|callout|comparison",
        }
    ],
}
```

## 5. Document Rendering

### knowledge.md

In the Node Graph Diagrams section, each diagram renders:
1. Mermaid flowchart (already implemented)
2. Visual Reference subsection with annotated frame variants inline
3. Callout figures as numbered step illustrations

```markdown
### Grass Scattering Setup (Geometry Nodes)

Points distributed across faces, then instanced with random rotation.

\`\`\`mermaid
graph LR
  dist[Distribute Points] -->|Geometry| inst[Instance on Points]
\`\`\`

**Visual Reference:**

![Node graph overview](../sections/005/keyframes/frame_001.png)
![Region detail: Distribution nodes](../sections/005/keyframes/variants/frame_001_crop_0.png)
![Callout: Key parameters](../sections/005/keyframes/variants/frame_001_callouts.png)
```

### skill.md

Evidence section prefers annotated/callout variants over raw frames when available.

## 6. Implementation Phases

### Phase 1: Node Graph Visual Pipeline (implement now)

- `frame_ops.py`: `crop`, `grid_split`, `annotate` (refactored), `numbered_callouts`, `composite`
- MCP tools: `crop_frame`, `grid_split_frame`, `composite_frame`
- Variant storage with `variants/manifest.json`
- Heuristic pre-split in scheduler (Canny edge density)
- ANALYZE_NODE_GRAPH schema: accept tiles, produce `generated_figures`
- Document export: render variants inline with mermaid diagrams

### Phase 2: Extended Visual Operations (future)

- `zoom_inset`, `side_by_side`, `label_overlay` operations
- General-purpose figure generation for non-node-graph sections
- Agent-driven explanation figures in ANNOTATE_SECTION
- skill.md Evidence preferring annotated variants

### Phase 3: Smart Composition (future)

- Auto-suggest compositions based on section content
- Template-based figure layouts
- Quality scoring for generated variants

## Files Modified (Phase 1)

| File | Changes |
|------|---------|
| `src/visulize/pipeline/frame_ops.py` | **New** — composable image operations |
| `src/visulize/pipeline/annotate.py` | Refactor: delegate to frame_ops internals |
| `src/visulize/server.py` | Add `crop_frame`, `grid_split_frame`, `composite_frame` MCP tools |
| `src/visulize/storage.py` | Add variant storage helpers |
| `src/visulize/work/scheduler.py` | Heuristic pre-split when spawning ANALYZE_NODE_GRAPH |
| `src/visulize/work/schemas.py` | Add `generated_figures` to ANALYZE_NODE_GRAPH schema |
| `src/visulize/export/documents.py` | Render frame variants inline in node graph sections |
| `tests/test_frame_ops.py` | **New** — tests for all operations |
| `tests/test_documents.py` | Tests for variant rendering in documents |
