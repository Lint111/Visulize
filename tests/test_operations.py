"""Tests for operations.py export."""

import json

from visulize.export.operations import compile_operations


class TestDeadOpsPruning:
    def test_unreferenced_ops_removed(self, tmp_path):
        """Operations not referenced by any sequence should be pruned."""
        context = {
            "operations": [
                {"id": "op_001", "name": "used_op", "category": "general", "parameters": {}},
                {"id": "op_002", "name": "dead_op", "category": "general", "parameters": {}},
            ],
            "sequences": [
                {
                    "name": "seq1",
                    "steps": [{"op": "op_001", "bindings": {}}],
                },
            ],
        }
        path = compile_operations(context, tmp_path)
        result = json.loads(path.read_text())
        op_ids = [op["id"] for op in result["operations"]]
        assert "op_001" in op_ids
        assert "op_002" not in op_ids, "Dead operation should be pruned"

    def test_all_ops_used_none_pruned(self, tmp_path):
        """When all operations are referenced, none should be pruned."""
        context = {
            "operations": [
                {"id": "op_001", "name": "op_a", "category": "general", "parameters": {}},
                {"id": "op_002", "name": "op_b", "category": "general", "parameters": {}},
            ],
            "sequences": [
                {
                    "name": "seq1",
                    "steps": [
                        {"op": "op_001", "bindings": {}},
                        {"op": "op_002", "bindings": {}},
                    ],
                },
            ],
        }
        path = compile_operations(context, tmp_path)
        result = json.loads(path.read_text())
        assert len(result["operations"]) == 2

    def test_legacy_string_steps_count_as_referenced(self, tmp_path):
        """Legacy string-format steps should still mark ops as referenced."""
        context = {
            "operations": [
                {"id": "op_001", "name": "used_op", "category": "general", "parameters": {}},
                {"id": "op_002", "name": "dead_op", "category": "general", "parameters": {}},
            ],
            "sequences": [
                {
                    "name": "seq1",
                    "steps": ["op_001"],
                },
            ],
        }
        path = compile_operations(context, tmp_path)
        result = json.loads(path.read_text())
        op_ids = [op["id"] for op in result["operations"]]
        assert "op_001" in op_ids
        assert "op_002" not in op_ids
