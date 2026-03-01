"""Stress test for per-section operations extraction cascade.

Simulates a 2-hour streaming video with many sections to verify:
- EXTRACT_SECTION_OPERATIONS tasks spawn per-section alongside generate_variants
- OperationIndex accumulates and deduplicates across all sections
- CONSOLIDATE_OPERATIONS gate fires only after ALL section ops + EXTRACT_KNOWLEDGE
- COMPILE_DOCUMENTS fires from consolidated ops, not the legacy EXTRACT_OPERATIONS
- Backward compatibility: no EXTRACT_OPERATIONS tasks appear in the new path
- Task counts and dependency chains are correct at scale

Run:  python -m pytest tests/test_section_ops_stress.py -v --tb=short
"""

from __future__ import annotations

from visulize.operation_index import OperationIndex
from visulize.storage import Storage
from visulize.work.models import Job, Task, TaskType, TaskStatus, Section
from visulize.work.queue import WorkQueue
from visulize.work.scheduler import Scheduler


def _make_section_ops_result(section_index: int, n_ops: int = 3) -> dict:
    """Build a realistic EXTRACT_SECTION_OPERATIONS result."""
    ops = []
    for i in range(n_ops):
        ops.append({
            "id": f"op_{i + 1:03d}",
            "name": f"action_{('abcdefghij')[i % 10]}",
            "category": ["node_graph", "property_edit", "scene_interaction"][i % 3],
            "parameters": {"value": {"type": "number", "required": True}},
            "description": f"Action {i} in section {section_index}",
        })
    steps = [op["id"] for op in ops]
    bindings = {f"{op['id']}.value": float(section_index * 10 + i) for i, op in enumerate(ops)}
    return {
        "section_index": section_index,
        "operations": ops,
        "sequence": {"steps": steps, "bindings": bindings},
        "domain_hint": "Blender 4.0",
    }


