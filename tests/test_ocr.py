"""Tests for OCR module."""

from unittest.mock import patch, MagicMock
from pathlib import Path
from visulize.pipeline.ocr import extract_text


class TestExtractText:
    @patch("visulize.pipeline.ocr._reader", None)
    @patch("visulize.pipeline.ocr._get_reader")
    def test_returns_detected_regions(self, mock_get_reader, tmp_path):
        mock_reader = MagicMock()
        mock_get_reader.return_value = mock_reader
        mock_reader.readtext.return_value = [
            ([[10, 20], [100, 20], [100, 40], [10, 40]], "Smoothness", 0.95),
            ([[10, 50], [100, 50], [100, 70], [10, 70]], "0.7", 0.88),
        ]
        frame = tmp_path / "frame.png"
        frame.write_bytes(b"\x89PNG\r\n")
        results = extract_text(frame)
        assert len(results) == 2
        assert results[0]["text"] == "Smoothness"
        assert results[0]["confidence"] == 0.95
        assert "bbox" in results[0]
