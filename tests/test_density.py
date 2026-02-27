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
        # Create a dense grid-like image (simulating node graph)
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
