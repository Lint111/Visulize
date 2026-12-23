"""Tests for OperationIndex accumulator."""

import json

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
        assert ctx["section_operations"] == [{"section_index": 0, "ops": ["op_001"]}]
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
        seq = idx.section_sequences()[0]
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
        seq = idx.section_sequences()[0]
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
        seq = idx.section_sequences()[0]
        assert len(seq["steps"]) == 2
        assert seq["steps"][0]["op"] == "op_001"
        assert seq["steps"][1]["op"] == "op_002"
        assert seq["steps"][1]["bindings"] == {"from": "output"}


def _two_section_index() -> OperationIndex:
    """Two sections that both number their own operations from op_001."""
    idx = OperationIndex()
    idx.add_section_result(0, {
        "operations": [
            {"id": "op_001", "name": "add_sphere", "category": "sdf", "parameters": {}, "description": "A"},
            {"id": "op_002", "name": "orbit_camera", "category": "viewport", "parameters": {}, "description": "B"},
        ],
        "sequence": {"steps": [
            {"op": "op_001", "bindings": {"radius": "0.25"}, "note": "small sphere"},
            {"op": "op_002", "bindings": {}, "note": "look around"},
        ]},
    })
    idx.add_section_result(1, {
        "operations": [
            {"id": "op_001", "name": "smooth_union", "category": "sdf", "parameters": {}, "description": "C"},
            {"id": "op_002", "name": "add_sphere", "category": "sdf", "parameters": {}, "description": "A"},
        ],
        "sequence": {"steps": [
            {"op": "op_002", "bindings": {"radius": "1.0"}, "note": "big sphere"},
            {"op": "op_001", "bindings": {"k": "0.1"}, "note": "blend"},
        ]},
    })
    return idx