class TestTwoHourStreamStress:
    """Simulate a 2-hour streaming video with 8 chunks × ~3 sections = ~24 sections."""

    def _setup(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="https://youtube.com/watch?v=stress2hr")
        store.save_job(job)
        sections = [Section(index=0, start=0.0, end=7200.0, transcript="2hr stream",
                            keyframe_paths=["/f.png"])]
        store.save_manifest(job.id, sections, {"title": "2 Hour Stress Test", "duration": 7200})
        queue = WorkQueue(store)
        scheduler = Scheduler(queue, store)
        queue.set_scheduler(scheduler)
        return store, job, queue, scheduler

    def _drive_section_to_annotate(self, idx, store, job, queue, scheduler):
        """Create and complete analyze+summarize+annotate for one section.

        Returns the completed annotate task.
        """
        # Create initial per-section tasks
        section = {
            "index": idx,
            "frame_paths": [f"/frames/s{idx}_f0.png", f"/frames/s{idx}_f1.png"],
            "transcript": f"Section {idx}: detailed tutorial content about technique {idx}",
            "timestamp_range": [idx * 300.0, (idx + 1) * 300.0],
        }
        initial = scheduler.spawn_initial_tasks(job.id, [section])

        # Complete analyze_frames
        analyze = next(t for t in initial if t.type == TaskType.ANALYZE_FRAMES)
        queue.claim(analyze.id, job.id)
        queue.submit_result(analyze.id, job.id, result={
            "analysis": {
                "description": f"Section {idx} frames",
                "techniques_observed": [f"Technique_{idx}_A", f"Technique_{idx}_B"],
            },
        })

        # Complete summarize_transcript — auto-cascade spawns annotate_section
        summarize = next(t for t in initial if t.type == TaskType.SUMMARIZE_TRANSCRIPT)
        queue.claim(summarize.id, job.id)
        queue.submit_result(summarize.id, job.id, result={
            "summary": {"text": f"Summary of section {idx}", "key_points": [f"point_{idx}"]},
        })
        tasks = store.load_tasks(job.id)
        annotate = next(
            t for t in tasks
            if t.type == TaskType.ANNOTATE_SECTION and t.section_index == idx
        )

        # Complete annotate_section
        queue.claim(annotate.id, job.id)
        queue.submit_result(annotate.id, job.id, result={
            "section_title": f"Section {idx} Title",
            "key_techniques": [f"Tech_{idx}_1", f"Tech_{idx}_2"],
            "annotations": [],
        })
        return annotate

    def test_full_cascade_24_sections(self, tmp_path):
        """Drive 24 sections through the full new cascade and verify correctness."""
        store, job, queue, scheduler = self._setup(tmp_path)
        n_sections = 24

        # Phase 1: Drive all sections through analyze → summarize → annotate
        annotate_tasks = []
        for idx in range(n_sections):
            annotate = self._drive_section_to_annotate(idx, store, job, queue, scheduler)
            annotate_tasks.append(annotate)

        # Auto-cascade already spawned consolidate_topics + per-section tasks

        # Verify: per-section ops spawned for each section
        tasks = store.load_tasks(job.id)
        sec_op_tasks = [t for t in tasks if t.type == TaskType.EXTRACT_SECTION_OPERATIONS]
        assert len(sec_op_tasks) == n_sections, (
            f"Expected {n_sections} EXTRACT_SECTION_OPERATIONS, got {len(sec_op_tasks)}"
        )

        # Verify: generate_variants also spawned per section
        gen_var_tasks = [t for t in tasks if t.type == TaskType.GENERATE_VARIANTS]
        assert len(gen_var_tasks) == n_sections

        # Verify: consolidate_topics spawned (all annotates done)
        ct_tasks = [t for t in tasks if t.type == TaskType.CONSOLIDATE_TOPICS]
        assert len(ct_tasks) == 1

        # Phase 2: Complete all EXTRACT_SECTION_OPERATIONS with realistic results
        for sec_op in sec_op_tasks:
            queue.claim(sec_op.id, job.id)
            result = _make_section_ops_result(sec_op.section_index or 0, n_ops=3)
            queue.submit_result(sec_op.id, job.id, result=result)

        # Verify: OperationIndex accumulated correctly
        op_idx = store.load_operation_index(job.id)
        assert op_idx is not None
        ctx = op_idx.to_consolidation_context()
        # 3 ops per section, but many share names (action_a, action_b, action_c repeat)
        # With 24 sections and 3 ops each: action_a:node_graph, action_b:property_edit,
        # action_c:scene_interaction → only 3 unique ops after dedup
        assert ctx["stats"]["unique_ops"] == 3, (
            f"Expected 3 unique ops (deduped), got {ctx['stats']['unique_ops']}"
        )
        assert ctx["stats"]["total_sequences"] == n_sections

        # Verify each merged op has all 24 sections
        for op in ctx["pre_merged_operations"]:
            assert len(op["sections"]) == n_sections, (
                f"Op '{op['name']}' seen in {len(op['sections'])} sections, expected {n_sections}"
            )

        # Verify: CONSOLIDATE_OPERATIONS has NOT spawned yet (EXTRACT_KNOWLEDGE not done)
        tasks = store.load_tasks(job.id)
        assert not any(t.type == TaskType.CONSOLIDATE_OPERATIONS for t in tasks)

        # Phase 3: Complete generate_variants (just to clear them)
        for gv in gen_var_tasks:
            queue.claim(gv.id, job.id)
            queue.submit_result(gv.id, job.id, result={"variants": []})

        # Phase 4: Drive consolidate_topics → compile_summary → extract_knowledge
        tasks = store.load_tasks(job.id)
        ct = next(t for t in tasks if t.type == TaskType.CONSOLIDATE_TOPICS)
        queue.claim(ct.id, job.id)
        queue.submit_result(ct.id, job.id, result={
            "consolidated_index": {
                f"Tech_{i}_1": {"category": "technique", "variants": [], "sections": [i]}
                for i in range(n_sections)
            },
            "merge_log": [],
        })

        # With >20 sections, distill_chunk tasks spawn first (pyramid path)
        tasks = store.load_tasks(job.id)
        distill_tasks = [t for t in tasks if t.type == TaskType.DISTILL_CHUNK]
        if distill_tasks:
            for dt in distill_tasks:
                queue.claim(dt.id, job.id)
                ci = dt.context.get("chunk_index", 0)
                queue.submit_result(dt.id, job.id, result={
                    "chunk_index": ci, "topics": [f"Topic_{ci}"],
                    "condensed_narrative": f"Chunk {ci} summary",
                })
            tasks = store.load_tasks(job.id)

        cs = next(t for t in tasks if t.type == TaskType.COMPILE_SUMMARY)
        queue.claim(cs.id, job.id)
        queue.submit_result(cs.id, job.id, result={
            "compiled_summary": "Full 2-hour tutorial covering 24 techniques.",
        })

        tasks = store.load_tasks(job.id)
        ek = next(t for t in tasks if t.type == TaskType.EXTRACT_KNOWLEDGE)
        queue.claim(ek.id, job.id)
        before_ek = {t.id for t in store.load_tasks(job.id)}
        queue.submit_result(ek.id, job.id, result={
            "skill": {
                "skill_name": "Advanced Techniques",
                "skill_tree": {"core_skills": [
                    {"id": f"s{i}", "name": f"Skill {i}", "techniques": [f"Tech_{i}"],
                     "section_refs": [i]}
                    for i in range(n_sections)
                ]},
                "steps": [f"Step {i}" for i in range(n_sections)],
            },
            "abstract": {
                "core_principles": [{"name": "Principle 1", "description": "General principle"}],
                "design_patterns": [],
                "optimization_strategies": [],
            },
        })
        spawned_after_ek = [t for t in store.load_tasks(job.id) if t.id not in before_ek]

        # Verify: CONSOLIDATE_OPERATIONS spawns now (section ops + extract_knowledge done)
        assert any(t.type == TaskType.CONSOLIDATE_OPERATIONS for t in spawned_after_ek), (
            f"CONSOLIDATE_OPERATIONS not spawned. Got: {[t.type for t in spawned_after_ek]}"
        )
        # Verify: NO legacy EXTRACT_OPERATIONS spawned
        assert not any(t.type == TaskType.EXTRACT_OPERATIONS for t in spawned_after_ek)

        # Phase 5: Complete CONSOLIDATE_OPERATIONS → COMPILE_DOCUMENTS
        tasks = store.load_tasks(job.id)
        co = next(t for t in tasks if t.type == TaskType.CONSOLIDATE_OPERATIONS)

        # Verify context has pre-merged ops and skill tree
        assert "pre_merged_operations" in co.context
        assert "skill" in co.context
        assert len(co.context["pre_merged_operations"]) == 3

        queue.claim(co.id, job.id)
        before_co = {t.id for t in store.load_tasks(job.id)}
        queue.submit_result(co.id, job.id, result={
            "domain": "Blender 4.0",
            "abstract_categories": [],
            "operation_categories": ["node_graph", "property_edit", "scene_interaction"],
            "operations": [
                {"id": "op_001", "name": "action_a", "category": "node_graph",
                 "parameters": {"value": {"type": "number", "required": True}},
                 "description": "Consolidated action A"},
                {"id": "op_002", "name": "action_b", "category": "property_edit",
                 "parameters": {"value": {"type": "number", "required": True}},
                 "description": "Consolidated action B"},
                {"id": "op_003", "name": "action_c", "category": "scene_interaction",
                 "parameters": {"value": {"type": "number", "required": True}},
                 "description": "Consolidated action C"},
            ],
            "sequences": [
                {"name": f"Skill {i}", "skill_ref": f"s{i}",
                 "steps": ["op_001", "op_002", "op_003"],
                 "bindings": {"op_001.value": i * 10.0}}
                for i in range(n_sections)
            ],
        })
        spawned_after_co = [t for t in store.load_tasks(job.id) if t.id not in before_co]

        assert any(t.type == TaskType.COMPILE_DOCUMENTS for t in spawned_after_co)

        # Phase 6: Complete compile_documents
        tasks = store.load_tasks(job.id)
        cd = next(t for t in tasks if t.type == TaskType.COMPILE_DOCUMENTS)

        # Verify compile_documents context has consolidated operations
        assert cd.context["operations"]["domain"] == "Blender 4.0"
        assert len(cd.context["operations"]["operations"]) == 3
        assert len(cd.context["operations"]["sequences"]) == n_sections
        assert cd.context["skill"]["skill_name"] == "Advanced Techniques"

        queue.claim(cd.id, job.id)
        queue.submit_result(cd.id, job.id, result={"status": "complete"})

        # Final verification: task counts
        all_tasks = store.load_tasks(job.id)
        completed = [t for t in all_tasks if t.status == TaskStatus.COMPLETED]
        assert len(completed) == len(all_tasks), (
            f"{len(all_tasks) - len(completed)} tasks not completed: "
            + str([(t.type.value, t.status.value) for t in all_tasks if t.status != TaskStatus.COMPLETED])
        )

        # Expected task count per section: analyze + summarize + annotate + generate_variants + section_ops = 5
        # Plus global: consolidate_topics + compile_summary + extract_knowledge + consolidate_ops + compile_docs = 5
        # Plus pyramid distill_chunk tasks for >20 sections: ceil(24/10) = 3
        n_distill = len([t for t in all_tasks if t.type == TaskType.DISTILL_CHUNK])
        expected = n_sections * 5 + 5 + n_distill
        assert len(all_tasks) == expected, (
            f"Expected {expected} tasks, got {len(all_tasks)}"
        )

        # No legacy EXTRACT_OPERATIONS anywhere
        assert not any(t.type == TaskType.EXTRACT_OPERATIONS for t in all_tasks)

    def test_partial_section_ops_blocks_consolidate(self, tmp_path):
        """CONSOLIDATE_OPERATIONS must NOT spawn if even one section op is incomplete."""
        store, job, queue, scheduler = self._setup(tmp_path)
        n_sections = 5

        # Drive all sections through annotate
        annotate_tasks = []
        for idx in range(n_sections):
            at = self._drive_section_to_annotate(idx, store, job, queue, scheduler)
            annotate_tasks.append(at)
        # Auto-cascade already spawned per-section tasks

        # Complete all section ops EXCEPT the last one
        tasks = store.load_tasks(job.id)
        sec_ops = sorted(
            [t for t in tasks if t.type == TaskType.EXTRACT_SECTION_OPERATIONS],
            key=lambda t: t.section_index or 0,
        )
        for sec_op in sec_ops[:-1]:
            queue.claim(sec_op.id, job.id)
            queue.submit_result(sec_op.id, job.id, result=_make_section_ops_result(sec_op.section_index or 0))

        # Drive through to extract_knowledge
        tasks = store.load_tasks(job.id)
        for gv in [t for t in tasks if t.type == TaskType.GENERATE_VARIANTS]:
            queue.claim(gv.id, job.id)
            queue.submit_result(gv.id, job.id, result={"variants": []})

        tasks = store.load_tasks(job.id)
        ct = next(t for t in tasks if t.type == TaskType.CONSOLIDATE_TOPICS)
        queue.claim(ct.id, job.id)
        queue.submit_result(ct.id, job.id, result={"consolidated_index": {}, "merge_log": []})

        tasks = store.load_tasks(job.id)
        cs = next(t for t in tasks if t.type == TaskType.COMPILE_SUMMARY)
        queue.claim(cs.id, job.id)
        queue.submit_result(cs.id, job.id, result={"compiled_summary": "Summary"})

        tasks = store.load_tasks(job.id)
        ek = next(t for t in tasks if t.type == TaskType.EXTRACT_KNOWLEDGE)
        queue.claim(ek.id, job.id)
        queue.submit_result(ek.id, job.id, result={
            "skill": {"skill_name": "X", "steps": []},
            "abstract": {"core_principles": []},
        })

        # CONSOLIDATE_OPERATIONS should NOT exist — last section op still pending
        tasks = store.load_tasks(job.id)
        assert not any(t.type == TaskType.CONSOLIDATE_OPERATIONS for t in tasks), (
            "CONSOLIDATE_OPERATIONS spawned with incomplete section ops!"
        )

        # Now complete the last section op
        last_sec_op = sec_ops[-1]
        queue.claim(last_sec_op.id, job.id)
        before_last = {t.id for t in store.load_tasks(job.id)}
        queue.submit_result(last_sec_op.id, job.id, result=_make_section_ops_result(last_sec_op.section_index or 0))
        spawned2 = [t for t in store.load_tasks(job.id) if t.id not in before_last]

        # NOW it should spawn
        assert any(t.type == TaskType.CONSOLIDATE_OPERATIONS for t in spawned2), (
            "CONSOLIDATE_OPERATIONS should spawn after last section op completes"
        )

    def test_operation_index_dedup_at_scale(self, tmp_path):
        """Verify OperationIndex correctly deduplicates across 50 sections."""
        idx = OperationIndex()

        # 5 distinct operation names with no shared prefix tokens between them
        distinct_names = ["add_node", "set_parameter", "connect_sockets", "delete_edge", "toggle_preview"]

        # 50 sections, each with these 5 operations (exact name+category dedup)
        for section in range(50):
            ops = []
            for i, name in enumerate(distinct_names):
                ops.append({
                    "id": f"op_{i + 1:03d}",
                    "name": name,
                    "category": "node_graph",
                    "parameters": {"p": {"type": "number"}} if section == 0 else {},
                    "description": f"Op {name}" + (" extended desc" if section > 25 else ""),
                })
            idx.add_section_result(section, {
                "operations": ops,
                "sequence": {"steps": [f"op_{i + 1:03d}" for i in range(5)], "bindings": {}},
            })

        ctx = idx.to_consolidation_context()

        # Only 5 unique operations despite 250 total inputs
        assert ctx["stats"]["unique_ops"] == 5
        assert ctx["stats"]["total_sequences"] == 50

        # Each op seen in all 50 sections
        for op in ctx["pre_merged_operations"]:
            assert len(op["sections"]) == 50

        # First section's params were richer (1 param vs 0), so they're kept
        for op in ctx["pre_merged_operations"]:
            assert len(op["parameters"]) == 1

        # Longer descriptions from sections > 25 should win
        for op in ctx["pre_merged_operations"]:
            assert "extended desc" in op["description"]

    def test_export_uses_consolidated_ops(self, tmp_path):
        """Verify export handler prefers CONSOLIDATE_OPERATIONS over EXTRACT_OPERATIONS."""
        from visulize.server import _handle_export_artifacts

        store, job, queue, scheduler = self._setup(tmp_path)

        # Create minimal task set to reach compile_documents via consolidated path
        # Just manually create the tasks we need
        at = queue.create_task(job.id, TaskType.ANNOTATE_SECTION, section_index=0, context={
            "frame_paths": [], "analysis": {}, "summary": {},
        })
        queue.claim(at.id, job.id)
        queue.submit_result(at.id, job.id, result={"annotations": []})

        cs = queue.create_task(job.id, TaskType.COMPILE_SUMMARY, context={
            "sections": [{"section_index": 0, "annotations": {}}],
        })
        queue.claim(cs.id, job.id)
        queue.submit_result(cs.id, job.id, result={"compiled_summary": "Test summary"})

        ek = queue.create_task(job.id, TaskType.EXTRACT_KNOWLEDGE, context={
            "summary": {"compiled_summary": "Test"}, "sections": [],
        })
        queue.claim(ek.id, job.id)
        queue.submit_result(ek.id, job.id, result={
            "skill": {"skill_name": "Test", "steps": []},
            "abstract": {"core_principles": []},
        })

        # Create CONSOLIDATE_OPERATIONS (the new path)
        co = queue.create_task(job.id, TaskType.CONSOLIDATE_OPERATIONS, context={})
        queue.claim(co.id, job.id)
        queue.submit_result(co.id, job.id, result={
            "domain": "TestApp",
            "operations": [{"id": "op_001", "name": "consolidated_action", "category": "test"}],
            "sequences": [{"name": "seq1", "steps": ["op_001"], "bindings": {}}],
        })

        # Also create a legacy EXTRACT_OPERATIONS (should be ignored)
        eo = queue.create_task(job.id, TaskType.EXTRACT_OPERATIONS, context={})
        queue.claim(eo.id, job.id)
        queue.submit_result(eo.id, job.id, result={
            "domain": "Legacy",
            "operations": [{"id": "op_001", "name": "legacy_action", "category": "old"}],
            "sequences": [],
        })

        # Create compile_documents
        cd = queue.create_task(job.id, TaskType.COMPILE_DOCUMENTS, depends_on=[co.id], context={
            "abstract": {}, "skill": {"skill_name": "Test", "steps": []},
            "operations": co.result, "summary": cs.result,
            "sections": [], "video_meta": {},
        })
        queue.claim(cd.id, job.id)
        queue.submit_result(cd.id, job.id, result={"status": "complete"})

        # Export and check
        result = _handle_export_artifacts(job.id, store)
        assert "operations" in result["files"]

        # Read the operations file — should have "TestApp" (consolidated), not "Legacy"
        import json
        from pathlib import Path
        ops_data = json.loads(Path(result["files"]["operations"]).read_text())
        assert ops_data["domain"] == "TestApp"
        assert ops_data["operations"][0]["name"] == "consolidated_action"
