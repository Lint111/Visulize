"""Tests for frame operations -- crop, grid_split, numbered_callouts, composite."""

from pathlib import Path

import cv2
import numpy as np
import pytest

from visulize.pipeline.frame_ops import crop, grid_split, numbered_callouts, composite


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_frame(tmp_path, name, h, w, color=(128, 128, 128)):
    """Create a solid-colour test frame and return its path."""
    img = np.full((h, w, 3), color, dtype=np.uint8)
    p = tmp_path / name
    cv2.imwrite(str(p), img)
    return p


def _make_quadrant_frame(tmp_path, name="quad.png", size=100):
    """Create a frame with distinct colours per quadrant (2x2).

    Top-left: red (0,0,255 in BGR), Top-right: green (0,255,0),
    Bottom-left: blue (255,0,0), Bottom-right: white (255,255,255).
    """
    img = np.zeros((size, size * 2, 3), dtype=np.uint8)
    half_h, half_w = size // 2, size
    img[0:half_h, 0:half_w] = (0, 0, 255)        # top-left  red
    img[0:half_h, half_w:] = (0, 255, 0)          # top-right green
    img[half_h:, 0:half_w] = (255, 0, 0)          # bottom-left blue
    img[half_h:, half_w:] = (255, 255, 255)        # bottom-right white
    p = tmp_path / name
    cv2.imwrite(str(p), img)
    return p


# ===================================================================
# TestCrop
# ===================================================================

