# Visual Frame Pipeline Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Add composable image operations (crop, grid-split, callouts) that agents request via MCP tools, with variant storage and inline rendering in output documents.

**Architecture:** A `frame_ops.py` module provides pure image processing functions. MCP tools expose them to agents. The scheduler pre-splits dense node-graph frames using a Canny edge-density heuristic. Variants are stored in `variants/` subfolders with a manifest. Document export renders variants inline alongside mermaid diagrams.

**Tech Stack:** OpenCV (cv2), NumPy, Pillow (already dependencies). No new packages.

---

### Task 1: Core frame operations module — crop and grid_split

**Files:**
- Create: `src/visulize/pipeline/frame_ops.py`
- Create: `tests/test_frame_ops.py`

**Step 1: Write failing tests for crop**

```python
# tests/test_frame_ops.py
"""Tests for composable frame operations."""

import numpy as np
import cv2
import pytest
from pathlib import Path


class TestCrop:
    def _make_frame(self, tmp_path, w=200, h=100):
        img = np.zeros((h, w, 3), dtype=np.uint8)
        img[10:20, 10:20] = (0, 0, 255)  # red square at (10,10)
        path = tmp_path / "frame.png"
        cv2.imwrite(str(path), img)
        return path

    def test_crop_returns_correct_dimensions(self, tmp_path):
        from visulize.pipeline.frame_ops import crop
        frame = self._make_frame(tmp_path)
        out = crop(frame, x=10, y=10, w=50, h=30)
        img = cv2.imread(str(out))
        assert img.shape == (30, 50, 3)

    def test_crop_preserves_content(self, tmp_path):
        from visulize.pipeline.frame_ops import crop
        frame = self._make_frame(tmp_path)
        out = crop(frame, x=10, y=10, w=20, h=20)
        img = cv2.imread(str(out))
        # The red square at (10,10) in the original is at (0,0) in the crop
        assert img[0, 0, 2] == 255  # red channel

    def test_crop_output_path(self, tmp_path):
        from visulize.pipeline.frame_ops import crop
        frame = self._make_frame(tmp_path)
        out = crop(frame, x=0, y=0, w=50, h=50)
        assert out.name.startswith("frame_crop_")
        assert out.parent == frame.parent

    def test_crop_custom_output(self, tmp_path):
        from visulize.pipeline.frame_ops import crop
        frame = self._make_frame(tmp_path)
        custom = tmp_path / "custom.png"
        out = crop(frame, x=0, y=0, w=50, h=50, output_path=custom)
        assert out == custom
        assert custom.exists()

    def test_crop_clamps_to_bounds(self, tmp_path):
        from visulize.pipeline.frame_ops import crop
        frame = self._make_frame(tmp_path, w=100, h=50)
        # Request crop larger than image
        out = crop(frame, x=80, y=30, w=100, h=100)
        img = cv2.imread(str(out))
        assert img.shape[1] == 20  # clamped: 100 - 80
        assert img.shape[0] == 20  # clamped: 50 - 30

    def test_crop_nonexistent_raises(self, tmp_path):
        from visulize.pipeline.frame_ops import crop
        with pytest.raises(FileNotFoundError):
            crop(tmp_path / "nope.png", x=0, y=0, w=10, h=10)
```

**Step 2: Run tests to verify they fail**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/test_frame_ops.py::TestCrop -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'visulize.pipeline.frame_ops'`

**Step 3: Implement crop**

```python
# src/visulize/pipeline/frame_ops.py
"""Composable frame operations — crop, grid-split, annotate, callouts.

Each function is a pure image operation: takes a frame path (+ params),
writes a new image, returns the output path.  No pipeline or storage
knowledge — callers handle variant tracking.
"""

from __future__ import annotations

import logging
from pathlib import Path

import cv2
import numpy as np

logger = logging.getLogger("visulize.frame_ops")


def crop(
    frame_path: str | Path,
    x: int,
    y: int,
    w: int,
    h: int,
    output_path: str | Path | None = None,
) -> Path:
    """Crop a rectangular region from a frame.

    Coordinates are clamped to image bounds.  Returns the output path.
    """
    frame_path = Path(frame_path)
    img = cv2.imread(str(frame_path))
    if img is None:
        raise FileNotFoundError(f"Cannot read image: {frame_path}")

    ih, iw = img.shape[:2]
    x = max(0, min(x, iw - 1))
    y = max(0, min(y, ih - 1))
    w = min(w, iw - x)
    h = min(h, ih - y)

    cropped = img[y : y + h, x : x + w]

    if output_path is None:
        # Auto-name: frame_crop_0.png, frame_crop_1.png, ...
        variants_dir = frame_path.parent
        idx = 0
        while True:
            candidate = variants_dir / f"{frame_path.stem}_crop_{idx}{frame_path.suffix}"
            if not candidate.exists():
                break
            idx += 1
        output_path = candidate

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(output_path), cropped)
    return output_path
```

**Step 4: Run tests to verify they pass**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/test_frame_ops.py::TestCrop -v`
Expected: 6 PASSED

**Step 5: Write failing tests for grid_split**

Add to `tests/test_frame_ops.py`:

```python
class TestGridSplit:
    def _make_frame(self, tmp_path, w=200, h=100):
        img = np.zeros((h, w, 3), dtype=np.uint8)
        # Color each quadrant differently for verification
        img[:50, :100] = (255, 0, 0)    # top-left blue
        img[:50, 100:] = (0, 255, 0)    # top-right green
        img[50:, :100] = (0, 0, 255)    # bottom-left red
        img[50:, 100:] = (255, 255, 0)  # bottom-right cyan
        path = tmp_path / "frame.png"
        cv2.imwrite(str(path), img)
        return path

    def test_2x2_split_returns_4_tiles(self, tmp_path):
        from visulize.pipeline.frame_ops import grid_split
        frame = self._make_frame(tmp_path)
        tiles = grid_split(frame, rows=2, cols=2)
        assert len(tiles) == 4

    def test_2x2_tile_dimensions(self, tmp_path):
        from visulize.pipeline.frame_ops import grid_split
        frame = self._make_frame(tmp_path)
        tiles = grid_split(frame, rows=2, cols=2)
        for tile in tiles:
            img = cv2.imread(str(tile["path"]))
            assert img.shape == (50, 100, 3)

    def test_2x2_tile_content(self, tmp_path):
        from visulize.pipeline.frame_ops import grid_split
        frame = self._make_frame(tmp_path)
        tiles = grid_split(frame, rows=2, cols=2)
        # Top-left tile should be blue
        tl = next(t for t in tiles if t["row"] == 0 and t["col"] == 0)
        img = cv2.imread(str(tl["path"]))
        assert img[0, 0, 0] == 255  # blue channel

    def test_tile_naming(self, tmp_path):
        from visulize.pipeline.frame_ops import grid_split
        frame = self._make_frame(tmp_path)
        tiles = grid_split(frame, rows=2, cols=2)
        names = {Path(t["path"]).name for t in tiles}
        assert "frame_tile_0_0.png" in names
        assert "frame_tile_1_1.png" in names

    def test_3x3_split(self, tmp_path):
        from visulize.pipeline.frame_ops import grid_split
        frame = self._make_frame(tmp_path, w=300, h=300)
        tiles = grid_split(frame, rows=3, cols=3)
        assert len(tiles) == 9

    def test_custom_output_dir(self, tmp_path):
        from visulize.pipeline.frame_ops import grid_split
        frame = self._make_frame(tmp_path)
        out_dir = tmp_path / "tiles"
        tiles = grid_split(frame, rows=2, cols=2, output_dir=out_dir)
        assert all(Path(t["path"]).parent == out_dir for t in tiles)
```

**Step 6: Run tests to verify they fail**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/test_frame_ops.py::TestGridSplit -v`
Expected: FAIL — `ImportError: cannot import name 'grid_split'`

**Step 7: Implement grid_split**

Add to `src/visulize/pipeline/frame_ops.py`:

```python
def grid_split(
    frame_path: str | Path,
    rows: int,
    cols: int,
    output_dir: str | Path | None = None,
) -> list[dict]:
    """Split a frame into a grid of tiles.

    Returns a list of ``{"path": str, "row": int, "col": int}`` dicts.
    """
    frame_path = Path(frame_path)
    img = cv2.imread(str(frame_path))
    if img is None:
        raise FileNotFoundError(f"Cannot read image: {frame_path}")

    if output_dir is None:
        output_dir = frame_path.parent
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    ih, iw = img.shape[:2]
    tile_h = ih // rows
    tile_w = iw // cols

    tiles = []
    for r in range(rows):
        for c in range(cols):
            y1 = r * tile_h
            x1 = c * tile_w
            # Last row/col absorbs remainder pixels
            y2 = ih if r == rows - 1 else y1 + tile_h
            x2 = iw if c == cols - 1 else x1 + tile_w
            tile = img[y1:y2, x1:x2]
            out = output_dir / f"{frame_path.stem}_tile_{r}_{c}{frame_path.suffix}"
            cv2.imwrite(str(out), tile)
            tiles.append({"path": str(out), "row": r, "col": c})

    return tiles
```

**Step 8: Run all frame_ops tests**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/test_frame_ops.py -v`
Expected: 12 PASSED

**Step 9: Commit**

```bash
cd /home/liory/Github/Visulize
git add src/visulize/pipeline/frame_ops.py tests/test_frame_ops.py
git commit -m "feat: add frame_ops module with crop and grid_split operations"
```

---

### Task 2: Numbered callouts and composite chain

**Files:**
- Modify: `src/visulize/pipeline/frame_ops.py`
- Modify: `tests/test_frame_ops.py`

**Step 1: Write failing tests for numbered_callouts**

Add to `tests/test_frame_ops.py`:

```python
class TestNumberedCallouts:
    def _make_frame(self, tmp_path, w=400, h=300):
        img = np.ones((h, w, 3), dtype=np.uint8) * 200  # grey background
        path = tmp_path / "frame.png"
        cv2.imwrite(str(path), img)
        return path

    def test_callouts_returns_path(self, tmp_path):
        from visulize.pipeline.frame_ops import numbered_callouts
        frame = self._make_frame(tmp_path)
        out = numbered_callouts(frame, points=[
            {"x": 50, "y": 50, "label": "Noise Texture"},
            {"x": 200, "y": 100, "label": "Color Ramp"},
        ])
        assert out.exists()
        assert "_callouts" in out.name

    def test_callouts_preserves_dimensions(self, tmp_path):
        from visulize.pipeline.frame_ops import numbered_callouts
        frame = self._make_frame(tmp_path)
        out = numbered_callouts(frame, points=[
            {"x": 50, "y": 50, "label": "A"},
        ])
        original = cv2.imread(str(frame))
        result = cv2.imread(str(out))
        assert result.shape == original.shape

    def test_callouts_empty_points(self, tmp_path):
        from visulize.pipeline.frame_ops import numbered_callouts
        frame = self._make_frame(tmp_path)
        out = numbered_callouts(frame, points=[])
        assert out.exists()  # Returns copy even with no points
```