class TestFillSequenceSteps:
    def test_context_lists_section_operations_in_merged_ids(self):
        ctx = _two_section_index().to_consolidation_context()
        # add_sphere=op_001, orbit_camera=op_002, smooth_union=op_003 after merging
        assert ctx["section_operations"] == [
            {"section_index": 0, "ops": ["op_001", "op_002"]},
            {"section_index": 1, "ops": ["op_001", "op_003"]},
        ]
        assert ctx["stats"]["total_steps"] == 4
        assert "section_sequences" not in ctx
        assert all("original_ids" not in op for op in ctx["pre_merged_operations"])

    def test_steps_come_from_the_named_sections_with_their_bindings(self):
        idx = _two_section_index()
        result = {
            "operations": [
                {"id": "op_001", "name": "blend_shapes", "merged_from": ["op_003"]},
                {"id": "op_002", "name": "place_sphere", "merged_from": ["op_001"]},
            ],
            "sequences": [{"name": "Blobs", "skill_ref": "s1", "from_sections": [0, 1]}],
        }
        stats = idx.fill_sequence_steps(result)
        assert result["sequences"][0]["steps"] == [
            {"op": "op_002", "bindings": {"radius": "0.25"}, "note": "small sphere", "section": 0},
            {"op": "op_002", "bindings": {"radius": "1.0"}, "note": "big sphere", "section": 1},
            {"op": "op_001", "bindings": {"k": "0.1"}, "note": "blend", "section": 1},
        ]
        # orbit_camera was filtered out as a meta-operation: its step is dropped
        assert stats == {
            "filled": 1, "steps": 3, "dropped": 1, "off_sequence": 0, "renamed_bindings": 0,
            "uncovered_sections": [],
        }

    def test_parameter_renames_rewrite_binding_keys(self):
        idx = _two_section_index()
        result = {
            "operations": [{"id": "op_001", "name": "place_sphere", "merged_from": ["op_001"],
                            "parameter_renames": {"radius": "r"}}],
            "sequences": [{"name": "Spheres", "from_sections": [0, 1]}],
        }
        stats = idx.fill_sequence_steps(result)
        assert [s["bindings"] for s in result["sequences"][0]["steps"]] == [{"r": "0.25"}, {"r": "1.0"}]
        assert stats["renamed_bindings"] == 2

    def test_sequence_operations_keep_only_that_techniques_steps(self):
        idx = _two_section_index()
        result = {
            "operations": [
                {"id": "op_001", "name": "blend_shapes", "merged_from": ["op_003"]},
                {"id": "op_002", "name": "place_sphere", "merged_from": ["op_001"]},
            ],
            "sequences": [
                {"name": "Spheres", "from_sections": [0, 1], "operations": ["op_002"]},
                {"name": "Blending", "from_sections": [1], "operations": ["op_001"]},
            ],
        }
        stats = idx.fill_sequence_steps(result)
        spheres, blending = result["sequences"]
        assert [s["note"] for s in spheres["steps"]] == ["small sphere", "big sphere"]
        assert [s["note"] for s in blending["steps"]] == ["blend"]
        # section 1's sphere step is not copied into Blending, nor its blend into Spheres
        assert stats["off_sequence"] == 2
        assert stats["steps"] == 3

    def test_operation_without_merged_from_matches_by_name(self):
        idx = _two_section_index()
        result = {
            "operations": [{"id": "op_009", "name": "smooth_union"}],
            "sequences": [{"name": "Blend", "from_sections": [1]}],
        }
        idx.fill_sequence_steps(result)
        assert [s["op"] for s in result["sequences"][0]["steps"]] == ["op_009"]

    def test_sequences_that_have_steps_are_kept_and_uncovered_sections_reported(self):
        idx = _two_section_index()
        own = [{"op": "op_001", "bindings": {}, "note": "x"}]
        result = {
            "operations": [{"id": "op_001", "name": "add_sphere", "merged_from": ["op_001"]}],
            "sequences": [{"name": "Own", "from_sections": [0], "steps": own}],
        }
        stats = idx.fill_sequence_steps(result)
        assert result["sequences"][0]["steps"] is own
        assert stats["filled"] == 0
        assert stats["uncovered_sections"] == [1]

    def test_two_local_ops_of_one_section_merged_into_one_entry(self):
        idx = OperationIndex()
        idx.add_section_result(0, {
            "operations": [
                {"id": "op_001", "name": "add node", "category": "graph", "parameters": {}, "description": ""},
                {"id": "op_002", "name": "add node noise", "category": "graph", "parameters": {}, "description": ""},
            ],
            "sequence": {"steps": [{"op": "op_001", "bindings": {}}, {"op": "op_002", "bindings": {"t": "n"}}]},
        })
        result = {
            "operations": [{"id": "op_001", "name": "add_node", "merged_from": ["op_001"]}],
            "sequences": [{"name": "Graph", "from_sections": [0]}],
        }
        stats = idx.fill_sequence_steps(result)
        assert [s["op"] for s in result["sequences"][0]["steps"]] == ["op_001", "op_001"]
        assert stats["dropped"] == 0

    def test_index_saved_before_local_ids_still_maps(self):
        data = _two_section_index().to_dict()
        del data["local_ids"]
        idx = OperationIndex.from_dict(json.loads(json.dumps(data)))
        result = {
            "operations": [{"id": "op_001", "name": "sphere", "merged_from": ["op_001"]}],
            "sequences": [{"name": "S", "from_sections": [1]}],
        }
        idx.fill_sequence_steps(result)
        assert [s["note"] for s in result["sequences"][0]["steps"]] == ["big sphere"]

    def test_submitting_consolidation_fills_steps_and_keeps_them_out_of_compile(self, tmp_path):
        from visulize.storage import Storage
        from visulize.work.models import Job, TaskStatus, TaskType
        from visulize.work.queue import WorkQueue
        from visulize.work.scheduler import Scheduler

        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        queue.set_scheduler(Scheduler(queue, store))
        store.save_operation_index(job.id, _two_section_index())
        ek = queue.create_task(job.id, TaskType.EXTRACT_KNOWLEDGE, context={})
        tasks = store.load_tasks(job.id)
        tasks[0].status = TaskStatus.COMPLETED
        tasks[0].result = {"skill": {"skill_name": "SDF"}, "abstract": {}}
        store.save_tasks(job.id, tasks)
        co = queue.create_task(job.id, TaskType.CONSOLIDATE_OPERATIONS, context={}, depends_on=[ek.id])
        queue.claim(co.id, job.id)
        queue.submit_result(co.id, job.id, result={
            "domain": "Shadertoy",
            "operations": [{"id": "op_001", "name": "place_sphere", "merged_from": ["op_001"]}],
            "sequences": [{"name": "Spheres", "skill_ref": "s1", "from_sections": [0, 1]}],
        })

        tasks = store.load_tasks(job.id)
        stored = next(t for t in tasks if t.id == co.id).result
        assert [s["bindings"] for s in stored["sequences"][0]["steps"]] == [{"radius": "0.25"}, {"radius": "1.0"}]
        cd = next(t for t in tasks if t.type == TaskType.COMPILE_DOCUMENTS)
        seq = cd.context["operations"]["sequences"][0]
        assert "steps" not in seq
        assert seq["step_count"] == 2


