"""OCR text extraction from video frames via EasyOCR."""

from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger("visulize.ocr")

_reader = None


def _get_reader():
    global _reader
    if _reader is None:
        import easyocr
        _reader = easyocr.Reader(["en"], gpu=False)
    return _reader


def extract_text(frame_path: Path) -> list[dict]:
    reader = _get_reader()
    results = reader.readtext(str(frame_path))
    regions = []
    for bbox, text, confidence in results:
        x_coords = [p[0] for p in bbox]
        y_coords = [p[1] for p in bbox]
        regions.append({
            "text": text,
            "confidence": round(confidence, 3),
            "bbox": {
                "x": int(min(x_coords)),
                "y": int(min(y_coords)),
                "w": int(max(x_coords) - min(x_coords)),
                "h": int(max(y_coords) - min(y_coords)),
            },
        })
    logger.info("OCR found %d text regions in %s", len(regions), frame_path)
    return regions
