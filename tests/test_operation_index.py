"""Tests for OperationIndex accumulator."""

from visulize.operation_index import OperationIndex


class TestOperationIndex:
    def test_add_section_result(self):
        idx = OperationIndex()
        idx.add_section_result(0, {
            "operations": [
                {"id": "op_001", "name": "add_node", "category": "node_graph",
                 "parameters": {"type": {"type": "string", "required": True}},
                 "description": "Add a node"},
            ],
            "sequence": {"steps": ["op_001"], "bindings": {"op_001.type": "noise"}},
        })
        idx.add_section_result(1, {
            "operations": [
                {"id": "op_001", "name": "set_param", "category": "property_edit",
                 "parameters": {"value": {"type": "number", "required": True}},
                 "description": "Set a parameter"},
            ],
            "sequence": {"steps": ["op_001"], "bindings": {"op_001.value": 5}},
        })
        ctx = idx.to_consolidation_context()
        assert ctx["stats"]["unique_ops"] == 2
        assert ctx["stats"]["total_sequences"] == 2
        assert len(ctx["pre_merged_operations"]) == 2

    def test_deduplicates_by_name_category(self):
        idx = OperationIndex()
        idx.add_section_result(0, {
            "operations": [
                {"id": "op_001", "name": "add_node", "category": "node_graph",
                 "parameters": {"type": {"type": "string"}},
                 "description": "Add a node"},
            ],
        })
        idx.add_section_result(1, {
            "operations": [
                {"id": "op_001", "name": "add_node", "category": "node_graph",
                 "parameters": {"type": {"type": "string"}, "name": {"type": "string"}},
                 "description": "Add a node to the graph editor"},
            ],
        })
        ctx = idx.to_consolidation_context()
        assert ctx["stats"]["unique_ops"] == 1
        merged = ctx["pre_merged_operations"][0]
        assert merged["sections"] == [0, 1]
        # Keeps richer parameter set (section 1 has 2 params)
        assert len(merged["parameters"]) == 2
        # Keeps longer description
        assert "graph editor" in merged["description"]

    def test_to_consolidation_context(self):
        idx = OperationIndex()
        idx.add_section_result(0, {
            "operations": [
                {"id": "op_001", "name": "op_a", "category": "cat_a",
                 "parameters": {}, "description": "A"},
            ],
            "sequence": {"steps": ["op_001"], "bindings": {}},
        })
        ctx = idx.to_consolidation_context()
        assert "pre_merged_operations" in ctx
        assert "section_sequences" in ctx
        assert "stats" in ctx
        assert ctx["stats"]["unique_ops"] == 1
        assert ctx["stats"]["total_sequences"] == 1

    def test_persistence_roundtrip(self):
        idx = OperationIndex()
        idx.add_section_result(0, {
            "operations": [
                {"id": "op_001", "name": "add_node", "category": "node_graph",
                 "parameters": {"type": {"type": "string"}},
                 "description": "Add a node"},
            ],
            "sequence": {"steps": ["op_001"], "bindings": {"op_001.type": "noise"}},
        })
        data = idx.to_dict()
        restored = OperationIndex.from_dict(data)
        assert restored.to_dict() == data
        assert restored.to_consolidation_context() == idx.to_consolidation_context()

    def test_empty_operations_ignored(self):
        idx = OperationIndex()
        idx.add_section_result(0, {"operations": [], "sequence": {}})
        ctx = idx.to_consolidation_context()
        assert ctx["stats"]["unique_ops"] == 0
        assert ctx["stats"]["total_sequences"] == 0

    def test_sequence_without_steps_ignored(self):
        idx = OperationIndex()
        idx.add_section_result(0, {
            "operations": [
                {"id": "op_001", "name": "x", "category": "y",
                 "parameters": {}, "description": ""},
            ],
            "sequence": {"steps": [], "bindings": {}},
        })
        ctx = idx.to_consolidation_context()
        assert ctx["stats"]["unique_ops"] == 1
        assert ctx["stats"]["total_sequences"] == 0

    def test_storage_roundtrip(self, tmp_path):
        from visulize.storage import Storage
        store = Storage(data_dir=tmp_path / "data")
        from visulize.work.models import Job
        job = Job.create(source="test.mp4")
        store.save_job(job)

        idx = OperationIndex()
        idx.add_section_result(0, {
            "operations": [
                {"id": "op_001", "name": "add_node", "category": "graph",
                 "parameters": {}, "description": "Add"},
            ],
            "sequence": {"steps": ["op_001"], "bindings": {}},
        })
        store.save_operation_index(job.id, idx)
        loaded = store.load_operation_index(job.id)
        assert loaded is not None
        assert loaded.to_dict() == idx.to_dict()

    def test_load_nonexistent_returns_none(self, tmp_path):
        from visulize.storage import Storage
        store = Storage(data_dir=tmp_path / "data")
        assert store.load_operation_index("nonexistent") is None

    # ------------------------------------------------------------------
    # New tests for to_compact_list, pre_cluster, name-only dedup, inline sequences
    # ------------------------------------------------------------------

    def test_to_compact_list(self):
        idx = OperationIndex()
        idx.add_section_result(0, {
            "operations": [
                {"id": "op_001", "name": "add_node", "category": "node_graph",
                 "parameters": {}, "description": "Add"},
                {"id": "op_002", "name": "set_param", "category": "property_edit",
                 "parameters": {}, "description": "Set"},
            ],
        })
        idx.add_section_result(1, {
            "operations": [
                {"id": "op_001", "name": "add_node", "category": "node_graph",
                 "parameters": {}, "description": "Add"},
            ],
        })
        compact = idx.to_compact_list()
        assert len(compact) == 2
        by_name = {c["name"]: c for c in compact}
        assert by_name["add_node"]["category"] == "node_graph"
        assert by_name["add_node"]["seen_in"] == 2
        assert by_name["set_param"]["seen_in"] == 1

    def test_pre_cluster(self):
        """Operations with similar names (Jaccard overlap) get clustered."""
        idx = OperationIndex()
        # Use names that share words but differ in prefix order (so prefix dedup
        # doesn't merge them first). "adjust_color_value" and "value_color_adjust"
        # share all 3 words → Jaccard = 1.0, well above 0.5.
        # But their prefix overlap is 0 ("adjust" vs "value"), so prefix dedup won't fire.
        idx.add_section_result(0, {
            "operations": [
                {"id": "op_001", "name": "adjust_color_value", "category": "property_edit",
                 "parameters": {}, "description": "Adjust color"},
            ],
        })
        idx.add_section_result(1, {
            "operations": [
                {"id": "op_001", "name": "value_color_adjust", "category": "property_edit",
                 "parameters": {}, "description": "Adjust value"},
            ],
        })
        idx.add_section_result(2, {
            "operations": [
                {"id": "op_001", "name": "delete_mesh", "category": "topology",
                 "parameters": {}, "description": "Delete"},
            ],
        })
        clusters = idx.pre_cluster()
        assert len(clusters) >= 1
        cluster_names = [sorted(c) for c in clusters]
        assert any("adjust_color_value" in c and "value_color_adjust" in c for c in cluster_names)

    def test_name_only_dedup(self):
        """Same name, different category → merges into one entry."""
        idx = OperationIndex()
        idx.add_section_result(0, {
            "operations": [
                {"id": "op_001", "name": "add_node", "category": "node_graph",
                 "parameters": {"type": {"type": "string"}},
                 "description": "Add a node"},
            ],
        })
        idx.add_section_result(1, {
            "operations": [
                {"id": "op_001", "name": "add_node", "category": "material_shader",
                 "parameters": {"type": {"type": "string"}, "name": {"type": "string"}},
                 "description": "Add a shader node to the graph"},
            ],
        })
        ctx = idx.to_consolidation_context()
        # Should be merged into 1 (name-only match)
        assert ctx["stats"]["unique_ops"] == 1
        merged = ctx["pre_merged_operations"][0]
        assert merged["sections"] == [0, 1]
        # Category broadened to the second one
        assert merged["category"] == "material_shader"

    def test_prefix_dedup(self):
        """Operations with 2+ shared prefix tokens merge."""
        idx = OperationIndex()
        idx.add_section_result(0, {
            "operations": [
                {"id": "op_001", "name": "set_node_parameter", "category": "node_graph",
                 "parameters": {}, "description": "Set a node parameter"},
            ],
        })
        idx.add_section_result(1, {
            "operations": [
                {"id": "op_001", "name": "set_node_value", "category": "node_graph",
                 "parameters": {}, "description": "Set a node value"},
            ],
        })
        ctx = idx.to_consolidation_context()
        # "set_node_parameter" and "set_node_value" share prefix "set node" (2 tokens)
        assert ctx["stats"]["unique_ops"] == 1

    def test_inline_sequence_format(self):
        """Inline step objects are accumulated correctly."""
        idx = OperationIndex()
        idx.add_section_result(0, {
            "operations": [
                {"id": "op_001", "name": "add_node", "category": "node_graph",
                 "parameters": {}, "description": "Add"},
            ],
            "sequence": {
                "steps": [
                    {"op": "op_001", "bindings": {"type": "noise"}, "note": "Add noise node"},
                ],
            },
        })
        ctx = idx.to_consolidation_context()
        assert ctx["stats"]["total_sequences"] == 1
        seq = ctx["section_sequences"][0]
        assert seq["section_index"] == 0
        assert len(seq["steps"]) == 1
        assert seq["steps"][0]["op"] == "op_001"
        assert seq["steps"][0]["bindings"] == {"type": "noise"}
        assert seq["steps"][0]["note"] == "Add noise node"

    def test_legacy_flat_sequence_compat(self):
        """Legacy flat format ['op_001'] still works and gets normalized."""
        idx = OperationIndex()
        idx.add_section_result(0, {
            "operations": [
                {"id": "op_001", "name": "add_node", "category": "node_graph",
                 "parameters": {}, "description": "Add"},
            ],
            "sequence": {
                "steps": ["op_001"],
                "bindings": {"op_001.type": "noise"},
            },
        })
        ctx = idx.to_consolidation_context()
        assert ctx["stats"]["total_sequences"] == 1
        seq = ctx["section_sequences"][0]
        # Legacy format should be normalized to inline objects
        step = seq["steps"][0]
        assert isinstance(step, dict)
        assert step["op"] == "op_001"
        assert step["bindings"] == {"type": "noise"}

    def test_mixed_inline_and_legacy_steps(self):
        """Handles mixed step formats in the same sequence."""
        idx = OperationIndex()
        idx.add_section_result(0, {
            "operations": [
                {"id": "op_001", "name": "add_node", "category": "graph",
                 "parameters": {}, "description": "Add"},
                {"id": "op_002", "name": "connect", "category": "graph",
                 "parameters": {}, "description": "Connect"},
            ],
            "sequence": {
                "steps": [
                    {"op": "op_001", "bindings": {"type": "noise"}, "note": "Add noise"},
                    "op_002",  # legacy format mixed in
                ],
                "bindings": {"op_002.from": "output"},
            },
        })
        ctx = idx.to_consolidation_context()
        seq = ctx["section_sequences"][0]
        assert len(seq["steps"]) == 2
        assert seq["steps"][0]["op"] == "op_001"
        assert seq["steps"][1]["op"] == "op_002"
        assert seq["steps"][1]["bindings"] == {"from": "output"}