def test_consolidation_rebuilds_the_index_from_the_work_log(tmp_path):
    """A section result a rerun replaced must not reach the consolidation."""
    from visulize.storage import Storage
    from visulize.work.models import Job, TaskStatus, TaskType
    from visulize.work.queue import WorkQueue
    from visulize.work.scheduler import Scheduler

    store = Storage(data_dir=tmp_path / "data")
    job = Job.create(source="test.mp4")
    store.save_job(job)
    queue = WorkQueue(store)
    scheduler = Scheduler(queue, store)
    stale = _two_section_index()
    stale.add_section_result(1, {
        "operations": [{"id": "op_001", "name": "replaced_op", "category": "x", "parameters": {}, "description": ""}],
        "sequence": {"steps": [{"op": "op_001", "bindings": {}}]},
    })
    store.save_operation_index(job.id, stale)

    results = {
        0: {"operations": [{"id": "op_001", "name": "add_sphere", "category": "sdf"}],
            "sequence": {"steps": [{"op": "op_001", "bindings": {"r": "1"}}]}},
        1: {"operations": [{"id": "op_001", "name": "smooth_union", "category": "sdf"}],
            "sequence": {"steps": [{"op": "op_001", "bindings": {"k": "0.1"}}]}},
    }
    for sec, res in results.items():
        queue.create_task(job.id, TaskType.EXTRACT_SECTION_OPERATIONS, context={}, section_index=sec)
    queue.create_task(job.id, TaskType.EXTRACT_KNOWLEDGE, context={})
    tasks = store.load_tasks(job.id)
    for t in tasks:
        t.status = TaskStatus.COMPLETED
        t.completed_at = f"2026-01-01T00:00:0{t.section_index or 0}"
        t.result = results.get(t.section_index) if t.type == TaskType.EXTRACT_SECTION_OPERATIONS else {"skill": {}}
    store.save_tasks(job.id, tasks)

    [co] = scheduler._try_spawn_consolidate_operations(job.id, store.load_tasks(job.id))
    assert [op["name"] for op in co.context["pre_merged_operations"]] == ["add_sphere", "smooth_union"]
    assert co.context["section_operations"] == [
        {"section_index": 0, "ops": ["op_001"]},
        {"section_index": 1, "ops": ["op_002"]},
    ]
    assert store.load_operation_index(job.id).to_dict()["local_ids"] == {"0:op_001": "op_001", "1:op_001": "op_002"}


def test_merging_variants_keeps_every_parameter_name():
    idx = OperationIndex()
    req = {"type": "string", "required": True}
    idx.add_section_result(0, {"operations": [
        {"id": "op_001", "name": "compile_shader", "category": "code", "parameters": {"pass": req, "shortcut": req}},
    ], "sequence": {"steps": []}})
    idx.add_section_result(1, {"operations": [
        {"id": "op_001", "name": "compile_shader", "category": "code", "parameters": {"shader_pass": req, "shortcut": req}},
    ], "sequence": {"steps": []}})
    params = idx.to_consolidation_context()["pre_merged_operations"][0]["parameters"]
    assert {k: v["required"] for k, v in params.items()} == {"pass": False, "shortcut": True, "shader_pass": False}