class TestCrop:
    def test_crop_returns_correct_dimensions(self, tmp_path):
        frame = _make_frame(tmp_path, "frame.png", h=100, w=200)
        out = crop(frame, x=10, y=10, w=50, h=30)
        result = cv2.imread(str(out))
        assert result.shape[:2] == (30, 50)

    def test_crop_preserves_content(self, tmp_path):
        # Place a red square at (10,10) in a black image, then crop it.
        img = np.zeros((100, 200, 3), dtype=np.uint8)
        img[10:20, 10:20] = (0, 0, 255)  # red in BGR
        frame = tmp_path / "red.png"
        cv2.imwrite(str(frame), img)

        out = crop(frame, x=10, y=10, w=10, h=10)
        result = cv2.imread(str(out))
        # The entire crop should be red.
        assert np.all(result[:, :, 2] == 255), "Red channel should be 255"
        assert np.all(result[:, :, 0] == 0), "Blue channel should be 0"

    def test_crop_output_path(self, tmp_path):
        frame = _make_frame(tmp_path, "shot.png", h=50, w=50)
        out = crop(frame, x=0, y=0, w=10, h=10)
        assert "_crop_" in out.name
        assert out.suffix == ".png"
        assert out.parent == tmp_path / "variants"

    def test_crop_custom_output(self, tmp_path):
        frame = _make_frame(tmp_path, "frame.png", h=50, w=50)
        custom = tmp_path / "my_crop.png"
        out = crop(frame, x=0, y=0, w=10, h=10, output_path=custom)
        assert out == custom
        assert custom.exists()

    def test_crop_clamps_to_bounds(self, tmp_path):
        frame = _make_frame(tmp_path, "small.png", h=30, w=40)
        # Request a region that extends beyond the image.
        out = crop(frame, x=20, y=10, w=100, h=100)
        result = cv2.imread(str(out))
        # Width clamped: 40-20 = 20; Height clamped: 30-10 = 20
        assert result.shape[1] <= 40
        assert result.shape[0] <= 30
        assert result.shape[0] > 0
        assert result.shape[1] > 0

    def test_crop_nonexistent_raises(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            crop(tmp_path / "nope.png", x=0, y=0, w=10, h=10)


# ===================================================================
# TestGridSplit
# ===================================================================

class TestGridSplit:
    def test_2x2_split_returns_4_tiles(self, tmp_path):
        frame = _make_frame(tmp_path, "frame.png", h=100, w=200)
        tiles = grid_split(frame, rows=2, cols=2)
        assert len(tiles) == 4

    def test_2x2_tile_dimensions(self, tmp_path):
        frame = _make_frame(tmp_path, "frame.png", h=100, w=200)
        tiles = grid_split(frame, rows=2, cols=2)
        for t in tiles:
            tile_img = cv2.imread(t["path"])
            assert tile_img.shape[:2] == (50, 100)

    def test_2x2_tile_content(self, tmp_path):
        # 100h x 200w quadrant frame.
        frame = _make_quadrant_frame(tmp_path, size=100)
        tiles = grid_split(frame, rows=2, cols=2)

        tile_map = {(t["row"], t["col"]): t["path"] for t in tiles}

        tl = cv2.imread(tile_map[(0, 0)])
        assert tuple(tl[0, 0]) == (0, 0, 255), "Top-left should be red"

        tr = cv2.imread(tile_map[(0, 1)])
        assert tuple(tr[0, 0]) == (0, 255, 0), "Top-right should be green"

        bl = cv2.imread(tile_map[(1, 0)])
        assert tuple(bl[0, 0]) == (255, 0, 0), "Bottom-left should be blue"

        br = cv2.imread(tile_map[(1, 1)])
        assert tuple(br[0, 0]) == (255, 255, 255), "Bottom-right should be white"

    def test_tile_naming(self, tmp_path):
        frame = _make_frame(tmp_path, "scene.png", h=100, w=100)
        tiles = grid_split(frame, rows=2, cols=2)
        names = {Path(t["path"]).name for t in tiles}
        assert "scene_tile_0_0.png" in names
        assert "scene_tile_0_1.png" in names
        assert "scene_tile_1_0.png" in names
        assert "scene_tile_1_1.png" in names

    def test_3x3_split(self, tmp_path):
        frame = _make_frame(tmp_path, "big.png", h=300, w=300)
        tiles = grid_split(frame, rows=3, cols=3)
        assert len(tiles) == 9
        for t in tiles:
            tile_img = cv2.imread(t["path"])
            assert tile_img.shape[:2] == (100, 100)

    def test_custom_output_dir(self, tmp_path):
        frame = _make_frame(tmp_path, "frame.png", h=100, w=100)
        out_dir = tmp_path / "tiles"
        out_dir.mkdir()
        tiles = grid_split(frame, rows=2, cols=2, output_dir=out_dir)
        for t in tiles:
            assert Path(t["path"]).parent == out_dir

    def test_non_divisible_dimensions(self, tmp_path):
        # 101x203: last row/col should absorb remainder.
        frame = _make_frame(tmp_path, "odd.png", h=101, w=203)
        tiles = grid_split(frame, rows=2, cols=3)
        assert len(tiles) == 6
        # Verify all tiles together cover the full image.
        total_h = set()
        total_w = set()
        for t in tiles:
            tile_img = cv2.imread(t["path"])
            total_h.add((t["row"], tile_img.shape[0]))
            total_w.add((t["col"], tile_img.shape[1]))
        # Sum of unique row heights should equal 101.
        row_heights = {}
        col_widths = {}
        for t in tiles:
            tile_img = cv2.imread(t["path"])
            row_heights[t["row"]] = tile_img.shape[0]
            col_widths[t["col"]] = tile_img.shape[1]
        assert sum(row_heights.values()) == 101
        assert sum(col_widths.values()) == 203


# ===================================================================
# TestNumberedCallouts
# ===================================================================

class TestNumberedCallouts:
    def test_callouts_returns_path(self, tmp_path):
        frame = _make_frame(tmp_path, "frame.png", h=100, w=200)
        points = [{"x": 50, "y": 50, "label": "A"}, {"x": 100, "y": 30, "label": "B"}]
        out = numbered_callouts(frame, points)
        assert out.exists()
        assert "_callouts" in out.name

    def test_callouts_preserves_dimensions(self, tmp_path):
        frame = _make_frame(tmp_path, "frame.png", h=120, w=160)
        points = [{"x": 40, "y": 60, "label": "Center"}]
        out = numbered_callouts(frame, points)
        result = cv2.imread(str(out))
        assert result.shape[:2] == (120, 160)

    def test_callouts_empty_points(self, tmp_path):
        frame = _make_frame(tmp_path, "frame.png", h=80, w=80)
        out = numbered_callouts(frame, [])
        assert out.exists()
        result = cv2.imread(str(out))
        assert result.shape[:2] == (80, 80)


# ===================================================================
# TestComposite
# ===================================================================

class TestComposite:
    def test_single_crop(self, tmp_path):
        frame = _make_frame(tmp_path, "frame.png", h=200, w=300)
        ops = [{"type": "crop", "x": 10, "y": 10, "w": 100, "h": 50}]
        out = composite(frame, ops)
        result = cv2.imread(str(out))
        assert result.shape[:2] == (50, 100)

    def test_chain_crop_then_callout(self, tmp_path):
        frame = _make_frame(tmp_path, "frame.png", h=200, w=300)
        ops = [
            {"type": "crop", "x": 0, "y": 0, "w": 150, "h": 100},
            {"type": "numbered_callout", "points": [{"x": 30, "y": 30, "label": "X"}]},
        ]
        out = composite(frame, ops)
        result = cv2.imread(str(out))
        # After crop the dimensions should be 100x150; callout preserves them.
        assert result.shape[:2] == (100, 150)

    def test_empty_ops_returns_copy(self, tmp_path):
        frame = _make_frame(tmp_path, "frame.png", h=50, w=50)
        out = composite(frame, [])
        assert out.exists()
        assert out != frame  # Must be a different file (copy, not the original).

    def test_unknown_op_raises(self, tmp_path):
        frame = _make_frame(tmp_path, "frame.png", h=50, w=50)
        with pytest.raises(ValueError, match="Unknown operation"):
            composite(frame, [{"type": "bogus"}])
