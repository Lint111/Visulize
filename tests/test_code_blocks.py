"""Tests for code block extraction pipeline."""

from __future__ import annotations

import pytest

from visulize.work.models import TaskType


class TestCodeBlockTaskType:
    def test_extract_code_blocks_type_exists(self):
        assert TaskType.EXTRACT_CODE_BLOCKS == "extract_code_blocks"