**Step 2: Run to verify fail**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/test_frame_ops.py::TestNumberedCallouts -v`
Expected: FAIL — `ImportError: cannot import name 'numbered_callouts'`

**Step 3: Implement numbered_callouts**

Add to `src/visulize/pipeline/frame_ops.py`:

```python
def numbered_callouts(
    frame_path: str | Path,
    points: list[dict],
    output_path: str | Path | None = None,
    radius: int = 18,
    color: tuple[int, int, int] = (0, 200, 255),  # yellow-ish in BGR
) -> Path:
    """Draw numbered circles at each point with a legend.

    Each point: ``{"x": int, "y": int, "label": str}``.
    Numbers are drawn inside circles on the image.
    Returns the output path.
    """
    frame_path = Path(frame_path)
    img = cv2.imread(str(frame_path))
    if img is None:
        raise FileNotFoundError(f"Cannot read image: {frame_path}")

    for i, pt in enumerate(points):
        cx, cy = int(pt["x"]), int(pt["y"])
        num = str(i + 1)
        # Filled circle
        cv2.circle(img, (cx, cy), radius, color, -1)
        # Black outline
        cv2.circle(img, (cx, cy), radius, (0, 0, 0), 2)
        # Number text centered
        (tw, th), _ = cv2.getTextSize(num, cv2.FONT_HERSHEY_SIMPLEX, 0.6, 2)
        cv2.putText(img, num, (cx - tw // 2, cy + th // 2),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 0), 2)
        # Label next to circle
        label = pt.get("label", "")
        if label:
            cv2.putText(img, label, (cx + radius + 5, cy + 5),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 1)

    if output_path is None:
        output_path = frame_path.parent / f"{frame_path.stem}_callouts{frame_path.suffix}"
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(output_path), img)
    return output_path
```

**Step 4: Run to verify pass**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/test_frame_ops.py::TestNumberedCallouts -v`
Expected: 3 PASSED

**Step 5: Write failing tests for composite**

Add to `tests/test_frame_ops.py`:

```python
class TestComposite:
    def _make_frame(self, tmp_path, w=200, h=100):
        img = np.zeros((h, w, 3), dtype=np.uint8)
        img[10:20, 10:20] = (0, 0, 255)
        path = tmp_path / "frame.png"
        cv2.imwrite(str(path), img)
        return path

    def test_single_crop(self, tmp_path):
        from visulize.pipeline.frame_ops import composite
        frame = self._make_frame(tmp_path)
        out = composite(frame, [{"type": "crop", "x": 0, "y": 0, "w": 50, "h": 50}])
        img = cv2.imread(str(out))
        assert img.shape == (50, 50, 3)

    def test_chain_crop_then_callout(self, tmp_path):
        from visulize.pipeline.frame_ops import composite
        frame = self._make_frame(tmp_path)
        out = composite(frame, [
            {"type": "crop", "x": 0, "y": 0, "w": 100, "h": 50},
            {"type": "numbered_callout", "points": [{"x": 10, "y": 10, "label": "A"}]},
        ])
        img = cv2.imread(str(out))
        assert img.shape[0] == 50
        assert img.shape[1] == 100

    def test_empty_ops_returns_copy(self, tmp_path):
        from visulize.pipeline.frame_ops import composite
        frame = self._make_frame(tmp_path)
        out = composite(frame, [])
        assert out.exists()
        assert out != frame  # should be a copy, not the original

    def test_unknown_op_raises(self, tmp_path):
        from visulize.pipeline.frame_ops import composite
        frame = self._make_frame(tmp_path)
        with pytest.raises(ValueError, match="Unknown operation"):
            composite(frame, [{"type": "teleport"}])
```

**Step 6: Run to verify fail**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/test_frame_ops.py::TestComposite -v`
Expected: FAIL — `ImportError: cannot import name 'composite'`

**Step 7: Implement composite**

Add to `src/visulize/pipeline/frame_ops.py`:

```python
def composite(
    frame_path: str | Path,
    operations: list[dict],
    output_path: str | Path | None = None,
) -> Path:
    """Apply a chain of operations to a frame in sequence.

    Each operation: ``{"type": "crop|annotate|numbered_callout", ...params}``.
    The output of each step feeds into the next.
    Returns the final output path.
    """
    frame_path = Path(frame_path)
    if not frame_path.exists():
        raise FileNotFoundError(f"Cannot read image: {frame_path}")

    current = frame_path
    tmp_dir = frame_path.parent / "_composite_tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)

    for i, op in enumerate(operations):
        op_type = op.get("type", "")
        tmp_out = tmp_dir / f"step_{i}{frame_path.suffix}"

        if op_type == "crop":
            current = crop(current, x=op["x"], y=op["y"], w=op["w"], h=op["h"],
                           output_path=tmp_out)
        elif op_type == "annotate":
            from visulize.pipeline.annotate import draw_annotations
            current = draw_annotations(current, op.get("annotations", []),
                                       output_path=tmp_out)
        elif op_type == "numbered_callout":
            current = numbered_callouts(current, points=op.get("points", []),
                                        output_path=tmp_out)
        else:
            raise ValueError(f"Unknown operation type: {op_type!r}")

    # Move final result to output_path
    if output_path is None:
        output_path = frame_path.parent / f"{frame_path.stem}_composite{frame_path.suffix}"
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    import shutil
    shutil.copy2(str(current), str(output_path))

    # Cleanup temp dir
    shutil.rmtree(str(tmp_dir), ignore_errors=True)

    return output_path
```

**Step 8: Run all frame_ops tests**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/test_frame_ops.py -v`
Expected: 19 PASSED

**Step 9: Commit**

```bash
cd /home/liory/Github/Visulize
git add src/visulize/pipeline/frame_ops.py tests/test_frame_ops.py
git commit -m "feat: add numbered_callouts and composite chain to frame_ops"
```

---

### Task 3: Variant storage helpers

**Files:**
- Modify: `src/visulize/storage.py`
- Modify: `tests/test_storage.py`

**Step 1: Write failing tests**

Add to `tests/test_storage.py`:

```python
class TestVariantStorage:
    def _setup(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        # Create a keyframes directory with a frame
        job_dir = store.get_job_dir(job.id)
        kf_dir = job_dir / "sections" / "005" / "keyframes"
        kf_dir.mkdir(parents=True)
        (kf_dir / "frame_001.png").write_bytes(b"fake png")
        return store, job

    def test_save_and_load_variant(self, tmp_path):
        store, job = self._setup(tmp_path)
        job_dir = store.get_job_dir(job.id)
        variant_path = job_dir / "sections" / "005" / "keyframes" / "variants" / "frame_001_crop_0.png"
        variant_path.parent.mkdir(parents=True)
        variant_path.write_bytes(b"cropped")

        store.save_variant(job.id, section_index=5, source_frame="frame_001.png",
                           variant_path=str(variant_path),
                           metadata={"operation": "crop", "params": {"x": 0}})

        variants = store.load_variants(job.id, section_index=5, source_frame="frame_001.png")
        assert len(variants) == 1
        assert variants[0]["operation"] == "crop"
        assert variants[0]["variant"] == "frame_001_crop_0.png"

    def test_load_variants_empty(self, tmp_path):
        store, job = self._setup(tmp_path)
        variants = store.load_variants(job.id, section_index=5, source_frame="frame_001.png")
        assert variants == []

    def test_multiple_variants(self, tmp_path):
        store, job = self._setup(tmp_path)
        job_dir = store.get_job_dir(job.id)
        v_dir = job_dir / "sections" / "005" / "keyframes" / "variants"
        v_dir.mkdir(parents=True)

        for i, op in enumerate(["crop", "callouts"]):
            vp = v_dir / f"frame_001_{op}_{i}.png"
            vp.write_bytes(b"data")
            store.save_variant(job.id, 5, "frame_001.png", str(vp),
                               {"operation": op})

        variants = store.load_variants(job.id, 5, "frame_001.png")
        assert len(variants) == 2

    def test_get_best_variant(self, tmp_path):
        store, job = self._setup(tmp_path)
        job_dir = store.get_job_dir(job.id)
        v_dir = job_dir / "sections" / "005" / "keyframes" / "variants"
        v_dir.mkdir(parents=True)

        for purpose in ["overview", "detail"]:
            vp = v_dir / f"frame_001_{purpose}.png"
            vp.write_bytes(b"data")
            store.save_variant(job.id, 5, "frame_001.png", str(vp),
                               {"operation": "crop", "purpose": purpose})

        best = store.get_best_variant(job.id, 5, "frame_001.png", purpose="detail")
        assert best is not None
        assert "detail" in best.name
```

**Step 2: Run to verify fail**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/test_storage.py::TestVariantStorage -v`
Expected: FAIL — `AttributeError: 'Storage' object has no attribute 'save_variant'`

**Step 3: Implement variant storage helpers**

Add to `src/visulize/storage.py` (after the existing topic index methods):

```python
    # --- Frame Variants ---

    def _variant_manifest_path(self, job_id: str, section_index: int) -> Path:
        job_dir = self.get_job_dir(job_id)
        return job_dir / "sections" / f"{section_index:03d}" / "keyframes" / "variants" / "manifest.json"

    def save_variant(
        self,
        job_id: str,
        section_index: int,
        source_frame: str,
        variant_path: str,
        metadata: dict,
    ) -> None:
        """Record a generated frame variant in the section's variant manifest."""
        manifest_path = self._variant_manifest_path(job_id, section_index)
        manifest_path.parent.mkdir(parents=True, exist_ok=True)

        manifest: dict = {}
        if manifest_path.exists():
            try:
                manifest = json.loads(manifest_path.read_text())
            except (json.JSONDecodeError, FileNotFoundError):
                pass

        entry = dict(metadata)
        entry["variant"] = Path(variant_path).name

        manifest.setdefault(source_frame, []).append(entry)
        self._atomic_write(manifest_path, json.dumps(manifest, indent=2))

    def load_variants(
        self, job_id: str, section_index: int, source_frame: str
    ) -> list[dict]:
        """Load all variant entries for a source frame."""
        manifest_path = self._variant_manifest_path(job_id, section_index)
        if not manifest_path.exists():
            return []
        try:
            manifest = json.loads(manifest_path.read_text())
        except (json.JSONDecodeError, FileNotFoundError):
            return []
        return manifest.get(source_frame, [])

    def get_best_variant(
        self, job_id: str, section_index: int, source_frame: str, purpose: str
    ) -> Path | None:
        """Return the path to a variant matching the given purpose, or None."""
        variants = self.load_variants(job_id, section_index, source_frame)
        for v in variants:
            if v.get("purpose") == purpose:
                manifest_dir = self._variant_manifest_path(job_id, section_index).parent
                candidate = manifest_dir / v["variant"]
                if candidate.exists():
                    return candidate
        return None
```

**Step 4: Run to verify pass**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/test_storage.py::TestVariantStorage -v`
Expected: 4 PASSED

**Step 5: Run full test suite to check for regressions**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/ -x -q`
Expected: All pass (250+)

**Step 6: Commit**

```bash
cd /home/liory/Github/Visulize
git add src/visulize/storage.py tests/test_storage.py
git commit -m "feat: add variant storage helpers (save/load/get_best)"
```

---

### Task 4: MCP tools — crop_frame, grid_split_frame, composite_frame

**Files:**
- Modify: `src/visulize/server.py`
- Modify: `tests/test_server.py`

**Step 1: Write failing tests**

Add to `tests/test_server.py` — check existing test patterns first. The server tests use `_handle_*` functions or call the MCP tools directly. Since MCP tools are async and test infrastructure may not support full async tool calls, test the handler functions directly.

Add helper + tests:

```python
class TestFrameOpTools:
    """Tests for crop_frame, grid_split_frame, composite_frame MCP tools."""

    def _make_frame(self, tmp_path, w=200, h=100):
        import cv2
        import numpy as np
        img = np.zeros((h, w, 3), dtype=np.uint8)
        img[10:20, 10:20] = (0, 0, 255)
        path = tmp_path / "frame.png"
        cv2.imwrite(str(path), img)
        return path

    @pytest.mark.asyncio
    async def test_crop_frame(self, tmp_path):
        from visulize.server import crop_frame
        frame = self._make_frame(tmp_path)
        result = await crop_frame(str(frame), x=0, y=0, w=50, h=50)
        assert "cropped_path" in result
        assert Path(result["cropped_path"]).exists()
        assert result["dimensions"] == [50, 50]

    @pytest.mark.asyncio
    async def test_grid_split_frame(self, tmp_path):
        from visulize.server import grid_split_frame
        frame = self._make_frame(tmp_path)
        result = await grid_split_frame(str(frame), rows=2, cols=2)
        assert len(result["tiles"]) == 4
        for tile in result["tiles"]:
            assert Path(tile["path"]).exists()

    @pytest.mark.asyncio
    async def test_composite_frame(self, tmp_path):
        from visulize.server import composite_frame
        frame = self._make_frame(tmp_path)
        result = await composite_frame(str(frame), operations=[
            {"type": "crop", "x": 0, "y": 0, "w": 100, "h": 50},
        ])
        assert "output_path" in result
        assert Path(result["output_path"]).exists()
```

**Step 2: Run to verify fail**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/test_server.py::TestFrameOpTools -v`
Expected: FAIL — `ImportError: cannot import name 'crop_frame' from 'visulize.server'`

**Step 3: Implement MCP tools**

Add to `src/visulize/server.py` after the existing `annotate_frame` tool (around line 602):

```python
@mcp.tool()
async def crop_frame(frame_path: str, x: int, y: int, w: int, h: int) -> dict:
    """Crop a rectangular region from a frame at full resolution.

    Use this to isolate specific areas like node editor regions,
    parameter panels, or individual node clusters.

    Args:
        frame_path: Absolute path to the frame image.
        x: Left edge of the crop region (pixels).
        y: Top edge of the crop region (pixels).
        w: Width of the crop region (pixels).
        h: Height of the crop region (pixels).
    """
    from visulize.pipeline.frame_ops import crop
    output = crop(Path(frame_path), x=x, y=y, w=w, h=h)
    import cv2
    img = cv2.imread(str(output))
    dims = [img.shape[1], img.shape[0]] if img is not None else [w, h]
    return {"cropped_path": str(output), "dimensions": dims}


@mcp.tool()
async def grid_split_frame(frame_path: str, rows: int = 2, cols: int = 2) -> dict:
    """Split a frame into a grid of tiles for detailed inspection.

    Useful for dense node graphs where the full frame is too
    information-dense to read labels and parameter values.

    Args:
        frame_path: Absolute path to the frame image.
        rows: Number of rows in the grid (default 2).
        cols: Number of columns in the grid (default 2).
    """
    from visulize.pipeline.frame_ops import grid_split
    tiles = grid_split(Path(frame_path), rows=rows, cols=cols)
    return {"tiles": tiles}


@mcp.tool()
async def composite_frame(frame_path: str, operations: list[dict]) -> dict:
    """Apply a chain of visual operations to a frame.

    Each operation is applied in sequence — the output of one feeds
    into the next.  Use this to produce explanation figures:
    crop a region, then add numbered callouts, then label it.

    Supported operation types:
    - crop: {"type": "crop", "x": int, "y": int, "w": int, "h": int}
    - annotate: {"type": "annotate", "annotations": [{"type": "box", "x": ..., ...}]}
    - numbered_callout: {"type": "numbered_callout", "points": [{"x": int, "y": int, "label": str}]}

    Args:
        frame_path: Absolute path to the source frame.
        operations: List of operation dicts to apply in sequence.
    """
    from visulize.pipeline.frame_ops import composite as _composite
    output = _composite(Path(frame_path), operations)
    return {"output_path": str(output), "operations_applied": len(operations)}
```

**Step 4: Run to verify pass**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/test_server.py::TestFrameOpTools -v`
Expected: 3 PASSED

**Step 5: Run full test suite**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/ -x -q`
Expected: All pass

**Step 6: Commit**

```bash
cd /home/liory/Github/Visulize
git add src/visulize/server.py tests/test_server.py
git commit -m "feat: add crop_frame, grid_split_frame, composite_frame MCP tools"
```

---

### Task 5: Edge-density heuristic and scheduler pre-split

**Files:**
- Create: `src/visulize/pipeline/density.py`
- Modify: `src/visulize/work/scheduler.py`
- Create: `tests/test_density.py`
- Modify: `tests/test_scheduler.py`

**Step 1: Write failing tests for edge density**

```python
# tests/test_density.py
"""Tests for edge density heuristic."""

import cv2
import numpy as np
import pytest


class TestEdgeDensity:
    def test_blank_image_low_density(self, tmp_path):
        from visulize.pipeline.density import edge_density
        img = np.zeros((100, 200, 3), dtype=np.uint8)
        path = tmp_path / "blank.png"
        cv2.imwrite(str(path), img)
        assert edge_density(path) < 0.01

    def test_complex_image_high_density(self, tmp_path):
        from visulize.pipeline.density import edge_density
        # Create a checkerboard pattern (lots of edges)
        img = np.zeros((100, 200, 3), dtype=np.uint8)
        for y in range(0, 100, 5):
            for x in range(0, 200, 5):
                if (x // 5 + y // 5) % 2 == 0:
                    img[y:y+5, x:x+5] = 255
        path = tmp_path / "checker.png"
        cv2.imwrite(str(path), img)
        assert edge_density(path) > 0.05

    def test_nonexistent_returns_zero(self, tmp_path):
        from visulize.pipeline.density import edge_density
        assert edge_density(tmp_path / "nope.png") == 0.0


class TestShouldPreSplit:
    def test_dense_returns_true(self, tmp_path):
        from visulize.pipeline.density import should_presplit
        # Fake a node graph-like image with lots of lines and text
        img = np.ones((100, 200, 3), dtype=np.uint8) * 40
        for y in range(10, 90, 8):
            cv2.line(img, (10, y), (190, y), (200, 200, 200), 1)
        for x in range(10, 190, 15):
            cv2.line(img, (x, 10), (x, 90), (200, 200, 200), 1)
        path = tmp_path / "dense.png"
        cv2.imwrite(str(path), img)
        assert should_presplit(path) is True

    def test_simple_returns_false(self, tmp_path):
        from visulize.pipeline.density import should_presplit
        img = np.ones((100, 200, 3), dtype=np.uint8) * 128
        path = tmp_path / "simple.png"
        cv2.imwrite(str(path), img)
        assert should_presplit(path) is False
```

**Step 2: Run to verify fail**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/test_density.py -v`
Expected: FAIL — `ModuleNotFoundError`

**Step 3: Implement density module**

```python
# src/visulize/pipeline/density.py
"""Edge-density heuristic for deciding whether to pre-split frames."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np


def edge_density(frame_path: str | Path) -> float:
    """Compute the fraction of edge pixels in a frame using Canny.

    Returns 0.0 for unreadable/missing images.
    """
    frame_path = Path(frame_path)
    img = cv2.imread(str(frame_path), cv2.IMREAD_GRAYSCALE)
    if img is None:
        return 0.0

    edges = cv2.Canny(img, 50, 150)
    return float(np.count_nonzero(edges)) / edges.size


def should_presplit(frame_path: str | Path, threshold: float = 0.08) -> bool:
    """Return True if the frame is dense enough to benefit from grid splitting."""
    return edge_density(frame_path) > threshold
```

**Step 4: Run to verify pass**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/test_density.py -v`
Expected: 4 PASSED

**Step 5: Write failing scheduler test for pre-split**

Add to `tests/test_scheduler.py` inside `TestNodeGraphSpawning`:

```python
    def test_presplit_tiles_included_when_dense(self, tmp_path):
        """When a flagged frame is dense, pre-split tiles should be in context."""
        import cv2
        import numpy as np

        store, job, queue, scheduler = self._setup(tmp_path)

        # Create a dense frame file
        job_dir = store.get_job_dir(job.id)
        sec_dir = job_dir / "sections" / "005" / "keyframes"
        sec_dir.mkdir(parents=True)
        img = np.ones((100, 200, 3), dtype=np.uint8) * 40
        for y in range(10, 90, 6):
            cv2.line(img, (10, y), (190, y), (200, 200, 200), 1)
        for x in range(10, 190, 10):
            cv2.line(img, (x, 10), (x, 90), (200, 200, 200), 1)
        frame_path = sec_dir / "frame_000.png"
        cv2.imwrite(str(frame_path), img)

        t = queue.create_task(
            job.id, TaskType.ANALYZE_FRAMES,
            section_index=5,
            context={
                "frame_paths": [str(frame_path)],
                "transcript": "nodes",
                "section_index": 5,
                "timestamp_range": [0, 10],
            },
        )
        queue.claim(t.id, job.id)
        queue.submit_result(t.id, job.id, result={
            "analysis": {
                "frame_descriptions": [
                    {"description": "Node editor", "contains_node_graph": True,
                     "node_graph_type": "geometry_nodes", "node_graph_software": "Blender"},
                ],
            }
        })
        new = scheduler.evaluate(job.id, t)
        ng_tasks = [t for t in new if t.type == TaskType.ANALYZE_NODE_GRAPH]
        assert len(ng_tasks) == 1
        flagged = ng_tasks[0].context["flagged_frames"][0]
        assert "tiles" in flagged
        assert len(flagged["tiles"]) == 4  # 2x2 grid

    def test_no_presplit_for_simple_frame(self, tmp_path):
        """When a flagged frame is NOT dense, no tiles in context."""
        import cv2
        import numpy as np

        store, job, queue, scheduler = self._setup(tmp_path)

        job_dir = store.get_job_dir(job.id)
        sec_dir = job_dir / "sections" / "003" / "keyframes"
        sec_dir.mkdir(parents=True)
        img = np.ones((100, 200, 3), dtype=np.uint8) * 128
        frame_path = sec_dir / "frame_000.png"
        cv2.imwrite(str(frame_path), img)

        t = queue.create_task(
            job.id, TaskType.ANALYZE_FRAMES,
            section_index=3,
            context={
                "frame_paths": [str(frame_path)],
                "transcript": "nodes",
                "section_index": 3,
                "timestamp_range": [0, 10],
            },
        )
        queue.claim(t.id, job.id)
        queue.submit_result(t.id, job.id, result={
            "analysis": {
                "frame_descriptions": [
                    {"description": "Simple graph", "contains_node_graph": True,
                     "node_graph_type": "geometry_nodes", "node_graph_software": "Blender"},
                ],
            }
        })
        new = scheduler.evaluate(job.id, t)
        ng_tasks = [t for t in new if t.type == TaskType.ANALYZE_NODE_GRAPH]
        assert len(ng_tasks) == 1
        flagged = ng_tasks[0].context["flagged_frames"][0]
        assert "tiles" not in flagged or len(flagged.get("tiles", [])) == 0
```

**Step 6: Run to verify fail**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/test_scheduler.py::TestNodeGraphSpawning::test_presplit_tiles_included_when_dense -v`
Expected: FAIL — no `tiles` in flagged_frames

**Step 7: Modify scheduler to pre-split**

In `src/visulize/work/scheduler.py`, modify `_try_spawn_node_graph_analysis` to run the density heuristic and pre-split dense frames.

At the top of `scheduler.py`, add import:

```python
from visulize.pipeline.density import should_presplit
from visulize.pipeline.frame_ops import grid_split
```

In `_try_spawn_node_graph_analysis`, after building the `flagged_frames` list (before idempotent check), add pre-split logic:

```python
        # Pre-split dense frames into 2x2 tiles for detailed inspection
        for ff in flagged_frames:
            frame_path = ff["frame_path"]
            try:
                if should_presplit(frame_path):
                    from pathlib import Path
                    out_dir = Path(frame_path).parent / "variants"
                    tiles = grid_split(frame_path, rows=2, cols=2, output_dir=out_dir)
                    ff["tiles"] = [t["path"] for t in tiles]
            except Exception:
                pass  # Pre-split is best-effort; don't block task creation
```

**Step 8: Run to verify pass**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/test_scheduler.py::TestNodeGraphSpawning -v`
Expected: 7 PASSED (5 existing + 2 new)

**Step 9: Run full test suite**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/ -x -q`
Expected: All pass

**Step 10: Commit**

```bash
cd /home/liory/Github/Visulize
git add src/visulize/pipeline/density.py src/visulize/work/scheduler.py tests/test_density.py tests/test_scheduler.py
git commit -m "feat: add edge-density heuristic and scheduler pre-split for node graph frames"
```

---

### Task 6: Schema update — generated_figures in ANALYZE_NODE_GRAPH result

**Files:**
- Modify: `src/visulize/work/schemas.py`
- Modify: `tests/test_scheduler.py`

**Step 1: Write failing test**

Add to `tests/test_scheduler.py` inside `TestNodeGraphSpawning`:

```python
    def test_schema_has_generated_figures(self):
        """ANALYZE_NODE_GRAPH schema should include generated_figures field."""
        from visulize.work.schemas import get_schema
        schema = get_schema("analyze_node_graph")
        assert "generated_figures" in schema
        assert isinstance(schema["generated_figures"], list)
        fig = schema["generated_figures"][0]
        assert "path" in fig
        assert "caption" in fig
        assert "purpose" in fig
```

**Step 2: Run to verify fail**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/test_scheduler.py::TestNodeGraphSpawning::test_schema_has_generated_figures -v`
Expected: FAIL — `"generated_figures" not in schema`

**Step 3: Add generated_figures to schema**

In `src/visulize/work/schemas.py`, add to `TaskType.ANALYZE_NODE_GRAPH` schema dict, after `"data_flow_description"`:

```python
        "generated_figures": [
            {
                "path": "path to generated figure",
                "caption": "What this figure shows",
                "purpose": "overview|detail|callout|comparison",
            }
        ],
```

Also update the `_prompt` to mention figure generation:

Add to the end of the `_prompt` string: `"FIGURES: If you used crop_frame or composite_frame to create visual figures, " "list them in generated_figures with captions explaining what each shows."`

**Step 4: Run to verify pass**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/test_scheduler.py::TestNodeGraphSpawning -v`
Expected: All PASSED

**Step 5: Commit**

```bash
cd /home/liory/Github/Visulize
git add src/visulize/work/schemas.py tests/test_scheduler.py
git commit -m "feat: add generated_figures to ANALYZE_NODE_GRAPH schema"
```

---

### Task 7: Document export — render frame variants inline

**Files:**
- Modify: `src/visulize/export/documents.py`
- Modify: `tests/test_documents.py`

**Step 1: Write failing test**

Add to `tests/test_documents.py`:

```python
class TestVariantRendering:
    def test_generated_figures_rendered_in_knowledge(self, tmp_path):
        """knowledge.md renders generated_figures from node graphs inline."""
        context = _make_rich_context()
        context["node_graphs"] = {
            1: {
                "graph_title": "Grass Distribution",
                "graph_type": "geometry_nodes",
                "software": "Blender",
                "mermaid": "```mermaid\ngraph LR\n  A --> B\n```",
                "data_flow_description": "Points on faces.",
                "generated_figures": [
                    {
                        "path": "../sections/001/keyframes/variants/frame_001_crop_0.png",
                        "caption": "Distribution node cluster detail",
                        "purpose": "detail",
                    },
                    {
                        "path": "../sections/001/keyframes/variants/frame_001_callouts.png",
                        "caption": "Key parameters annotated",
                        "purpose": "callout",
                    },
                ],
            }
        }
        path = compile_knowledge_doc(context, tmp_path / "output")
        text = path.read_text()
        assert "Distribution node cluster detail" in text
        assert "Key parameters annotated" in text
        assert "variants/frame_001_crop_0.png" in text
        assert "variants/frame_001_callouts.png" in text

    def test_no_figures_when_absent(self, tmp_path):
        """No Visual Reference section when generated_figures is empty."""
        context = _make_rich_context()
        context["node_graphs"] = {
            1: {
                "graph_title": "Simple Graph",
                "mermaid": "```mermaid\ngraph LR\n  A --> B\n```",
            }
        }
        path = compile_knowledge_doc(context, tmp_path / "output")
        text = path.read_text()
        assert "**Visual Reference:**" not in text
```

**Step 2: Run to verify fail**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/test_documents.py::TestVariantRendering -v`
Expected: FAIL — `"Distribution node cluster detail" not in text`

**Step 3: Modify documents.py to render generated_figures**

In `src/visulize/export/documents.py`, find the collected Node Graph Diagrams section (around line 836). After rendering the mermaid code and metadata for each node graph, add figure rendering:

```python
            # Render generated visual figures inline
            figures = ng.get("generated_figures", [])
            if figures:
                lines.append("**Visual Reference:**")
                lines.append("")
                for fig in figures:
                    fig_path = fig.get("path", "")
                    caption = fig.get("caption", "Visual reference")
                    lines.append(f"![{caption}]({fig_path})")
                lines.append("")
```

This goes right after the node list rendering and before the closing of the `for si in sorted(...)` loop in the collected section.

Also update `_normalize_node_graph` to pass through `generated_figures`:

```python
    # In _normalize_node_graph, add after existing normalization:
    result["generated_figures"] = raw.get("generated_figures", raw.get("figures", []))
```

**Step 4: Run to verify pass**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/test_documents.py::TestVariantRendering -v`
Expected: 2 PASSED

**Step 5: Run full test suite**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/ -x -q`
Expected: All pass

**Step 6: Commit**

```bash
cd /home/liory/Github/Visulize
git add src/visulize/export/documents.py tests/test_documents.py
git commit -m "feat: render generated_figures from node graph analysis in knowledge.md"
```

---

### Task 8: Final integration — full test suite and verification

**Files:**
- No new files — just run verification

**Step 1: Run full test suite**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/ -v`
Expected: All pass (260+ tests)

**Step 2: Verify no import issues**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -c "from visulize.pipeline.frame_ops import crop, grid_split, numbered_callouts, composite; print('frame_ops OK')"`

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -c "from visulize.pipeline.density import edge_density, should_presplit; print('density OK')"`

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -c "from visulize.server import crop_frame, grid_split_frame, composite_frame; print('server OK')"`

Expected: All print OK

**Step 3: Commit any remaining changes**

If any loose changes:
```bash
cd /home/liory/Github/Visulize
git status
# Only commit if there are unstaged changes
```
