"""Tests for code block extraction pipeline."""

from __future__ import annotations

import pytest

from visulize.work.models import TaskType
from visulize.work.schemas import RESULT_SCHEMAS


class TestCodeBlockTaskType:
    def test_extract_code_blocks_type_exists(self):
        assert TaskType.EXTRACT_CODE_BLOCKS == "extract_code_blocks"


class TestCodeBlockSchemas:
    def test_analyze_frames_has_code_detection_fields(self):
        schema = RESULT_SCHEMAS[TaskType.ANALYZE_FRAMES]
        frame_desc = schema["analysis"]["frame_descriptions"][0]
        assert "contains_code_block" in frame_desc
        assert "code_language" in frame_desc
        assert "code_context" in frame_desc

    def test_extract_code_blocks_schema_exists(self):
        schema = RESULT_SCHEMAS[TaskType.EXTRACT_CODE_BLOCKS]
        assert "code_blocks" in schema
        block = schema["code_blocks"][0]
        assert "code" in block
        assert "language" in block
        assert "source" in block
        assert "context" in block
        assert "complete" in block

    def test_extract_code_blocks_has_prompt(self):
        schema = RESULT_SCHEMAS[TaskType.EXTRACT_CODE_BLOCKS]
        assert "_prompt" in schema
        assert "OCR" in schema["_prompt"] or "code" in schema["_prompt"].lower()
