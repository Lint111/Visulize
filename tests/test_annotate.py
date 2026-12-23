"""Tests for frame annotation."""

from pathlib import Path
from visulize.pipeline.annotate import draw_annotations, normalize_annotations
import numpy as np


class TestDrawAnnotations:
    def test_creates_annotated_image(self, tmp_path):
        import cv2
        img = np.zeros((200, 300, 3), dtype=np.uint8)
        frame_path = tmp_path / "frame.png"
        cv2.imwrite(str(frame_path), img)
        annotations = [{"type": "box", "x": 10, "y": 10, "w": 100, "h": 50, "label": "Test", "color": [0, 0, 255]}]
        output = draw_annotations(frame_path, annotations)
        assert output.exists()
        assert "annotated" in output.name
        result = cv2.imread(str(output))
        assert result.sum() > 0

    def test_custom_output_path(self, tmp_path):
        import cv2
        img = np.zeros((100, 100, 3), dtype=np.uint8)
        frame_path = tmp_path / "frame.png"
        cv2.imwrite(str(frame_path), img)
        custom = tmp_path / "custom_out.png"
        annotations = [{"type": "box", "x": 5, "y": 5, "w": 20, "h": 20}]
        output = draw_annotations(frame_path, annotations, output_path=custom)
        assert output == custom
        assert custom.exists()


class TestNormalizeAnnotations:
    def test_box_normalized_to_pixels(self):
        anns = [{"type": "box", "x": 0.1, "y": 0.2, "w": 0.5, "h": 0.3, "label": "test"}]
        result = normalize_annotations(anns, width=1920, height=1080)
        assert result[0]["x"] == 192
        assert result[0]["y"] == 216
        assert result[0]["w"] == 960
        assert result[0]["h"] == 324
        assert result[0]["label"] == "test"

    def test_arrow_normalized_to_pixels(self):
        anns = [{"type": "arrow", "x1": 0.0, "y1": 0.0, "x2": 1.0, "y2": 1.0}]
        result = normalize_annotations(anns, width=1920, height=1080)
        assert result[0]["x1"] == 0
        assert result[0]["y1"] == 0
        assert result[0]["x2"] == 1920
        assert result[0]["y2"] == 1080

    def test_already_pixel_coords_passthrough(self):
        """Annotations with coords > 1.0 are assumed to be pixel coords (backward compat)."""
        anns = [{"type": "box", "x": 100, "y": 200, "w": 300, "h": 150}]
        result = normalize_annotations(anns, width=1920, height=1080)
        assert result[0]["x"] == 100
        assert result[0]["y"] == 200

    def test_empty_list(self):
        assert normalize_annotations([], width=1920, height=1080) == []


def test_mixed_int_and_fraction_coords_are_normalized():
    anns = [{"type": "highlight", "x": 0, "y": 0.5, "w": 1, "h": 0.25}]
    assert normalize_annotations(anns, width=200, height=100)[0] | {} == {
        "type": "highlight", "x": 0, "y": 50, "w": 200, "h": 25}


def test_float_pixel_coords_draw_without_error(tmp_path):
    import cv2
    frame_path = tmp_path / "frame.png"
    cv2.imwrite(str(frame_path), np.zeros((100, 100, 3), dtype=np.uint8))
    anns = [{"type": "highlight", "x": 10.6, "y": "20", "w": 30.2, "h": 40.0},
            {"type": "arrow", "x1": 1.5, "y1": 2.5, "x2": 50.0, "y2": 60.0, "label": 7}]
    assert draw_annotations(frame_path, anns).exists()
