"""Tests for frame annotation."""

from pathlib import Path
from visulize.pipeline.annotate import draw_annotations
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
