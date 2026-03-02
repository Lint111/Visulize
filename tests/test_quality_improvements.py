"""Tests for output quality improvement features."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from visulize.work.models import TaskType
from visulize.work.schemas import RESULT_SCHEMAS


class TestCodeBlockConsolidation:
    def test_extract_function_name_csharp(self):
        from visulize.export.documents import _extract_function_name

        assert _extract_function_name("float CalculateDensity(Vector2 point)\n{\n    return 0;\n}") == "CalculateDensity"
        assert _extract_function_name("void Update()\n{\n}") == "Update"
        assert _extract_function_name("static float SmoothingKernel(float r, float d)\n{}") == "SmoothingKernel"
        assert _extract_function_name("x = 1;") is None
        assert _extract_function_name("Vector2[] positions;") is None

    def test_consolidate_keeps_most_complete(self):
        from visulize.export.documents import _consolidate_code_blocks

        blocks = [
            {"code": "void Update()\n{\n    // v1\n}", "language": "csharp", "context": "First version", "source": "visual", "complete": True},
            {"code": "void Update()\n{\n    velocity += gravity * dt;\n    position += velocity * dt;\n    ResolveCollisions();\n}", "language": "csharp", "context": "Final version", "source": "visual", "complete": True},
        ]
        result = _consolidate_code_blocks(blocks)
        assert len(result) == 1
        assert "ResolveCollisions" in result[0]["code"]

    def test_consolidate_preserves_unique_functions(self):
        from visulize.export.documents import _consolidate_code_blocks

        blocks = [
            {"code": "void Update() { }", "language": "csharp", "context": "Loop", "source": "visual", "complete": True},
            {"code": "float CalculateDensity(Vector2 p) { return 0; }", "language": "csharp", "context": "Density", "source": "visual", "complete": True},
        ]
        result = _consolidate_code_blocks(blocks)
        assert len(result) == 2

    def test_consolidate_handles_non_function_code(self):
        from visulize.export.documents import _consolidate_code_blocks

        blocks = [
            {"code": "Vector2[] positions;\nVector2[] velocities;", "language": "csharp", "context": "Variables", "source": "visual", "complete": True},
            {"code": "void Update() { }", "language": "csharp", "context": "Loop", "source": "visual", "complete": True},
        ]
        result = _consolidate_code_blocks(blocks)
        assert len(result) == 2
