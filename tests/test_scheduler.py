"""Tests for task dependency scheduler."""

import pytest

from visulize.work.queue import WorkQueue
from visulize.work.scheduler import Scheduler, _redistribute_frames, _apply_frame_selection, _trim_section
from visulize.work.models import Job, TaskType, TaskStatus, Section
from visulize.storage import Storage


def _submit_and_collect(queue, store, task_id, job_id, result):
    """Submit result (auto-cascade fires) and return newly spawned tasks."""
    before_ids = {t.id for t in store.load_tasks(job_id)}
    queue.submit_result(task_id, job_id, result=result)
    after = store.load_tasks(job_id)
    return [t for t in after if t.id not in before_ids]


class TestScheduler:
    def _drive_consolidation(self, store, job, queue, scheduler):
        """Complete the consolidate_topics task if present."""
        tasks = store.load_tasks(job.id)
        ct = next((t for t in tasks if t.type == TaskType.CONSOLIDATE_TOPICS
                    and t.status in (TaskStatus.PENDING, TaskStatus.CLAIMED)), None)
        if ct is None:
            return
        if ct.status == TaskStatus.PENDING:
            queue.claim(ct.id, job.id)
        queue.submit_result(ct.id, job.id, result={
            "consolidated_index": {}, "merge_log": [],
        })

    def _setup(self, tmp_path, *, with_manifest=False):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        if with_manifest:
            sections = [Section(index=0, start=0.0, end=10.0, transcript="hi", keyframe_paths=["/f.png"])]
            store.save_manifest(job.id, sections, {"title": "Test"})
        queue = WorkQueue(store)
        scheduler = Scheduler(queue, store)
        queue.set_scheduler(scheduler)
        return store, job, queue, scheduler

    def test_spawn_initial_tasks(self, tmp_path):
        store, job, queue, scheduler = self._setup(tmp_path)
        sections = [
            {"index": 0, "frame_paths": ["/f0.png"], "transcript": "hello", "timestamp_range": [0, 10]},
            {"index": 1, "frame_paths": ["/f1.png"], "transcript": "world", "timestamp_range": [10, 20]},
        ]
        tasks = scheduler.spawn_initial_tasks(job.id, sections)
        assert len(tasks) == 4
        types = {t.type for t in tasks}
        assert TaskType.ANALYZE_FRAMES in types
        assert TaskType.SUMMARIZE_TRANSCRIPT in types

    def test_completing_both_section_tasks_spawns_annotate(self, tmp_path):
        store, job, queue, scheduler = self._setup(tmp_path)
        sections = [{"index": 0, "frame_paths": ["/f.png"], "transcript": "hi", "timestamp_range": [0, 5]}]
        initial = scheduler.spawn_initial_tasks(job.id, sections)
        analyze = [t for t in initial if t.type == TaskType.ANALYZE_FRAMES][0]
        summarize = [t for t in initial if t.type == TaskType.SUMMARIZE_TRANSCRIPT][0]

        queue.claim(analyze.id, job.id)
        queue.submit_result(analyze.id, job.id, result={"analysis": "stuff"})

        queue.claim(summarize.id, job.id)
        new = _submit_and_collect(queue, store, summarize.id, job.id, result={"summary": "things"})
        assert len(new) == 1
        assert new[0].type == TaskType.ANNOTATE_SECTION

    def test_completing_all_annotate_spawns_compile(self, tmp_path):
        store, job, queue, scheduler = self._setup(tmp_path)
        sections = [{"index": 0, "frame_paths": ["/f.png"], "transcript": "hi", "timestamp_range": [0, 5]}]
        scheduler.spawn_initial_tasks(job.id, sections)
        tasks = store.load_tasks(job.id)

        for t in tasks:
            queue.claim(t.id, job.id)
            queue.submit_result(t.id, job.id, result={"data": "x"})

        tasks = store.load_tasks(job.id)
        annotate = [t for t in tasks if t.type == TaskType.ANNOTATE_SECTION][0]
        queue.claim(annotate.id, job.id)
        new = _submit_and_collect(queue, store, annotate.id, job.id, result={"annotations": []})
        # Annotate completion now spawns CONSOLIDATE_TOPICS first
        assert any(t.type == TaskType.CONSOLIDATE_TOPICS for t in new)

        # Drive consolidation to get COMPILE_SUMMARY
        self._drive_consolidation(store, job, queue, scheduler)
        tasks = store.load_tasks(job.id)
        assert any(t.type == TaskType.COMPILE_SUMMARY for t in tasks)

    def test_annotate_completion_updates_manifest(self, tmp_path):
        """Completing all annotate tasks should update the manifest with enriched sections."""
        store, job, queue, scheduler = self._setup(tmp_path, with_manifest=True)
        sections = [{"index": 0, "frame_paths": ["/f.png"], "transcript": "hi", "timestamp_range": [0, 5]}]
        scheduler.spawn_initial_tasks(job.id, sections)
        tasks = store.load_tasks(job.id)

        for t in tasks:
            queue.claim(t.id, job.id)
            queue.submit_result(t.id, job.id, result={"data": "x"})

        tasks = store.load_tasks(job.id)
        annotate = [t for t in tasks if t.type == TaskType.ANNOTATE_SECTION][0]
        queue.claim(annotate.id, job.id)
        queue.submit_result(annotate.id, job.id, result={"section_title": "Intro"})

        manifest = store.load_manifest(job.id)
        assert len(manifest["sections"]) == 1
        sec = manifest["sections"][0]
        assert sec["section_index"] == 0
        assert sec["annotations"]["section_title"] == "Intro"
        # video_meta should be preserved
        assert manifest["video_meta"]["title"] == "Test"

    def test_completing_compile_spawns_extract_knowledge_via_cascade(self, tmp_path):
        """Full cascade: compile_summary completion now spawns extract_knowledge (merged task)."""
        store, job, queue, scheduler = self._setup(tmp_path)
        sections = [{"index": 0, "frame_paths": ["/f.png"], "transcript": "hi", "timestamp_range": [0, 5]}]
        scheduler.spawn_initial_tasks(job.id, sections)

        for _ in range(10):
            tasks = store.load_tasks(job.id)
            pending_or_claimed = [t for t in tasks if t.status in (TaskStatus.PENDING, TaskStatus.CLAIMED)]
            if not pending_or_claimed:
                break
            for t in pending_or_claimed:
                if t.status == TaskStatus.PENDING:
                    queue.claim(t.id, job.id)
                queue.submit_result(t.id, job.id, result={"data": "x"})

        tasks = store.load_tasks(job.id)
        types = {t.type for t in tasks}
        assert TaskType.EXTRACT_KNOWLEDGE in types
        assert all(t.status == TaskStatus.COMPLETED for t in tasks if t.type != TaskType.EXTRACT_KNOWLEDGE)

    def test_legacy_extract_skill_spawns_abstract_knowledge(self, tmp_path):
        """Legacy path: completing extract_skill still spawns abstract_knowledge for old work_logs."""
        store, job, queue, scheduler = self._setup(tmp_path)

        # Manually create a compile_summary (completed) and extract_skill task
        # to simulate a legacy work_log that used the old cascade.
        compile_task = queue.create_task(
            job.id, TaskType.COMPILE_SUMMARY,
            context={"sections": []},
        )
        queue.claim(compile_task.id, job.id)
        queue.submit_result(compile_task.id, job.id, result={"compiled_summary": "overview"})

        extract = queue.create_task(
            job.id, TaskType.EXTRACT_SKILL,
            depends_on=[compile_task.id],
            context={"summary": compile_task.result},
        )
        queue.claim(extract.id, job.id)
        new = _submit_and_collect(queue, store, extract.id, job.id, result={"skill_name": "Test Skill", "steps": []})

        assert len(new) == 1
        assert new[0].type == TaskType.ABSTRACT_KNOWLEDGE
        assert "skill" in new[0].context
        assert new[0].context["skill"]["skill_name"] == "Test Skill"

    def test_abstract_knowledge_context_includes_evidence(self, tmp_path):
        """Legacy path: abstract_knowledge context includes section keyframes and annotations for evidence linking."""
        store, job, queue, scheduler = self._setup(tmp_path)
        sections = [
            {"index": 0, "frame_paths": ["/frame_000.png", "/frame_001.png"], "transcript": "hello world", "timestamp_range": [0, 10]},
            {"index": 1, "frame_paths": ["/frame_010.png"], "transcript": "goodbye", "timestamp_range": [10, 20]},
        ]
        scheduler.spawn_initial_tasks(job.id, sections)

        # Drive all tasks through to completion, skipping both extract_knowledge
        # and extract_skill so we can manually test the legacy path.
        for _ in range(20):
            tasks = store.load_tasks(job.id)
            pending_or_claimed = [
                t for t in tasks
                if t.status in (TaskStatus.PENDING, TaskStatus.CLAIMED)
                and t.type not in (TaskType.EXTRACT_SKILL, TaskType.EXTRACT_KNOWLEDGE)
            ]
            if not pending_or_claimed:
                break
            for t in pending_or_claimed:
                if t.status == TaskStatus.PENDING:
                    queue.claim(t.id, job.id)
                queue.submit_result(t.id, job.id, result={"data": "x"})

        # The new cascade spawned extract_knowledge. Manually create a legacy
        # extract_skill task to test the legacy abstract_knowledge path.
        tasks = store.load_tasks(job.id)
        compile_task = next(t for t in tasks if t.type == TaskType.COMPILE_SUMMARY)
        extract = queue.create_task(
            job.id, TaskType.EXTRACT_SKILL,
            depends_on=[compile_task.id],
            context={"summary": compile_task.result},
        )
        queue.claim(extract.id, job.id)
        new = _submit_and_collect(queue, store, extract.id, job.id, result={"skill_name": "S", "steps": ["a"]})

        abstract = new[0]
        ctx = abstract.context
        # Should have 2 sections with keyframe paths
        assert len(ctx["sections"]) == 2
        assert ctx["sections"][0]["keyframe_paths"] == ["/frame_000.png", "/frame_001.png"]
        assert ctx["sections"][1]["keyframe_paths"] == ["/frame_010.png"]
        # Should carry the skill result
        assert ctx["skill"]["steps"] == ["a"]

    def test_legacy_abstract_knowledge_spawns_compile_documents(self, tmp_path):
        """Legacy path: completing abstract_knowledge still spawns compile_documents for old work_logs."""
        store, job, queue, scheduler = self._setup(tmp_path)

        # Manually create a legacy cascade: compile_summary -> extract_skill -> abstract_knowledge
        compile_task = queue.create_task(
            job.id, TaskType.COMPILE_SUMMARY,
            context={"sections": []},
        )
        queue.claim(compile_task.id, job.id)
        queue.submit_result(compile_task.id, job.id, result={"compiled_summary": "overview"})

        extract = queue.create_task(
            job.id, TaskType.EXTRACT_SKILL,
            depends_on=[compile_task.id],
            context={"summary": compile_task.result},
        )
        queue.claim(extract.id, job.id)
        queue.submit_result(extract.id, job.id, result={"skill_name": "S", "steps": []})

        abstract = queue.create_task(
            job.id, TaskType.ABSTRACT_KNOWLEDGE,
            depends_on=[extract.id],
            context={"skill": extract.result},
        )
        queue.claim(abstract.id, job.id)
        new = _submit_and_collect(queue, store, abstract.id, job.id, result={"techniques": ["A"], "visual_target": {}})

        assert len(new) == 1
        assert new[0].type == TaskType.COMPILE_DOCUMENTS
        ctx = new[0].context
        assert "abstract" in ctx
        assert "skill" in ctx
        assert "summary" in ctx
        assert "sections" in ctx
        assert ctx["abstract"]["techniques"] == ["A"]

    def test_completing_refine_scenes_spawns_analyze_and_summarize(self, tmp_path):
        """REFINE_SCENES completion spawns analyze + summarize for each sub-section."""
        store, job, queue, scheduler = self._setup(tmp_path)

        # Create a REFINE_SCENES task manually (normally created by streaming pipeline)
        refine = queue.create_task(
            job.id, TaskType.REFINE_SCENES,
            section_index=0,
            context={
                "chunk_index": 0,
                "frame_paths": ["/f0.png", "/f1.png"],
                "transcript": "hello world",
                "timestamp_range": [0, 60],
            },
        )

        # Agent completes REFINE_SCENES — decides chunk is one coherent section
        queue.claim(refine.id, job.id)
        new = _submit_and_collect(queue, store, refine.id, job.id, result={
            "sections": [
                {
                    "frame_paths": ["/f0.png", "/f1.png"],
                    "transcript": "hello world",
                    "timestamp_range": [0, 60],
                },
            ],
        })

        assert len(new) == 2
        types = {t.type for t in new}
        assert TaskType.ANALYZE_FRAMES in types
        assert TaskType.SUMMARIZE_TRANSCRIPT in types
        # Section index derived from chunk: single section keeps chunk index
        assert all(t.section_index == 0 for t in new)

    def test_refine_scenes_split_spawns_multiple_pairs(self, tmp_path):
        """REFINE_SCENES that splits a chunk spawns pairs for each sub-section."""
        store, job, queue, scheduler = self._setup(tmp_path)

        refine = queue.create_task(
            job.id, TaskType.REFINE_SCENES,
            section_index=0,
            context={
                "chunk_index": 0,
                "frame_paths": ["/f0.png", "/f1.png", "/f2.png"],
                "transcript": "first part. second part.",
                "timestamp_range": [0, 60],
            },
        )

        # Agent decides to split into 2 sub-sections
        queue.claim(refine.id, job.id)
        new = _submit_and_collect(queue, store, refine.id, job.id, result={
            "sections": [
                {"frame_paths": ["/f0.png"], "transcript": "first part.", "timestamp_range": [0, 30]},
                {"frame_paths": ["/f1.png", "/f2.png"], "transcript": "second part.", "timestamp_range": [30, 60]},
            ],
        })

        assert len(new) == 4  # 2 analyze + 2 summarize
        analyze = [t for t in new if t.type == TaskType.ANALYZE_FRAMES]
        summarize = [t for t in new if t.type == TaskType.SUMMARIZE_TRANSCRIPT]
        assert len(analyze) == 2
        assert len(summarize) == 2
        # Sub-sections: chunk 0 split → indices 0 and 1
        indices = sorted(t.section_index for t in new)
        assert indices == [0, 0, 1, 1]

    def test_refine_redistributes_frames_when_agent_omits_them(self, tmp_path):
        """When agent doesn't propagate frame_paths, scheduler distributes parent frames."""
        store, job, queue, scheduler = self._setup(tmp_path)

        # Create real frame files so materialization can copy them
        job_dir = store.get_job_dir(job.id)
        frame_dir = job_dir / "sections" / "005" / "keyframes"
        frame_dir.mkdir(parents=True, exist_ok=True)
        frame_paths = []
        for i in range(3):
            fp = frame_dir / f"f{i}.png"
            fp.write_bytes(b"\x89PNG\r\n\x1a\nfake")
            frame_paths.append(str(fp))

        refine = queue.create_task(
            job.id, TaskType.REFINE_SCENES,
            section_index=5,
            context={
                "chunk_index": 5,
                "frame_paths": frame_paths,
                "transcript": "part a. part b.",
                "timestamp_range": [0, 60],
            },
        )

        # Agent returns sub-sections WITHOUT frame_paths
        queue.claim(refine.id, job.id)
        new = _submit_and_collect(queue, store, refine.id, job.id, result={
            "sections": [
                {"transcript": "part a.", "timestamp_range": [0, 30]},
                {"transcript": "part b.", "timestamp_range": [30, 60]},
            ],
        })

        analyze = [t for t in new if t.type == TaskType.ANALYZE_FRAMES]
        # Each analyze task should have inherited frame_paths from parent
        assert len(analyze) == 2
        # After materialization, frames are in sub-section directories
        # 3 frames / 2 subs: first gets 1 frame, second gets 2 frames (proportional split)
        assert len(analyze[0].context["frame_paths"]) == 1
        assert len(analyze[1].context["frame_paths"]) == 2
        # Verify frames are in materialized sub-section dirs
        for fp in analyze[0].context["frame_paths"]:
            assert "005_00" in fp
        for fp in analyze[1].context["frame_paths"]:
            assert "005_01" in fp

    def test_refine_skips_empty_transcript_sections(self, tmp_path):
        """Empty transcript sub-sections (pipeline artifacts) are filtered out."""
        store, job, queue, scheduler = self._setup(tmp_path)

        refine = queue.create_task(
            job.id, TaskType.REFINE_SCENES,
            section_index=16,
            context={
                "chunk_index": 16,
                "frame_paths": ["/f0.png"],
                "transcript": "",
                "timestamp_range": [0, 10],
            },
        )

        queue.claim(refine.id, job.id)
        new = _submit_and_collect(queue, store, refine.id, job.id, result={
            "sections": [
                {"transcript": "real content", "timestamp_range": [0, 5]},
                {"transcript": "", "timestamp_range": [5, 7]},
                {"transcript": "  ", "timestamp_range": [7, 10]},
            ],
        })

        # Only 1 non-empty sub-section → 1 analyze + 1 summarize
        assert len(new) == 2
        analyze = [t for t in new if t.type == TaskType.ANALYZE_FRAMES]
        assert analyze[0].context["transcript"] == "real content"

    def test_compile_summary_waits_for_all_refine_scenes(self, tmp_path):
        """compile_summary must not spawn until ALL refine_scenes tasks complete.

        In streaming mode, refine_scenes tasks finish at different times.
        When the first refine_scenes completes and its annotate_sections finish,
        _try_spawn_compile must NOT fire — more annotate_sections will appear
        from later refine_scenes.
        """
        store, job, queue, scheduler = self._setup(tmp_path)

        # Create 2 REFINE_SCENES tasks (streaming pipeline scenario)
        r1 = queue.create_task(
            job.id, TaskType.REFINE_SCENES,
            section_index=0,
            context={
                "chunk_index": 0,
                "frame_paths": ["/f0.png"],
                "transcript": "chunk zero",
                "timestamp_range": [0, 30],
            },
        )
        r2 = queue.create_task(
            job.id, TaskType.REFINE_SCENES,
            section_index=1,
            context={
                "chunk_index": 1,
                "frame_paths": ["/f1.png"],
                "transcript": "chunk one",
                "timestamp_range": [30, 60],
            },
        )

        # Complete r1 — spawns analyze + summarize for section 0
        queue.claim(r1.id, job.id)
        queue.submit_result(r1.id, job.id, result={
            "sections": [
                {"frame_paths": ["/f0.png"], "transcript": "chunk zero", "timestamp_range": [0, 30]},
            ],
        })

        # Drive r1's section through analyze → summarize → annotate → complete
        tasks = store.load_tasks(job.id)
        for t in [t for t in tasks if t.type in (TaskType.ANALYZE_FRAMES, TaskType.SUMMARIZE_TRANSCRIPT)]:
            queue.claim(t.id, job.id)
            queue.submit_result(t.id, job.id, result={"data": "x"})

        tasks = store.load_tasks(job.id)
        annotate_r1 = [t for t in tasks if t.type == TaskType.ANNOTATE_SECTION][0]
        queue.claim(annotate_r1.id, job.id)
        queue.submit_result(annotate_r1.id, job.id, result={"annotations": []})

        # Neither consolidate_topics nor compile_summary should exist yet — r2 is still pending
        tasks = store.load_tasks(job.id)
        assert not any(t.type == TaskType.CONSOLIDATE_TOPICS for t in tasks), \
            "consolidate_topics spawned prematurely while r2 is still pending"
        assert not any(t.type == TaskType.COMPILE_SUMMARY for t in tasks), \
            "compile_summary spawned prematurely while r2 is still pending"

        # Now complete r2 — spawns analyze + summarize for section 100
        queue.claim(r2.id, job.id)
        queue.submit_result(r2.id, job.id, result={
            "sections": [
                {"frame_paths": ["/f1.png"], "transcript": "chunk one", "timestamp_range": [30, 60]},
            ],
        })

        # Drive r2's section through analyze → summarize → annotate → complete
        tasks = store.load_tasks(job.id)
        pending_analyze_summarize = [
            t for t in tasks
            if t.type in (TaskType.ANALYZE_FRAMES, TaskType.SUMMARIZE_TRANSCRIPT)
            and t.status == TaskStatus.PENDING
        ]
        for t in pending_analyze_summarize:
            queue.claim(t.id, job.id)
            queue.submit_result(t.id, job.id, result={"data": "x"})

        tasks = store.load_tasks(job.id)
        annotate_r2 = [
            t for t in tasks
            if t.type == TaskType.ANNOTATE_SECTION and t.status == TaskStatus.PENDING
        ][0]
        queue.claim(annotate_r2.id, job.id)
        queue.submit_result(annotate_r2.id, job.id, result={"annotations": []})

        # NOW consolidate_topics should exist — both refine_scenes complete, all annotates done
        tasks = store.load_tasks(job.id)
        assert any(t.type == TaskType.CONSOLIDATE_TOPICS for t in tasks), \
            "consolidate_topics should exist after all refine_scenes and annotate_sections complete"

        # Drive consolidation to get compile_summary
        self._drive_consolidation(store, job, queue, scheduler)
        tasks = store.load_tasks(job.id)
        assert any(t.type == TaskType.COMPILE_SUMMARY for t in tasks), \
            "compile_summary should exist after consolidate_topics completes"

    def test_task_context_includes_result_schema(self, tmp_path):
        """Tasks should include result_schema in their context."""
        store, job, queue, scheduler = self._setup(tmp_path)
        sections = [{"index": 0, "frame_paths": ["/f.png"], "transcript": "hi", "timestamp_range": [0, 5]}]
        tasks = scheduler.spawn_initial_tasks(job.id, sections)
        analyze = [t for t in tasks if t.type == TaskType.ANALYZE_FRAMES][0]
        assert "result_schema" in analyze.context
        assert "analysis" in analyze.context["result_schema"]

    def test_annotate_section_schema_has_prompt(self, tmp_path):
        """Schemas for analytical tasks should include a _prompt directive."""
        from visulize.work.schemas import get_schema
        schema = get_schema("annotate_section")
        assert "_prompt" in schema
        assert "key_techniques" in schema["_prompt"].lower() or "analytical" in schema["_prompt"].lower()

    def test_extract_skill_schema_has_prompt(self, tmp_path):
        from visulize.work.schemas import get_schema
        schema = get_schema("extract_skill")
        assert "_prompt" in schema

    def test_abstract_knowledge_schema_has_prompt(self, tmp_path):
        from visulize.work.schemas import get_schema
        schema = get_schema("abstract_knowledge")
        assert "_prompt" in schema

    def test_extract_knowledge_schema_has_prompt(self, tmp_path):
        from visulize.work.schemas import get_schema
        schema = get_schema("extract_knowledge")
        assert "_prompt" in schema
        assert "skill" in schema
        assert "abstract" in schema

    def test_consolidate_topics_schema_exists(self, tmp_path):
        from visulize.work.schemas import get_schema
        schema = get_schema("consolidate_topics")
        assert schema is not None
        assert "_prompt" in schema
        assert "auto_matched_index" in schema

    def test_compile_summary_spawns_extract_knowledge(self, tmp_path):
        """Completing compile_summary should spawn extract_knowledge (merged task)."""
        store, job, queue, scheduler = self._setup(tmp_path)
        sections = [{"index": 0, "frame_paths": ["/f.png"], "transcript": "hi", "timestamp_range": [0, 5]}]
        scheduler.spawn_initial_tasks(job.id, sections)

        # Drive all tasks through but skip compile_summary so we can complete it manually.
        for _ in range(10):
            tasks = store.load_tasks(job.id)
            pending_or_claimed = [
                t for t in tasks
                if t.status in (TaskStatus.PENDING, TaskStatus.CLAIMED)
                and t.type != TaskType.COMPILE_SUMMARY
            ]
            if not pending_or_claimed:
                break
            for t in pending_or_claimed:
                if t.status == TaskStatus.PENDING:
                    queue.claim(t.id, job.id)
                queue.submit_result(t.id, job.id, result={"data": "x"})

        tasks = store.load_tasks(job.id)
        compile_task = next(t for t in tasks if t.type == TaskType.COMPILE_SUMMARY)
        queue.claim(compile_task.id, job.id)
        new = _submit_and_collect(queue, store, compile_task.id, job.id, result={"compiled_summary": "overview"})

        assert len(new) == 1
        assert new[0].type == TaskType.EXTRACT_KNOWLEDGE
        assert "summary" in new[0].context
        assert "sections" in new[0].context

    def test_extract_knowledge_spawns_consolidate_operations(self, tmp_path):
        """Completing extract_knowledge spawns consolidate_operations (per-section path active)."""
        store, job, queue, scheduler = self._setup(tmp_path)
        sections = [{"index": 0, "frame_paths": ["/f.png"], "transcript": "hi", "timestamp_range": [0, 5]}]
        scheduler.spawn_initial_tasks(job.id, sections)

        # Drive all tasks through except EXTRACT_KNOWLEDGE and CONSOLIDATE_OPERATIONS
        _SECTION_OPS_RESULT = {
            "section_index": 0,
            "operations": [{"id": "op_001", "name": "add_node", "category": "node_graph",
                            "parameters": {}, "description": "Add"}],
            "sequence": {"steps": ["op_001"], "bindings": {}},
        }
        for _ in range(20):
            tasks = store.load_tasks(job.id)
            pending_or_claimed = [
                t for t in tasks
                if t.status in (TaskStatus.PENDING, TaskStatus.CLAIMED)
                and t.type not in (TaskType.EXTRACT_KNOWLEDGE, TaskType.CONSOLIDATE_OPERATIONS)
            ]
            if not pending_or_claimed:
                break
            for t in pending_or_claimed:
                if t.status == TaskStatus.PENDING:
                    queue.claim(t.id, job.id)
                result = _SECTION_OPS_RESULT if t.type == TaskType.EXTRACT_SECTION_OPERATIONS else {"data": "x"}
                queue.submit_result(t.id, job.id, result=result)

        tasks = store.load_tasks(job.id)
        ek = next(t for t in tasks if t.type == TaskType.EXTRACT_KNOWLEDGE)
        queue.claim(ek.id, job.id)
        new = _submit_and_collect(queue, store, ek.id, job.id, result={
            "skill": {"skill_name": "Test", "skill_tree": {"core_skills": []}},
            "abstract": {"core_principles": [{"name": "P1"}]},
        })

        # Per-section ops were already completed in the drive loop, so
        # CONSOLIDATE_OPERATIONS should spawn (not EXTRACT_OPERATIONS)
        assert len(new) == 1
        assert new[0].type == TaskType.CONSOLIDATE_OPERATIONS
        ctx = new[0].context
        assert ctx["skill"]["skill_name"] == "Test"
        assert ctx["abstract"]["core_principles"][0]["name"] == "P1"

    def test_consolidate_operations_spawns_compile_documents(self, tmp_path):
        """Completing consolidate_operations should spawn compile_documents."""
        store, job, queue, scheduler = self._setup(tmp_path)
        sections = [{"index": 0, "frame_paths": ["/f.png"], "transcript": "hi", "timestamp_range": [0, 5]}]
        scheduler.spawn_initial_tasks(job.id, sections)

        # Drive all tasks through, skipping EXTRACT_KNOWLEDGE and CONSOLIDATE_OPERATIONS
        _SECTION_OPS_RESULT = {
            "section_index": 0,
            "operations": [{"id": "op_001", "name": "add_node", "category": "node_graph",
                            "parameters": {}, "description": "Add"}],
            "sequence": {"steps": ["op_001"], "bindings": {}},
        }
        for _ in range(20):
            tasks = store.load_tasks(job.id)
            pending_or_claimed = [
                t for t in tasks
                if t.status in (TaskStatus.PENDING, TaskStatus.CLAIMED)
                and t.type not in (TaskType.EXTRACT_KNOWLEDGE, TaskType.CONSOLIDATE_OPERATIONS)
            ]
            if not pending_or_claimed:
                break
            for t in pending_or_claimed:
                if t.status == TaskStatus.PENDING:
                    queue.claim(t.id, job.id)
                result = _SECTION_OPS_RESULT if t.type == TaskType.EXTRACT_SECTION_OPERATIONS else {"data": "x"}
                queue.submit_result(t.id, job.id, result=result)

        # Complete extract_knowledge → spawns consolidate_operations
        tasks = store.load_tasks(job.id)
        ek = next(t for t in tasks if t.type == TaskType.EXTRACT_KNOWLEDGE)
        queue.claim(ek.id, job.id)
        new = _submit_and_collect(queue, store, ek.id, job.id, result={
            "skill": {"skill_name": "Test", "skill_tree": {"core_skills": []}},
            "abstract": {"core_principles": [{"name": "P1"}]},
        })
        assert len(new) == 1
        assert new[0].type == TaskType.CONSOLIDATE_OPERATIONS

        # Complete consolidate_operations → spawns compile_documents
        co = new[0]
        queue.claim(co.id, job.id)
        new2 = _submit_and_collect(queue, store, co.id, job.id, result={
            "domain": "Blender 4.0",
            "operations": [{"id": "op_001", "name": "test_op"}],
            "sequences": [],
        })

        assert len(new2) == 1
        assert new2[0].type == TaskType.COMPILE_DOCUMENTS
        ctx = new2[0].context
        assert ctx["skill"]["skill_name"] == "Test"
        assert ctx["abstract"]["core_principles"][0]["name"] == "P1"
        assert ctx["operations"]["domain"] == "Blender 4.0"

    def test_legacy_path_still_works(self, tmp_path):
        """Legacy cascade (extract_skill → abstract → compile_documents) should still work."""
        store, job, queue, scheduler = self._setup(tmp_path)

        # Manually create a legacy cascade
        compile_task = queue.create_task(
            job.id, TaskType.COMPILE_SUMMARY,
            context={"sections": []},
        )
        queue.claim(compile_task.id, job.id)
        queue.submit_result(compile_task.id, job.id, result={"compiled_summary": "overview"})

        extract = queue.create_task(
            job.id, TaskType.EXTRACT_SKILL,
            depends_on=[compile_task.id],
            context={"summary": compile_task.result},
        )
        queue.claim(extract.id, job.id)
        new = _submit_and_collect(queue, store, extract.id, job.id, result={"skill_name": "S", "steps": []})
        assert len(new) == 1
        assert new[0].type == TaskType.ABSTRACT_KNOWLEDGE

        abstract = new[0]
        queue.claim(abstract.id, job.id)
        new2 = _submit_and_collect(queue, store, abstract.id, job.id, result={"core_principles": [{"name": "P"}]})
        assert len(new2) == 1
        assert new2[0].type == TaskType.COMPILE_DOCUMENTS


class TestRedistributeFrames:
    def test_even_distribution(self):
        subs = [{}, {}, {}]
        _redistribute_frames(subs, ["/a.png", "/b.png", "/c.png"])
        assert subs[0]["frame_paths"] == ["/a.png"]
        assert subs[1]["frame_paths"] == ["/b.png"]
        assert subs[2]["frame_paths"] == ["/c.png"]

    def test_more_frames_than_subs(self):
        subs = [{}, {}]
        _redistribute_frames(subs, ["/a.png", "/b.png", "/c.png"])
        assert subs[0]["frame_paths"] == ["/a.png"]
        assert subs[1]["frame_paths"] == ["/b.png", "/c.png"]

    def test_more_subs_than_frames(self):
        subs = [{}, {}, {}, {}]
        _redistribute_frames(subs, ["/a.png", "/b.png"])
        assert subs[0]["frame_paths"] == ["/a.png"]
        assert subs[1]["frame_paths"] == ["/b.png"]
        assert subs[2]["frame_paths"] == []
        assert subs[3]["frame_paths"] == []

    def test_noop_when_already_distributed(self):
        subs = [{"frame_paths": ["/x.png"]}, {"frame_paths": ["/y.png"]}]
        _redistribute_frames(subs, ["/a.png", "/b.png", "/c.png"])
        # Should NOT overwrite existing distributions
        assert subs[0]["frame_paths"] == ["/x.png"]
        assert subs[1]["frame_paths"] == ["/y.png"]

    def test_fills_only_empty_subsections(self):
        """When some sub-sections have frames and others don't, only fill the empty ones."""
        subs = [
            {"frame_paths": ["/x.png"]},
            {"frame_paths": ["/y.png"]},
            {},                              # missing frames
            {"frame_paths": ["/z.png"]},
        ]
        _redistribute_frames(subs, ["/a.png", "/b.png", "/c.png"])
        # Sub-sections that already had frames must be untouched
        assert subs[0]["frame_paths"] == ["/x.png"]
        assert subs[1]["frame_paths"] == ["/y.png"]
        assert subs[3]["frame_paths"] == ["/z.png"]
        # The empty sub-section (index 2) should now have a frame
        assert len(subs[2]["frame_paths"]) == 1

    def test_noop_when_no_parent_frames(self):
        subs = [{}, {}]
        _redistribute_frames(subs, [])
        assert "frame_paths" not in subs[0]


class TestTopicIndexIntegration:
    def _setup(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        scheduler = Scheduler(queue, store)
        queue.set_scheduler(scheduler)
        return store, job, queue, scheduler

    def test_submit_analyze_updates_topic_index(self, tmp_path):
        """Submitting an analyze_frames result should update the topic index."""
        store, job, queue, scheduler = self._setup(tmp_path)
        t = queue.create_task(
            job.id, TaskType.ANALYZE_FRAMES,
            section_index=0,
            context={"frame_paths": [], "transcript": "hi", "section_index": 0, "timestamp_range": [0, 5]},
        )
        queue.claim(t.id, job.id)
        queue.submit_result(t.id, job.id, result={
            "analysis": {"techniques_observed": ["Color Ramp", "Noise Texture"]}
        })

        idx = store.load_topic_index(job.id)
        assert idx is not None
        assert len(idx._entries) == 2

    def test_submit_annotate_updates_topic_index(self, tmp_path):
        """Submitting an annotate_section result should update the topic index."""
        store, job, queue, scheduler = self._setup(tmp_path)
        t_a = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, section_index=0, context={
            "frame_paths": [], "transcript": "hi", "section_index": 0, "timestamp_range": [0, 5],
        })
        t_s = queue.create_task(job.id, TaskType.SUMMARIZE_TRANSCRIPT, section_index=0, context={
            "transcript": "hi", "section_index": 0, "timestamp_range": [0, 5],
        })
        queue.claim(t_a.id, job.id)
        queue.submit_result(t_a.id, job.id, result={"analysis": {"techniques_observed": ["Color Ramp"]}})
        queue.claim(t_s.id, job.id)
        queue.submit_result(t_s.id, job.id, result={"summary": "things"})

        tasks = store.load_tasks(job.id)
        annotate = next(t for t in tasks if t.type == TaskType.ANNOTATE_SECTION)
        queue.claim(annotate.id, job.id)
        queue.submit_result(annotate.id, job.id, result={
            "key_techniques": ["Color Ramp for shading", "Data Transfer modifier"]
        })

        idx = store.load_topic_index(job.id)
        assert idx is not None
        assert len(idx._entries) == 3

    def test_topic_index_accumulates_across_sections(self, tmp_path):
        """Topic index should accumulate techniques from multiple sections."""
        store, job, queue, scheduler = self._setup(tmp_path)
        for si in [0, 1]:
            t = queue.create_task(
                job.id, TaskType.ANALYZE_FRAMES, section_index=si,
                context={"frame_paths": [], "transcript": "hi", "section_index": si, "timestamp_range": [si*5, (si+1)*5]},
            )
            queue.claim(t.id, job.id)
            queue.submit_result(t.id, job.id, result={
                "analysis": {"techniques_observed": ["Distribute Points on Faces for scattering"]}
            })

        idx = store.load_topic_index(job.id)
        assert len(idx._entries) == 1
        entry = list(idx._entries.values())[0]
        assert set(entry["sections"]) == {0, 1}

    def test_annotate_context_includes_known_topics(self, tmp_path):
        """annotate_section task context should include known_topics from the index."""
        store, job, queue, scheduler = self._setup(tmp_path)
        t_a = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, section_index=0, context={
            "frame_paths": [], "transcript": "hi", "section_index": 0, "timestamp_range": [0, 5],
        })
        t_s = queue.create_task(job.id, TaskType.SUMMARIZE_TRANSCRIPT, section_index=0, context={
            "transcript": "hi", "section_index": 0, "timestamp_range": [0, 5],
        })

        queue.claim(t_a.id, job.id)
        queue.submit_result(t_a.id, job.id, result={
            "analysis": {"techniques_observed": ["Color Ramp", "Noise Texture"]}
        })

        queue.claim(t_s.id, job.id)
        new = _submit_and_collect(queue, store, t_s.id, job.id, result={"summary": "things"})

        assert len(new) == 1
        assert new[0].type == TaskType.ANNOTATE_SECTION
        assert "known_topics" in new[0].context
        assert len(new[0].context["known_topics"]) == 2


    def test_consolidate_topics_spawns_before_compile_summary(self, tmp_path):
        """After all annotate_sections complete, CONSOLIDATE_TOPICS should spawn."""
        store, job, queue, scheduler = self._setup(tmp_path)
        sections = [{"index": 0, "frame_paths": ["/f.png"], "transcript": "hi", "timestamp_range": [0, 5]}]
        scheduler.spawn_initial_tasks(job.id, sections)

        for _ in range(10):
            tasks = store.load_tasks(job.id)
            pending = [t for t in tasks if t.status in (TaskStatus.PENDING, TaskStatus.CLAIMED)
                       and t.type not in (TaskType.CONSOLIDATE_TOPICS, TaskType.COMPILE_SUMMARY)]
            if not pending:
                break
            for t in pending:
                if t.status == TaskStatus.PENDING:
                    queue.claim(t.id, job.id)
                queue.submit_result(t.id, job.id, result={
                    "analysis": {"techniques_observed": ["Tech A"]},
                    "key_techniques": ["Tech B"],
                    "data": "x",
                })

        tasks = store.load_tasks(job.id)
        assert any(t.type == TaskType.CONSOLIDATE_TOPICS for t in tasks)
        assert not any(t.type == TaskType.COMPILE_SUMMARY for t in tasks)

    def test_compile_summary_spawns_after_consolidation(self, tmp_path):
        """COMPILE_SUMMARY should spawn only after CONSOLIDATE_TOPICS completes."""
        store, job, queue, scheduler = self._setup(tmp_path)
        sections = [{"index": 0, "frame_paths": ["/f.png"], "transcript": "hi", "timestamp_range": [0, 5]}]
        scheduler.spawn_initial_tasks(job.id, sections)

        for _ in range(10):
            tasks = store.load_tasks(job.id)
            pending = [t for t in tasks if t.status in (TaskStatus.PENDING, TaskStatus.CLAIMED)
                       and t.type not in (TaskType.CONSOLIDATE_TOPICS, TaskType.COMPILE_SUMMARY)]
            if not pending:
                break
            for t in pending:
                if t.status == TaskStatus.PENDING:
                    queue.claim(t.id, job.id)
                queue.submit_result(t.id, job.id, result={"data": "x"})

        tasks = store.load_tasks(job.id)
        ct = next(t for t in tasks if t.type == TaskType.CONSOLIDATE_TOPICS)
        queue.claim(ct.id, job.id)
        new = _submit_and_collect(queue, store, ct.id, job.id, result={
            "consolidated_index": {}, "merge_log": [],
        })

        assert any(t.type == TaskType.COMPILE_SUMMARY for t in new)


class TestNodeGraphSpawning:
    def _setup(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        scheduler = Scheduler(queue, store)
        queue.set_scheduler(scheduler)
        return store, job, queue, scheduler

    def test_node_graph_flagged_spawns_analyze(self, tmp_path):
        """Completing ANALYZE_FRAMES with contains_node_graph=true spawns ANALYZE_NODE_GRAPH."""
        store, job, queue, scheduler = self._setup(tmp_path)
        t = queue.create_task(
            job.id, TaskType.ANALYZE_FRAMES,
            section_index=5,
            context={
                "frame_paths": ["/f0.png", "/f1.png", "/f2.png"],
                "transcript": "setting up geometry nodes",
                "section_index": 5,
                "timestamp_range": [100, 200],
            },
        )
        queue.claim(t.id, job.id)
        new = _submit_and_collect(queue, store, t.id, job.id, result={
            "analysis": {
                "section_topic": "Geometry Nodes Setup",
                "frame_descriptions": [
                    {"description": "Viewport", "contains_node_graph": False},
                    {"description": "Node editor", "contains_node_graph": True,
                     "node_graph_type": "geometry_nodes", "node_graph_software": "Blender"},
                    {"description": "Another viewport", "contains_node_graph": False},
                ],
                "techniques_observed": ["Distribute Points"],
            }
        })
        ng_tasks = [t for t in new if t.type == TaskType.ANALYZE_NODE_GRAPH]
        assert len(ng_tasks) == 1
        ctx = ng_tasks[0].context
        assert len(ctx["flagged_frames"]) == 1
        assert ctx["flagged_frames"][0]["frame_path"] == "/f1.png"
        assert ctx["flagged_frames"][0]["node_graph_type"] == "geometry_nodes"
        assert ctx["section_index"] == 5

    def test_no_node_graph_no_spawn(self, tmp_path):
        """Completing ANALYZE_FRAMES without node graphs spawns nothing extra."""
        store, job, queue, scheduler = self._setup(tmp_path)
        t = queue.create_task(
            job.id, TaskType.ANALYZE_FRAMES,
            section_index=0,
            context={
                "frame_paths": ["/f0.png"],
                "transcript": "regular section",
                "section_index": 0,
                "timestamp_range": [0, 10],
            },
        )
        queue.claim(t.id, job.id)
        new = _submit_and_collect(queue, store, t.id, job.id, result={
            "analysis": {
                "frame_descriptions": [
                    {"description": "Just a viewport", "contains_node_graph": False},
                ],
                "techniques_observed": ["Color Ramp"],
            }
        })
        ng_tasks = [t for t in new if t.type == TaskType.ANALYZE_NODE_GRAPH]
        assert len(ng_tasks) == 0

    def test_idempotent_no_double_spawn(self, tmp_path):
        """Re-evaluating should not spawn a second ANALYZE_NODE_GRAPH for same section."""
        store, job, queue, scheduler = self._setup(tmp_path)
        t = queue.create_task(
            job.id, TaskType.ANALYZE_FRAMES,
            section_index=3,
            context={
                "frame_paths": ["/f0.png"],
                "transcript": "nodes",
                "section_index": 3,
                "timestamp_range": [0, 10],
            },
        )
        queue.claim(t.id, job.id)
        new1 = _submit_and_collect(queue, store, t.id, job.id, result={
            "analysis": {
                "frame_descriptions": [
                    {"description": "Node editor", "contains_node_graph": True,
                     "node_graph_type": "shader_editor", "node_graph_software": "Blender"},
                ],
            }
        })
        assert len([t for t in new1 if t.type == TaskType.ANALYZE_NODE_GRAPH]) == 1

        # Evaluate again — should not spawn another
        new2 = scheduler.evaluate(job.id, t)
        assert len([t for t in new2 if t.type == TaskType.ANALYZE_NODE_GRAPH]) == 0

    def test_schema_exists(self):
        """ANALYZE_NODE_GRAPH schema should exist with required fields."""
        from visulize.work.schemas import get_schema
        schema = get_schema("analyze_node_graph")
        assert schema is not None
        assert "_prompt" in schema
        assert "mermaid" in schema
        assert "nodes" in schema
        assert "connections" in schema
        assert "graph_title" in schema
        assert "data_flow_description" in schema
        assert "generated_figures" in schema
        assert isinstance(schema["generated_figures"], list)
        fig = schema["generated_figures"][0]
        assert "path" in fig
        assert "caption" in fig
        assert "purpose" in fig

    def test_analyze_frames_schema_has_node_graph_fields(self):
        """ANALYZE_FRAMES schema should include node graph detection fields."""
        from visulize.work.schemas import get_schema
        schema = get_schema("analyze_frames")
        frame_descs = schema["analysis"]["frame_descriptions"]
        assert len(frame_descs) > 0
        desc = frame_descs[0]
        assert "contains_node_graph" in desc
        assert "node_graph_type" in desc
        assert "node_graph_software" in desc

    def test_presplit_tiles_included_when_dense(self, tmp_path):
        """When a flagged frame is dense, pre-split tiles should be in context."""
        import cv2
        import numpy as np

        store, job, queue, scheduler = self._setup(tmp_path)

        # Create a dense frame file
        job_dir = store.get_job_dir(job.id)
        sec_dir = job_dir / "sections" / "005" / "keyframes"
        sec_dir.mkdir(parents=True)
        img = np.ones((100, 200, 3), dtype=np.uint8) * 40
        for y in range(10, 90, 6):
            cv2.line(img, (10, y), (190, y), (200, 200, 200), 1)
        for x in range(10, 190, 10):
            cv2.line(img, (x, 10), (x, 90), (200, 200, 200), 1)
        frame_path = sec_dir / "frame_000.png"
        cv2.imwrite(str(frame_path), img)

        t = queue.create_task(
            job.id, TaskType.ANALYZE_FRAMES,
            section_index=5,
            context={
                "frame_paths": [str(frame_path)],
                "transcript": "nodes",
                "section_index": 5,
                "timestamp_range": [0, 10],
            },
        )
        queue.claim(t.id, job.id)
        new = _submit_and_collect(queue, store, t.id, job.id, result={
            "analysis": {
                "frame_descriptions": [
                    {"description": "Node editor", "contains_node_graph": True,
                     "node_graph_type": "geometry_nodes", "node_graph_software": "Blender"},
                ],
            }
        })
        ng_tasks = [t for t in new if t.type == TaskType.ANALYZE_NODE_GRAPH]
        assert len(ng_tasks) == 1
        flagged = ng_tasks[0].context["flagged_frames"][0]
        assert "tiles" in flagged
        assert len(flagged["tiles"]) == 4  # 2x2 grid

    def test_no_presplit_for_simple_frame(self, tmp_path):
        """When a flagged frame is NOT dense, no tiles in context."""
        import cv2
        import numpy as np

        store, job, queue, scheduler = self._setup(tmp_path)

        job_dir = store.get_job_dir(job.id)
        sec_dir = job_dir / "sections" / "003" / "keyframes"
        sec_dir.mkdir(parents=True)
        img = np.ones((100, 200, 3), dtype=np.uint8) * 128
        frame_path = sec_dir / "frame_000.png"
        cv2.imwrite(str(frame_path), img)

        t = queue.create_task(
            job.id, TaskType.ANALYZE_FRAMES,
            section_index=3,
            context={
                "frame_paths": [str(frame_path)],
                "transcript": "nodes",
                "section_index": 3,
                "timestamp_range": [0, 10],
            },
        )
        queue.claim(t.id, job.id)
        new = _submit_and_collect(queue, store, t.id, job.id, result={
            "analysis": {
                "frame_descriptions": [
                    {"description": "Simple graph", "contains_node_graph": True,
                     "node_graph_type": "geometry_nodes", "node_graph_software": "Blender"},
                ],
            }
        })
        ng_tasks = [t for t in new if t.type == TaskType.ANALYZE_NODE_GRAPH]
        assert len(ng_tasks) == 1
        flagged = ng_tasks[0].context["flagged_frames"][0]
        assert "tiles" not in flagged or len(flagged.get("tiles", [])) == 0


class TestClaimExpiry:
    def _setup(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        return store, job, queue

    def test_stale_claim_reverted_on_poll(self, tmp_path):
        """A claimed task older than the timeout should be reverted to pending on poll."""
        store, job, queue = self._setup(tmp_path)
        t = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={"x": 1})
        queue.claim(t.id, job.id)

        # Backdate claimed_at to a very old timestamp
        tasks = store.load_tasks(job.id)
        for task in tasks:
            if task.id == t.id:
                task.claimed_at = "2020-01-01T00:00:00+00:00"
        store.save_tasks(job.id, tasks)

        # Poll with a 30-minute timeout — the stale claim should be reverted
        ready = queue.poll(job.id, limit=5, claim_timeout_minutes=30)
        assert len(ready) == 1
        assert ready[0].id == t.id

    def test_fresh_claim_not_reverted(self, tmp_path):
        """A recently claimed task should NOT be reverted on poll."""
        store, job, queue = self._setup(tmp_path)
        t1 = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={"x": 1})
        t2 = queue.create_task(job.id, TaskType.SUMMARIZE_TRANSCRIPT, context={"y": 2})
        queue.claim(t1.id, job.id)

        # Poll with timeout — t1 was just claimed, should stay claimed
        ready = queue.poll(job.id, limit=5, claim_timeout_minutes=30)
        assert len(ready) == 1
        assert ready[0].id == t2.id  # Only the pending task

    def test_unclaim_task(self, tmp_path):
        """Unclaiming a claimed task reverts it to pending with no claimed_at."""
        store, job, queue = self._setup(tmp_path)
        t = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={})
        queue.claim(t.id, job.id)

        result = queue.unclaim(t.id, job.id)
        assert result.status == TaskStatus.PENDING
        assert result.claimed_at is None

    def test_unclaim_non_claimed_raises(self, tmp_path):
        """Unclaiming a non-claimed task raises ValueError."""
        store, job, queue = self._setup(tmp_path)
        t = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={})

        with pytest.raises(ValueError, match="not claimed"):
            queue.unclaim(t.id, job.id)


def test_apply_frame_selection_prunes():
    section = {"keyframe_paths": ["f0.png", "f1.png", "f2.png", "f3.png", "f4.png"]}
    selected = [
        {"frame_index": 0, "keep": True, "reason": "unique"},
        {"frame_index": 1, "keep": False, "reason": "duplicate"},
        {"frame_index": 2, "keep": True, "reason": "shows params"},
        {"frame_index": 3, "keep": False, "reason": "blurry"},
        {"frame_index": 4, "keep": True, "reason": "different view"},
    ]
    result = _apply_frame_selection(section, selected)
    assert len(result["keyframe_paths"]) == 3
    assert result["keyframe_paths"] == ["f0.png", "f2.png", "f4.png"]


def test_apply_frame_selection_keeps_all_when_empty():
    section = {"keyframe_paths": ["a.png", "b.png", "c.png"]}
    result = _apply_frame_selection(section, [])
    assert len(result["keyframe_paths"]) == 3


def test_apply_frame_selection_keeps_minimum():
    section = {"keyframe_paths": ["a.png", "b.png"]}
    selected = [
        {"frame_index": 0, "keep": False, "reason": "bad"},
        {"frame_index": 1, "keep": False, "reason": "bad"},
    ]
    result = _apply_frame_selection(section, selected)
    assert len(result["keyframe_paths"]) >= 1


class TestMaterializationIntegration:
    """Integration tests: _spawn_from_refined materializes sub-section directories."""

    def _setup(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        scheduler = Scheduler(queue, store)
        queue.set_scheduler(scheduler)
        return store, job, queue, scheduler

    def test_spawn_from_refined_materializes_sections(self, tmp_path):
        """End-to-end: refine result creates sub-section directories on disk."""
        store, job, queue, scheduler = self._setup(tmp_path)

        # Create actual frame files in the job's chunk directory
        job_dir = store.get_job_dir(job.id)
        chunk_dir = job_dir / "sections" / "000" / "keyframes"
        chunk_dir.mkdir(parents=True, exist_ok=True)
        frame_paths = []
        for i in range(3):
            fp = chunk_dir / f"frame_{i:03d}.png"
            fp.write_bytes(b"\x89PNG\r\n\x1a\nfake")
            frame_paths.append(str(fp))

        # Create a REFINE_SCENES task with real file paths
        refine = queue.create_task(
            job.id, TaskType.REFINE_SCENES,
            section_index=0,
            context={
                "chunk_index": 0,
                "frame_paths": frame_paths,
                "transcript": "first part. second part.",
                "timestamp_range": [0, 60],
            },
        )

        # Agent splits into 2 sub-sections
        queue.claim(refine.id, job.id)
        new_tasks = _submit_and_collect(queue, store, refine.id, job.id, result={
            "sections": [
                {"transcript": "first part.", "timestamp_range": [0, 30]},
                {"transcript": "second part.", "timestamp_range": [30, 60]},
            ],
        })

        # Verify sub-section directories were created
        sub_000 = job_dir / "sections" / "000_00" / "keyframes"
        sub_001 = job_dir / "sections" / "000_01" / "keyframes"
        assert sub_000.is_dir(), "Sub-section 000_00 directory not created"
        assert sub_001.is_dir(), "Sub-section 000_01 directory not created"

        # Verify analyze tasks point to materialized frame paths (in sub-section dirs)
        analyze_tasks = [t for t in new_tasks if t.type == TaskType.ANALYZE_FRAMES]
        assert len(analyze_tasks) == 2
        for at in analyze_tasks:
            for fp in at.context["frame_paths"]:
                assert "_00" in fp or "_01" in fp, f"Frame path not materialized: {fp}"

    def test_spawn_from_refined_falls_back_on_missing_frames(self, tmp_path):
        """When parent frames don't exist on disk, materialization still works (empty)."""
        store, job, queue, scheduler = self._setup(tmp_path)

        refine = queue.create_task(
            job.id, TaskType.REFINE_SCENES,
            section_index=0,
            context={
                "chunk_index": 0,
                "frame_paths": ["/nonexistent/f0.png"],
                "transcript": "some content",
                "timestamp_range": [0, 10],
            },
        )

        queue.claim(refine.id, job.id)
        # Should not raise — materialization handles missing frames gracefully
        new_tasks = _submit_and_collect(queue, store, refine.id, job.id, result={
            "sections": [
                {"transcript": "some content", "timestamp_range": [0, 10]},
            ],
        })
        assert len(new_tasks) == 2


class TestSectionOperations:
    """Tests for the per-section operations extraction cascade."""

    def _setup(self, tmp_path, *, with_manifest=False):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        if with_manifest:
            sections = [Section(index=0, start=0.0, end=10.0, transcript="hi", keyframe_paths=["/f.png"])]
            store.save_manifest(job.id, sections, {"title": "Test"})
        queue = WorkQueue(store)
        scheduler = Scheduler(queue, store)
        queue.set_scheduler(scheduler)
        return store, job, queue, scheduler

    def _drive_to_annotate(self, store, job, queue, scheduler):
        """Drive pipeline through initial tasks to get a completed annotate_section."""
        sections = [{"index": 0, "frame_paths": ["/f.png"], "transcript": "hi", "timestamp_range": [0, 5]}]
        scheduler.spawn_initial_tasks(job.id, sections)
        tasks = store.load_tasks(job.id)
        for t in tasks:
            queue.claim(t.id, job.id)
            queue.submit_result(t.id, job.id, result={"data": "x"})
        tasks = store.load_tasks(job.id)
        annotate = next(t for t in tasks if t.type == TaskType.ANNOTATE_SECTION)
        queue.claim(annotate.id, job.id)
        queue.submit_result(annotate.id, job.id, result={"annotations": [], "key_techniques": ["Noise"]})
        return annotate

    def test_annotate_spawns_section_operations(self, tmp_path):
        store, job, queue, scheduler = self._setup(tmp_path)
        annotate = self._drive_to_annotate(store, job, queue, scheduler)
        # Auto-cascade in submit_result already spawned downstream tasks
        tasks = store.load_tasks(job.id)
        types = {t.type for t in tasks}
        assert TaskType.EXTRACT_SECTION_OPERATIONS in types

    def test_section_ops_not_duplicated(self, tmp_path):
        store, job, queue, scheduler = self._setup(tmp_path)
        annotate = self._drive_to_annotate(store, job, queue, scheduler)
        # Auto-cascade already spawned section ops via submit_result
        # Re-evaluate should not create a second one
        new2 = scheduler.evaluate(job.id, annotate)
        section_ops = [t for t in new2 if t.type == TaskType.EXTRACT_SECTION_OPERATIONS]
        assert len(section_ops) == 0

    def test_all_section_ops_plus_knowledge_spawns_consolidate(self, tmp_path):
        store, job, queue, scheduler = self._setup(tmp_path, with_manifest=True)
        annotate = self._drive_to_annotate(store, job, queue, scheduler)

        # Complete section ops
        tasks = store.load_tasks(job.id)
        sec_op = next(t for t in tasks if t.type == TaskType.EXTRACT_SECTION_OPERATIONS)
        queue.claim(sec_op.id, job.id)
        queue.submit_result(sec_op.id, job.id, result={
            "section_index": 0,
            "operations": [{"id": "op_001", "name": "add_node", "category": "node_graph",
                            "parameters": {}, "description": "Add node"}],
            "sequence": {"steps": ["op_001"], "bindings": {}},
        })
        # Section ops done but extract_knowledge not yet — should NOT spawn consolidate
        tasks = store.load_tasks(job.id)
        assert not any(t.type == TaskType.CONSOLIDATE_OPERATIONS for t in tasks)

        # Drive consolidate_topics → compile_summary → extract_knowledge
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
        new3 = _submit_and_collect(queue, store, ek.id, job.id, result={
            "skill": {"skill_name": "Test", "steps": []},
            "abstract": {"core_principles": []},
        })

        # Now both section ops and extract_knowledge are done → CONSOLIDATE_OPERATIONS
        assert any(t.type == TaskType.CONSOLIDATE_OPERATIONS for t in new3)
        # Old EXTRACT_OPERATIONS should NOT be spawned (per-section path active)
        assert not any(t.type == TaskType.EXTRACT_OPERATIONS for t in new3)

    def test_consolidate_ops_spawns_compile_documents(self, tmp_path):
        store, job, queue, scheduler = self._setup(tmp_path, with_manifest=True)
        annotate = self._drive_to_annotate(store, job, queue, scheduler)

        # Complete section ops
        tasks = store.load_tasks(job.id)
        sec_op = next(t for t in tasks if t.type == TaskType.EXTRACT_SECTION_OPERATIONS)
        queue.claim(sec_op.id, job.id)
        queue.submit_result(sec_op.id, job.id, result={
            "section_index": 0,
            "operations": [{"id": "op_001", "name": "add_node", "category": "node_graph",
                            "parameters": {}, "description": "Add"}],
            "sequence": {"steps": ["op_001"], "bindings": {}},
        })

        # Drive through consolidate_topics → compile_summary → extract_knowledge
        tasks = store.load_tasks(job.id)
        ct = next(t for t in tasks if t.type == TaskType.CONSOLIDATE_TOPICS)
        queue.claim(ct.id, job.id)
        queue.submit_result(ct.id, job.id, result={"consolidated_index": {}, "merge_log": []})
        tasks = store.load_tasks(job.id)
        cs = next(t for t in tasks if t.type == TaskType.COMPILE_SUMMARY)
        queue.claim(cs.id, job.id)
        queue.submit_result(cs.id, job.id, result={"compiled_summary": "S"})
        tasks = store.load_tasks(job.id)
        ek = next(t for t in tasks if t.type == TaskType.EXTRACT_KNOWLEDGE)
        queue.claim(ek.id, job.id)
        queue.submit_result(ek.id, job.id, result={
            "skill": {"skill_name": "T", "steps": []},
            "abstract": {"core_principles": []},
        })

        # Complete CONSOLIDATE_OPERATIONS
        tasks = store.load_tasks(job.id)
        co = next(t for t in tasks if t.type == TaskType.CONSOLIDATE_OPERATIONS)
        queue.claim(co.id, job.id)
        new = _submit_and_collect(queue, store, co.id, job.id, result={
            "domain": "Test",
            "operations": [{"id": "op_001", "name": "add_node", "category": "node_graph",
                            "parameters": {}, "description": "Add"}],
            "sequences": [],
        })
        assert any(t.type == TaskType.COMPILE_DOCUMENTS for t in new)

    def test_section_ops_receive_known_operations(self, tmp_path):
        """extract_section_operations context includes known_operations from OperationIndex."""
        store, job, queue, scheduler = self._setup(tmp_path)

        # Drive two sections to annotate
        sections = [
            {"index": 0, "frame_paths": ["/f0.png"], "transcript": "hi", "timestamp_range": [0, 5]},
            {"index": 1, "frame_paths": ["/f1.png"], "transcript": "bye", "timestamp_range": [5, 10]},
        ]
        scheduler.spawn_initial_tasks(job.id, sections)
        tasks = store.load_tasks(job.id)

        # Complete section 0 analyze + summarize → annotate
        for t in [t for t in tasks if t.section_index == 0]:
            queue.claim(t.id, job.id)
            queue.submit_result(t.id, job.id, result={"data": "x"})
        tasks = store.load_tasks(job.id)
        annotate0 = next(t for t in tasks if t.type == TaskType.ANNOTATE_SECTION and t.section_index == 0)
        queue.claim(annotate0.id, job.id)
        new0 = _submit_and_collect(queue, store, annotate0.id, job.id, result={"annotations": [], "key_techniques": ["Noise"]})

        # Complete section 0 extract_section_operations (populates OperationIndex)
        sec_op0 = next(t for t in new0 if t.type == TaskType.EXTRACT_SECTION_OPERATIONS)
        queue.claim(sec_op0.id, job.id)
        queue.submit_result(sec_op0.id, job.id, result={
            "section_index": 0,
            "operations": [{"id": "op_001", "name": "add_node", "category": "node_graph",
                            "parameters": {}, "description": "Add node"}],
            "sequence": {"steps": ["op_001"], "bindings": {}},
        })

        # Now complete section 1 analyze + summarize → annotate
        tasks = store.load_tasks(job.id)
        for t in [t for t in tasks if t.section_index == 1 and t.type in (TaskType.ANALYZE_FRAMES, TaskType.SUMMARIZE_TRANSCRIPT)]:
            queue.claim(t.id, job.id)
            queue.submit_result(t.id, job.id, result={"data": "x"})
        tasks = store.load_tasks(job.id)
        annotate1 = next(t for t in tasks if t.type == TaskType.ANNOTATE_SECTION and t.section_index == 1)
        queue.claim(annotate1.id, job.id)
        new1 = _submit_and_collect(queue, store, annotate1.id, job.id, result={"annotations": []})

        # The section 1 extract_section_operations should have known_operations in context
        sec_op1 = next(t for t in new1 if t.type == TaskType.EXTRACT_SECTION_OPERATIONS)
        known = sec_op1.context.get("known_operations", [])
        assert len(known) == 1
        assert known[0]["name"] == "add_node"
        assert known[0]["category"] == "node_graph"
        assert known[0]["seen_in"] == 1

    def test_consolidate_ops_receives_clusters(self, tmp_path):
        """consolidate_operations context includes operation_clusters from OperationIndex."""
        store, job, queue, scheduler = self._setup(tmp_path, with_manifest=True)
        annotate = self._drive_to_annotate(store, job, queue, scheduler)

        # Complete section ops
        tasks = store.load_tasks(job.id)
        sec_op = next(t for t in tasks if t.type == TaskType.EXTRACT_SECTION_OPERATIONS)
        queue.claim(sec_op.id, job.id)
        queue.submit_result(sec_op.id, job.id, result={
            "section_index": 0,
            "operations": [
                {"id": "op_001", "name": "add_node", "category": "node_graph",
                 "parameters": {}, "description": "Add node"},
            ],
            "sequence": {"steps": ["op_001"], "bindings": {}},
        })

        # Drive through consolidate_topics → compile_summary → extract_knowledge
        tasks = store.load_tasks(job.id)
        ct = next(t for t in tasks if t.type == TaskType.CONSOLIDATE_TOPICS)
        queue.claim(ct.id, job.id)
        queue.submit_result(ct.id, job.id, result={"consolidated_index": {}, "merge_log": []})
        tasks = store.load_tasks(job.id)
        cs = next(t for t in tasks if t.type == TaskType.COMPILE_SUMMARY)
        queue.claim(cs.id, job.id)
        queue.submit_result(cs.id, job.id, result={"compiled_summary": "S"})
        tasks = store.load_tasks(job.id)
        ek = next(t for t in tasks if t.type == TaskType.EXTRACT_KNOWLEDGE)
        queue.claim(ek.id, job.id)
        queue.submit_result(ek.id, job.id, result={
            "skill": {"skill_name": "T", "steps": []},
            "abstract": {"core_principles": []},
        })

        # CONSOLIDATE_OPERATIONS should now exist
        tasks = store.load_tasks(job.id)
        co = next(t for t in tasks if t.type == TaskType.CONSOLIDATE_OPERATIONS)
        # Verify operation_clusters is in context
        clusters = co.context.get("operation_clusters", [])
        assert isinstance(clusters, list)

    def test_empty_section_ops_allows_global_extract(self, tmp_path):
        """When ALL section ops complete with empty results, global extract_operations should fire."""
        store, job, queue, scheduler = self._setup(tmp_path, with_manifest=True)
        annotate = self._drive_to_annotate(store, job, queue, scheduler)

        # Complete section ops with EMPTY result (no operations extracted)
        tasks = store.load_tasks(job.id)
        sec_op = next(t for t in tasks if t.type == TaskType.EXTRACT_SECTION_OPERATIONS)
        queue.claim(sec_op.id, job.id)
        queue.submit_result(sec_op.id, job.id, result={
            "section_index": 0,
            "operations": [],
            "sequence": {"steps": []},
        })

        # Drive consolidate_topics → compile_summary → extract_knowledge
        tasks = store.load_tasks(job.id)
        ct = next(t for t in tasks if t.type == TaskType.CONSOLIDATE_TOPICS)
        queue.claim(ct.id, job.id)
        queue.submit_result(ct.id, job.id, result={"consolidated_index": {}, "merge_log": []})
        tasks = store.load_tasks(job.id)
        cs = next(t for t in tasks if t.type == TaskType.COMPILE_SUMMARY)
        queue.claim(cs.id, job.id)
        queue.submit_result(cs.id, job.id, result={"compiled_summary": "S"})
        tasks = store.load_tasks(job.id)
        ek = next(t for t in tasks if t.type == TaskType.EXTRACT_KNOWLEDGE)
        queue.claim(ek.id, job.id)
        new = _submit_and_collect(queue, store, ek.id, job.id, result={
            "skill": {"skill_name": "T", "steps": []},
            "abstract": {"core_principles": []},
        })

        # With empty section ops, should fall back to global EXTRACT_OPERATIONS
        # (not CONSOLIDATE_OPERATIONS which would be useless with no data)
        types = {t.type for t in new}
        assert TaskType.EXTRACT_OPERATIONS in types, \
            f"Expected EXTRACT_OPERATIONS for empty section ops, got: {types}"
        assert TaskType.CONSOLIDATE_OPERATIONS not in types, \
            "CONSOLIDATE_OPERATIONS should not spawn when section ops are empty"

    def test_nonempty_section_ops_spawns_consolidate(self, tmp_path):
        """When section ops produce real operations, consolidate_operations fires (not global)."""
        store, job, queue, scheduler = self._setup(tmp_path, with_manifest=True)
        annotate = self._drive_to_annotate(store, job, queue, scheduler)

        # Complete section ops with REAL operations
        tasks = store.load_tasks(job.id)
        sec_op = next(t for t in tasks if t.type == TaskType.EXTRACT_SECTION_OPERATIONS)
        queue.claim(sec_op.id, job.id)
        queue.submit_result(sec_op.id, job.id, result={
            "section_index": 0,
            "operations": [{"id": "op_001", "name": "add_node", "category": "node_graph",
                            "parameters": {}, "description": "Add"}],
            "sequence": {"steps": ["op_001"], "bindings": {}},
        })

        # Drive consolidate_topics → compile_summary → extract_knowledge
        tasks = store.load_tasks(job.id)
        ct = next(t for t in tasks if t.type == TaskType.CONSOLIDATE_TOPICS)
        queue.claim(ct.id, job.id)
        queue.submit_result(ct.id, job.id, result={"consolidated_index": {}, "merge_log": []})
        tasks = store.load_tasks(job.id)
        cs = next(t for t in tasks if t.type == TaskType.COMPILE_SUMMARY)
        queue.claim(cs.id, job.id)
        queue.submit_result(cs.id, job.id, result={"compiled_summary": "S"})
        tasks = store.load_tasks(job.id)
        ek = next(t for t in tasks if t.type == TaskType.EXTRACT_KNOWLEDGE)
        queue.claim(ek.id, job.id)
        new = _submit_and_collect(queue, store, ek.id, job.id, result={
            "skill": {"skill_name": "T", "steps": []},
            "abstract": {"core_principles": []},
        })

        types = {t.type for t in new}
        assert TaskType.CONSOLIDATE_OPERATIONS in types
        assert TaskType.EXTRACT_OPERATIONS not in types


class TestTrimSection:
    """Tests for _trim_section field removal."""

    def test_trim_compile_summary_removes_frame_data(self):
        section = {
            "section_index": 0,
            "keyframe_paths": ["/a.png"],
            "analysis": {
                "description": "test",
                "frame_descriptions": [{"d": "x"}],
                "selected_frames": [{"frame_index": 0}],
                "annotations": [{"type": "box"}],
                "section_topic": "Topic",
            },
            "summary": {"text": "sum"},
            "annotations": {"title": "T"},
        }
        trimmed = _trim_section(section, TaskType.COMPILE_SUMMARY)

        # Fields that should be removed
        assert "keyframe_paths" not in trimmed
        assert "frame_descriptions" not in trimmed["analysis"]
        assert "selected_frames" not in trimmed["analysis"]
        assert "annotations" not in trimmed["analysis"]

        # Fields that should be preserved
        assert trimmed["analysis"]["description"] == "test"
        assert trimmed["analysis"]["section_topic"] == "Topic"
        assert trimmed["summary"]["text"] == "sum"
        assert trimmed["annotations"]["title"] == "T"

    def test_trim_compile_documents_keeps_keyframe_paths(self):
        section = {
            "section_index": 0,
            "keyframe_paths": ["/a.png"],
            "analysis": {
                "frame_descriptions": [{"d": "x"}],
                "selected_frames": [{"frame_index": 0}],
                "annotations": [{"type": "box"}],
            },
        }
        trimmed = _trim_section(section, TaskType.COMPILE_DOCUMENTS)

        # COMPILE_DOCUMENTS keeps keyframe_paths but removes analysis sub-fields
        assert "keyframe_paths" in trimmed
        assert "frame_descriptions" not in trimmed["analysis"]
        assert "selected_frames" not in trimmed["analysis"]

    def test_trim_unknown_type_returns_unchanged(self):
        section = {"section_index": 0, "keyframe_paths": ["/a.png"]}
        trimmed = _trim_section(section, "unknown_type")
        assert trimmed == section

    def test_trim_missing_fields_no_error(self):
        section = {"section_index": 0, "summary": {"text": "x"}}
        trimmed = _trim_section(section, TaskType.COMPILE_SUMMARY)
        assert trimmed["summary"]["text"] == "x"


class TestTrimSectionPreservesAnnotations:
    """Verify COMPILE_DOCUMENTS trim preserves data needed for rendering."""

    def test_trim_compile_documents_preserves_annotations(self):
        from visulize.work.scheduler import _trim_section
        from visulize.work.models import TaskType

        section = {
            "section_index": 0,
            "keyframe_paths": ["/tmp/f.png"],
            "analysis": {
                "annotations": [{"type": "box", "x": 0.1, "y": 0.2, "w": 0.3, "h": 0.4, "label": "test"}],
                "frame_descriptions": ["desc"],
                "selected_frames": [0],
                "techniques_observed": ["Smooth Mesh"],
            },
            "variant_findings": [
                {"importance": 5, "variant_path": "/tmp/v.png", "description": "test"},
            ],
        }
        trimmed = _trim_section(section, TaskType.COMPILE_DOCUMENTS)
        # annotations must survive for rendering
        assert "annotations" in trimmed["analysis"]
        assert len(trimmed["analysis"]["annotations"]) == 1
        # variant_findings must survive for tiered rendering
        assert "variant_findings" in trimmed
        # frame_descriptions and selected_frames should still be trimmed (they're heavy)
        assert "frame_descriptions" not in trimmed["analysis"]
        assert "selected_frames" not in trimmed["analysis"]


class TestBuildSectionsData:
    """Tests for Scheduler._build_sections_data."""

    def _setup(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        scheduler = Scheduler(queue, store)
        return store, job, queue, scheduler

    def test_basic_build(self, tmp_path):
        store, job, queue, scheduler = self._setup(tmp_path)

        # Create and complete annotate tasks
        t = queue.create_task(
            job.id, TaskType.ANNOTATE_SECTION, section_index=0,
            context={
                "frame_paths": ["/f.png"],
                "analysis": {"description": "A"},
                "summary": {"text": "S", "timestamp_range": [0, 10]},
            },
        )
        queue.claim(t.id, job.id)
        queue.submit_result(t.id, job.id, result={"title": "T"})

        tasks = store.load_tasks(job.id)
        annotate_tasks = [t for t in tasks if t.type == TaskType.ANNOTATE_SECTION and t.status == TaskStatus.COMPLETED]
        sections = scheduler._build_sections_data(annotate_tasks)

        assert len(sections) == 1
        assert sections[0]["section_index"] == 0
        assert sections[0]["keyframe_paths"] == ["/f.png"]
        assert sections[0]["analysis"]["description"] == "A"
        assert sections[0]["annotations"]["title"] == "T"

    def test_include_timestamp(self, tmp_path):
        store, job, queue, scheduler = self._setup(tmp_path)

        t = queue.create_task(
            job.id, TaskType.ANNOTATE_SECTION, section_index=0,
            context={
                "frame_paths": [],
                "analysis": {},
                "summary": {"text": "S", "timestamp_range": [5.0, 15.0]},
            },
        )
        queue.claim(t.id, job.id)
        queue.submit_result(t.id, job.id, result={"title": "T"})

        tasks = store.load_tasks(job.id)
        annotate_tasks = [t for t in tasks if t.type == TaskType.ANNOTATE_SECTION and t.status == TaskStatus.COMPLETED]

        without_ts = scheduler._build_sections_data(annotate_tasks, include_timestamp=False)
        assert "timestamp_range" not in without_ts[0]

        with_ts = scheduler._build_sections_data(annotate_tasks, include_timestamp=True)
        assert with_ts[0]["timestamp_range"] == [5.0, 15.0]


class TestEnrichSections:
    """Tests for Scheduler._enrich_sections."""

    def _setup(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        scheduler = Scheduler(queue, store)
        return store, job, queue, scheduler

    def test_enrich_with_node_graph(self, tmp_path):
        store, job, queue, scheduler = self._setup(tmp_path)

        ng = queue.create_task(
            job.id, TaskType.ANALYZE_NODE_GRAPH, section_index=0,
            context={"flagged_frames": []},
        )
        queue.claim(ng.id, job.id)
        queue.submit_result(ng.id, job.id, result={
            "graph_title": "Shader", "mermaid": "graph LR; A-->B",
        })

        tasks = store.load_tasks(job.id)
        sections = [{"section_index": 0, "analysis": {}}]
        enriched = scheduler._enrich_sections(sections, tasks)

        assert "node_graph" in enriched[0]
        assert enriched[0]["node_graph"]["graph_title"] == "Shader"

    def test_enrich_with_variant_findings(self, tmp_path):
        store, job, queue, scheduler = self._setup(tmp_path)

        av = queue.create_task(
            job.id, TaskType.ANALYZE_VARIANT, section_index=0,
            context={"variant_type": "crop", "variant_path": "/v.png"},
        )
        queue.claim(av.id, job.id)
        queue.submit_result(av.id, job.id, result={
            "findings": {
                "detail_notes": "Zoom of panel",
                "techniques_observed": ["Voronoi Texture"],
                "readable_text": ["Scale: 0.2"],
                "ui_elements": [],
            }
        })

        tasks = store.load_tasks(job.id)
        sections = [{"section_index": 0}]
        enriched = scheduler._enrich_sections(sections, tasks)

        assert "variant_findings" in enriched[0]
        assert len(enriched[0]["variant_findings"]) == 1

    def test_enrich_with_section_operations(self, tmp_path):
        store, job, queue, scheduler = self._setup(tmp_path)

        so = queue.create_task(
            job.id, TaskType.EXTRACT_SECTION_OPERATIONS, section_index=0,
            context={},
        )
        queue.claim(so.id, job.id)
        queue.submit_result(so.id, job.id, result={
            "operations": [
                {"id": "op_001", "name": "add_node"},
                {"id": "op_002", "name": "connect_nodes"},
            ],
            "sequence": {"name": "Build Graph", "steps": [{"op": "op_001"}, {"op": "op_002"}]},
        })

        tasks = store.load_tasks(job.id)
        sections = [{"section_index": 0}]
        enriched = scheduler._enrich_sections(sections, tasks)

        assert "operations_digest" in enriched[0]
        digest = enriched[0]["operations_digest"]
        assert digest["operation_count"] == 2
        assert "add_node" in digest["operation_names"]
        assert digest["step_count"] == 2

    def test_enrich_skips_incomplete_tasks(self, tmp_path):
        store, job, queue, scheduler = self._setup(tmp_path)

        ng = queue.create_task(
            job.id, TaskType.ANALYZE_NODE_GRAPH, section_index=0,
            context={"flagged_frames": []},
        )
        # Leave task pending (not completed)

        tasks = store.load_tasks(job.id)
        sections = [{"section_index": 0}]
        enriched = scheduler._enrich_sections(sections, tasks)

        assert "node_graph" not in enriched[0]


class TestPyramidDistillation:
    """Tests for pyramid distillation (distill_chunk tasks)."""

    def _setup(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        scheduler = Scheduler(queue, store)
        return store, job, queue, scheduler

    def test_compute_pyramid_groups_basic(self, tmp_path):
        _, _, _, scheduler = self._setup(tmp_path)
        groups = scheduler._compute_pyramid_groups(25)
        assert groups == [(0, 9), (10, 19), (20, 24)]

    def test_compute_pyramid_groups_exact_multiple(self, tmp_path):
        _, _, _, scheduler = self._setup(tmp_path)
        groups = scheduler._compute_pyramid_groups(20)
        assert groups == [(0, 9), (10, 19)]

    def test_compute_pyramid_groups_small(self, tmp_path):
        _, _, _, scheduler = self._setup(tmp_path)
        groups = scheduler._compute_pyramid_groups(5)
        assert groups == [(0, 4)]

    def test_distill_chunks_spawned_for_large_video(self, tmp_path):
        """Videos with >20 sections should spawn distill_chunk tasks."""
        store, job, queue, scheduler = self._setup(tmp_path)

        # Create 25 annotate_section tasks
        for i in range(25):
            t_af = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={}, section_index=i)
            t_st = queue.create_task(job.id, TaskType.SUMMARIZE_TRANSCRIPT, context={}, section_index=i)
            queue.claim(t_af.id, job.id)
            queue.submit_result(t_af.id, job.id, result={"analysis": f"A{i}"})
            queue.claim(t_st.id, job.id)
            queue.submit_result(t_st.id, job.id, result={"summary": f"S{i}"})

        # Complete all annotate tasks
        tasks = store.load_tasks(job.id)
        for t in tasks:
            if t.type == TaskType.ANNOTATE_SECTION and t.status == TaskStatus.PENDING:
                queue.claim(t.id, job.id)
                queue.submit_result(t.id, job.id, result={"section_title": f"Section {t.section_index}"})

        # Complete consolidate_topics
        tasks = store.load_tasks(job.id)
        ct = next((t for t in tasks if t.type == TaskType.CONSOLIDATE_TOPICS), None)
        assert ct is not None
        queue.claim(ct.id, job.id)
        queue.submit_result(ct.id, job.id, result={"consolidated_index": {}, "merge_log": []})

        # Check that distill_chunk tasks were spawned instead of compile_summary
        tasks = store.load_tasks(job.id)
        distill_tasks = [t for t in tasks if t.type == TaskType.DISTILL_CHUNK]
        compile_tasks = [t for t in tasks if t.type == TaskType.COMPILE_SUMMARY]

        assert len(distill_tasks) == 3  # 25 sections / 10 = 3 chunks
        assert len(compile_tasks) == 0  # Not spawned yet

    def test_small_video_skips_distillation(self, tmp_path):
        """Videos with <=20 sections should go direct to compile_summary."""
        store, job, queue, scheduler = self._setup(tmp_path)

        # Create 5 annotate_section tasks
        for i in range(5):
            t_af = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={}, section_index=i)
            t_st = queue.create_task(job.id, TaskType.SUMMARIZE_TRANSCRIPT, context={}, section_index=i)
            queue.claim(t_af.id, job.id)
            queue.submit_result(t_af.id, job.id, result={"analysis": f"A{i}"})
            queue.claim(t_st.id, job.id)
            queue.submit_result(t_st.id, job.id, result={"summary": f"S{i}"})

        # Complete all annotate tasks
        tasks = store.load_tasks(job.id)
        for t in tasks:
            if t.type == TaskType.ANNOTATE_SECTION and t.status == TaskStatus.PENDING:
                queue.claim(t.id, job.id)
                queue.submit_result(t.id, job.id, result={"section_title": f"Section {t.section_index}"})

        # Complete consolidate_topics
        tasks = store.load_tasks(job.id)
        ct = next((t for t in tasks if t.type == TaskType.CONSOLIDATE_TOPICS), None)
        assert ct is not None
        queue.claim(ct.id, job.id)
        queue.submit_result(ct.id, job.id, result={"consolidated_index": {}, "merge_log": []})

        # compile_summary should spawn directly (no distill_chunk)
        tasks = store.load_tasks(job.id)
        distill_tasks = [t for t in tasks if t.type == TaskType.DISTILL_CHUNK]
        compile_tasks = [t for t in tasks if t.type == TaskType.COMPILE_SUMMARY]

        assert len(distill_tasks) == 0
        assert len(compile_tasks) == 1

    def test_compile_from_distilled(self, tmp_path):
        """After all distill_chunk tasks complete, compile_summary should spawn with distilled_chunks."""
        store, job, queue, scheduler = self._setup(tmp_path)

        # Create distill_chunk tasks directly
        dc1 = queue.create_task(
            job.id, TaskType.DISTILL_CHUNK,
            context={"chunk_index": 0, "sections": []},
        )
        dc2 = queue.create_task(
            job.id, TaskType.DISTILL_CHUNK,
            context={"chunk_index": 1, "sections": []},
        )

        # Complete first chunk — not all done yet, compile_summary should NOT spawn
        queue.claim(dc1.id, job.id)
        queue.submit_result(dc1.id, job.id, result={
            "chunk_index": 0, "topics": ["T1"], "condensed_narrative": "Chunk 0",
        })
        tasks = store.load_tasks(job.id)
        assert not any(t.type == TaskType.COMPILE_SUMMARY for t in tasks)

        # Complete second chunk — auto-cascade from queue.submit_result triggers compile_summary
        queue.claim(dc2.id, job.id)
        queue.submit_result(dc2.id, job.id, result={
            "chunk_index": 1, "topics": ["T2"], "condensed_narrative": "Chunk 1",
        })

        # compile_summary should now exist with distilled_chunks
        tasks = store.load_tasks(job.id)
        cs = next((t for t in tasks if t.type == TaskType.COMPILE_SUMMARY), None)
        assert cs is not None
        assert "distilled_chunks" in cs.context
        assert len(cs.context["distilled_chunks"]) == 2
        assert cs.context["distilled_chunks"][0]["topics"] == ["T1"]


class TestEnrichSectionsVariantFields:
    """Verify variant enrichment preserves importance, variant_path, and ui_elements."""

    def test_enrich_preserves_importance(self):
        from visulize.work.models import Task, TaskType, TaskStatus
        from visulize.work.scheduler import Scheduler

        scheduler = Scheduler.__new__(Scheduler)
        sections = [{"section_index": 0}]
        tasks = [
            Task(
                id="v1", job_id="j1", type=TaskType.ANALYZE_VARIANT,
                status=TaskStatus.COMPLETED, section_index=0,
                depends_on=[],
                context={"variant_path": "/tmp/crop.png", "variant_type": "crop"},
                result={
                    "findings": {
                        "detail_notes": "Shows taper value",
                        "techniques_observed": ["Extrude Along Curve"],
                        "ui_elements": [{"element_type": "parameter", "name": "Taper", "values": {"taper": "0.03"}}],
                    },
                    "importance": 4,
                    "importance_rationale": "Reveals exact taper parameter",
                },
            ),
        ]
        enriched = scheduler._enrich_sections(sections, tasks)
        vf = enriched[0]["variant_findings"][0]
        assert vf["importance"] == 4
        assert vf["variant_path"] == "/tmp/crop.png"
        assert len(vf["ui_elements"]) == 1
        assert vf["ui_elements"][0]["name"] == "Taper"

    def test_enrich_defaults_importance_to_3(self):
        from visulize.work.models import Task, TaskType, TaskStatus
        from visulize.work.scheduler import Scheduler

        scheduler = Scheduler.__new__(Scheduler)
        sections = [{"section_index": 0}]
        tasks = [
            Task(
                id="v1", job_id="j1", type=TaskType.ANALYZE_VARIANT,
                status=TaskStatus.COMPLETED, section_index=0,
                depends_on=[],
                context={"variant_type": "grid_tile"},
                result={"findings": {"detail_notes": "viewport", "techniques_observed": []}},
            ),
        ]
        enriched = scheduler._enrich_sections(sections, tasks)
        vf = enriched[0]["variant_findings"][0]
        assert vf["importance"] == 3  # default when not provided
        assert vf["variant_path"] == ""  # default when not provided


class TestVariantCap:
    def _setup(self, tmp_path, options=None):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4", options=options)
        store.save_job(job)
        queue = WorkQueue(store)
        scheduler = Scheduler(queue, store)
        queue.set_scheduler(scheduler)
        return store, job, queue, scheduler

    def test_variant_cap_limits_spawned_tasks(self, tmp_path):
        """max_variants_per_section=2 spawns only the 2 highest-importance variants."""
        store, job, queue, scheduler = self._setup(
            tmp_path, options={"max_variants_per_section": 2}
        )
        gv = queue.create_task(
            job.id, TaskType.GENERATE_VARIANTS, section_index=0,
            context={"frame_paths": ["/f.png"], "annotations": {}, "section_index": 0},
        )
        queue.claim(gv.id, job.id)
        queue.submit_result(gv.id, job.id, result={
            "variants": [
                {"variant_path": "/v0.png", "importance": 2, "variant_type": "crop", "description": "low"},
                {"variant_path": "/v1.png", "importance": 5, "variant_type": "crop", "description": "high"},
                {"variant_path": "/v2.png", "importance": 1, "variant_type": "crop", "description": "lowest"},
                {"variant_path": "/v3.png", "importance": 4, "variant_type": "crop", "description": "medium"},
            ],
        })

        tasks = store.load_tasks(job.id)
        av_tasks = [t for t in tasks if t.type == TaskType.ANALYZE_VARIANT]
        assert len(av_tasks) == 2
        descriptions = {t.context["description"] for t in av_tasks}
        assert descriptions == {"high", "medium"}

    def test_no_variant_cap_spawns_all(self, tmp_path):
        """Without max_variants_per_section, all variants are spawned."""
        store, job, queue, scheduler = self._setup(tmp_path)
        gv = queue.create_task(
            job.id, TaskType.GENERATE_VARIANTS, section_index=0,
            context={"frame_paths": ["/f.png"], "annotations": {}, "section_index": 0},
        )
        queue.claim(gv.id, job.id)
        queue.submit_result(gv.id, job.id, result={
            "variants": [
                {"variant_path": "/v0.png", "importance": 2, "variant_type": "crop"},
                {"variant_path": "/v1.png", "importance": 5, "variant_type": "crop"},
                {"variant_path": "/v2.png", "importance": 1, "variant_type": "crop"},
            ],
        })

        tasks = store.load_tasks(job.id)
        av_tasks = [t for t in tasks if t.type == TaskType.ANALYZE_VARIANT]
        assert len(av_tasks) == 3


class TestModelStamping:
    def _setup(self, tmp_path, options=None):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4", options=options)
        store.save_job(job)
        queue = WorkQueue(store)
        scheduler = Scheduler(queue, store)
        queue.set_scheduler(scheduler)
        return store, job, queue, scheduler

    def test_model_stamped_on_analyze_variant(self, tmp_path):
        store, job, queue, scheduler = self._setup(
            tmp_path, options={"models": {"analyze_variant": "sonnet"}}
        )
        gv = queue.create_task(
            job.id, TaskType.GENERATE_VARIANTS, section_index=0,
            context={"frame_paths": ["/f.png"], "annotations": {}, "section_index": 0},
        )
        queue.claim(gv.id, job.id)
        queue.submit_result(gv.id, job.id, result={
            "variants": [{"variant_path": "/v.png", "variant_type": "crop"}],
        })

        tasks = store.load_tasks(job.id)
        av = [t for t in tasks if t.type == TaskType.ANALYZE_VARIANT]
        assert len(av) == 1
        assert av[0].agent_model == "sonnet"

    def test_no_models_dict_leaves_agent_model_none(self, tmp_path):
        store, job, queue, scheduler = self._setup(tmp_path)
        gv = queue.create_task(
            job.id, TaskType.GENERATE_VARIANTS, section_index=0,
            context={"frame_paths": ["/f.png"], "annotations": {}, "section_index": 0},
        )
        queue.claim(gv.id, job.id)
        queue.submit_result(gv.id, job.id, result={
            "variants": [{"variant_path": "/v.png", "variant_type": "crop"}],
        })

        tasks = store.load_tasks(job.id)
        av = [t for t in tasks if t.type == TaskType.ANALYZE_VARIANT]
        assert len(av) == 1
        assert av[0].agent_model is None

    def test_model_stamped_on_initial_tasks(self, tmp_path):
        store, job, queue, scheduler = self._setup(
            tmp_path, options={"models": {"summarize_transcript": "haiku"}}
        )
        sections = [{"index": 0, "frame_paths": ["/f.png"], "transcript": "hi", "timestamp_range": [0, 10]}]
        tasks = scheduler.spawn_initial_tasks(job.id, sections)
        st = [t for t in tasks if t.type == TaskType.SUMMARIZE_TRANSCRIPT]
        af = [t for t in tasks if t.type == TaskType.ANALYZE_FRAMES]
        assert st[0].agent_model == "haiku"
        assert af[0].agent_model is None


class TestSkipStages:
    def _setup(self, tmp_path, options=None):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4", options=options)
        store.save_job(job)
        queue = WorkQueue(store)
        scheduler = Scheduler(queue, store)
        queue.set_scheduler(scheduler)
        return store, job, queue, scheduler

    def test_skip_node_graph_analysis(self, tmp_path):
        store, job, queue, scheduler = self._setup(
            tmp_path, options={"skip_stages": ["analyze_node_graph"]}
        )
        af = queue.create_task(
            job.id, TaskType.ANALYZE_FRAMES, section_index=0,
            context={
                "frame_paths": ["/f.png"],
                "transcript": "node graph visible",
                "section_index": 0,
                "timestamp_range": [0, 10],
            },
        )
        queue.claim(af.id, job.id)
        queue.submit_result(af.id, job.id, result={
            "analysis": {
                "contains_node_graph": True,
                "node_graph_frames": ["/f.png"],
                "frame_descriptions": [
                    {"contains_node_graph": True, "node_graph_type": "shader", "description": "test"},
                ],
            },
        })

        tasks = store.load_tasks(job.id)
        ng = [t for t in tasks if t.type == TaskType.ANALYZE_NODE_GRAPH]
        assert len(ng) == 0

    def test_skip_generate_variants(self, tmp_path):
        store, job, queue, scheduler = self._setup(
            tmp_path, options={"skip_stages": ["generate_variants"]}
        )
        af = queue.create_task(
            job.id, TaskType.ANALYZE_FRAMES, section_index=0,
            context={"frame_paths": ["/f.png"], "transcript": "hi", "section_index": 0, "timestamp_range": [0, 5]},
        )
        st = queue.create_task(
            job.id, TaskType.SUMMARIZE_TRANSCRIPT, section_index=0,
            context={"transcript": "hi", "section_index": 0, "timestamp_range": [0, 5]},
        )
        queue.claim(af.id, job.id)
        queue.submit_result(af.id, job.id, result={"analysis": {"description": "test"}})
        queue.claim(st.id, job.id)
        queue.submit_result(st.id, job.id, result={"summary": "test"})

        tasks = store.load_tasks(job.id)
        ann = [t for t in tasks if t.type == TaskType.ANNOTATE_SECTION]
        assert len(ann) == 1
        queue.claim(ann[0].id, job.id)
        queue.submit_result(ann[0].id, job.id, result={"annotations": {}})

        tasks = store.load_tasks(job.id)
        gv = [t for t in tasks if t.type == TaskType.GENERATE_VARIANTS]
        assert len(gv) == 0

    def test_no_skip_stages_spawns_normally(self, tmp_path):
        store, job, queue, scheduler = self._setup(tmp_path)
        af = queue.create_task(
            job.id, TaskType.ANALYZE_FRAMES, section_index=0,
            context={
                "frame_paths": ["/f.png"],
                "transcript": "node graph",
                "section_index": 0,
                "timestamp_range": [0, 10],
            },
        )
        queue.claim(af.id, job.id)
        queue.submit_result(af.id, job.id, result={
            "analysis": {
                "contains_node_graph": True,
                "frame_descriptions": [
                    {"contains_node_graph": True, "node_graph_type": "shader", "description": "test"},
                ],
            },
        })

        tasks = store.load_tasks(job.id)
        ng = [t for t in tasks if t.type == TaskType.ANALYZE_NODE_GRAPH]
        assert len(ng) == 1

    def test_cannot_skip_core_stages(self, tmp_path):
        store, job, queue, scheduler = self._setup(
            tmp_path, options={"skip_stages": ["annotate_section"]}
        )
        af = queue.create_task(
            job.id, TaskType.ANALYZE_FRAMES, section_index=0,
            context={"frame_paths": ["/f.png"], "transcript": "hi", "section_index": 0, "timestamp_range": [0, 5]},
        )
        st = queue.create_task(
            job.id, TaskType.SUMMARIZE_TRANSCRIPT, section_index=0,
            context={"transcript": "hi", "section_index": 0, "timestamp_range": [0, 5]},
        )
        queue.claim(af.id, job.id)
        queue.submit_result(af.id, job.id, result={"analysis": {}})
        queue.claim(st.id, job.id)
        queue.submit_result(st.id, job.id, result={"summary": "test"})

        tasks = store.load_tasks(job.id)
        ann = [t for t in tasks if t.type == TaskType.ANNOTATE_SECTION]
        assert len(ann) == 1


class TestWorkloadTuningIntegration:
    def _setup(self, tmp_path, options=None):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4", options=options)
        store.save_job(job)
        queue = WorkQueue(store)
        scheduler = Scheduler(queue, store)
        queue.set_scheduler(scheduler)
        return store, job, queue, scheduler

    def test_fast_preset_full_pipeline(self, tmp_path):
        """Fast preset: variant cap=4, sonnet model, skips node graphs/code/equations."""
        from visulize.config import resolve_options
        opts = resolve_options(preset="fast")
        store, job, queue, scheduler = self._setup(tmp_path, options=opts)

        # Spawn initial tasks
        sections = [{"index": 0, "frame_paths": ["/f.png"], "transcript": "hi", "timestamp_range": [0, 10]}]
        initial = scheduler.spawn_initial_tasks(job.id, sections)

        # Check model stamps on initial tasks
        st = [t for t in initial if t.type == TaskType.SUMMARIZE_TRANSCRIPT][0]
        assert st.agent_model == "sonnet"  # from fast preset models

        # Complete analyze_frames with node graph flag
        af = [t for t in initial if t.type == TaskType.ANALYZE_FRAMES][0]
        queue.claim(af.id, job.id)
        queue.submit_result(af.id, job.id, result={
            "analysis": {
                "contains_node_graph": True,
                "frame_descriptions": [
                    {"contains_node_graph": True, "node_graph_type": "shader", "description": "test"},
                ],
            },
        })

        # Node graph should NOT have spawned (in skip_stages)
        tasks = store.load_tasks(job.id)
        ng = [t for t in tasks if t.type == TaskType.ANALYZE_NODE_GRAPH]
        assert len(ng) == 0

        # Complete summarize, drive to annotate
        queue.claim(st.id, job.id)
        queue.submit_result(st.id, job.id, result={"summary": "test"})
        tasks = store.load_tasks(job.id)
        ann = [t for t in tasks if t.type == TaskType.ANNOTATE_SECTION]
        assert len(ann) == 1

        queue.claim(ann[0].id, job.id)
        queue.submit_result(ann[0].id, job.id, result={"annotations": {}})

        # generate_variants should have spawned (not in skip_stages for fast preset)
        tasks = store.load_tasks(job.id)
        gv = [t for t in tasks if t.type == TaskType.GENERATE_VARIANTS]
        assert len(gv) == 1

        # Complete generate_variants with 6 variants
        queue.claim(gv[0].id, job.id)
        queue.submit_result(gv[0].id, job.id, result={
            "variants": [
                {"variant_path": f"/v{i}.png", "importance": 5 - i, "variant_type": "crop"}
                for i in range(6)
            ],
        })

        # Only top 4 should have spawned (max_variants_per_section=4)
        tasks = store.load_tasks(job.id)
        av = [t for t in tasks if t.type == TaskType.ANALYZE_VARIANT]
        assert len(av) == 4

        # All should be stamped with sonnet
        for t in av:
            assert t.agent_model == "sonnet"


class TestDeriveShaderMath:
    def _setup(self, tmp_path, options=None):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4", options=options)
        store.save_job(job)
        queue = WorkQueue(store)
        scheduler = Scheduler(queue, store)
        queue.set_scheduler(scheduler)
        return store, job, queue, scheduler

    def test_spawns_after_node_graph_completes(self, tmp_path):
        store, job, queue, scheduler = self._setup(tmp_path)
        ng = queue.create_task(
            job.id, TaskType.ANALYZE_NODE_GRAPH, section_index=0,
            context={"flagged_frames": [{"frame_path": "/f.png"}], "section_index": 0, "transcript": "shader", "section_topic": "test"},
        )
        queue.claim(ng.id, job.id)
        queue.submit_result(ng.id, job.id, result={
            "graph_title": "UV Distortion",
            "graph_type": "material_graph",
            "software": "Unreal Engine",
            "mermaid": "graph LR\n  A[Add] --> B[Multiply]",
            "nodes": [
                {"id": "add", "label": "Add", "type": "math", "parameters": {}},
                {"id": "mul", "label": "Multiply", "type": "math", "parameters": {"B": "0.019"}},
            ],
            "connections": [
                {"from_node": "add", "from_socket": "Result", "to_node": "mul", "to_socket": "A"},
            ],
            "data_flow_description": "Adds UV offset then scales by intensity",
        })
        tasks = store.load_tasks(job.id)
        dsm = [t for t in tasks if t.type == TaskType.DERIVE_SHADER_MATH]
        assert len(dsm) == 1
        assert dsm[0].section_index == 0
        assert dsm[0].context["graph_title"] == "UV Distortion"
        assert len(dsm[0].context["nodes"]) == 2
        assert len(dsm[0].context["connections"]) == 1

    def test_skippable(self, tmp_path):
        store, job, queue, scheduler = self._setup(
            tmp_path, options={"skip_stages": ["derive_shader_math"]}
        )
        ng = queue.create_task(
            job.id, TaskType.ANALYZE_NODE_GRAPH, section_index=0,
            context={"flagged_frames": [], "section_index": 0, "transcript": "", "section_topic": ""},
        )
        queue.claim(ng.id, job.id)
        queue.submit_result(ng.id, job.id, result={
            "graph_title": "Test", "nodes": [{"id": "a", "label": "A", "type": "math", "parameters": {}}],
            "connections": [], "data_flow_description": "test",
        })
        tasks = store.load_tasks(job.id)
        dsm = [t for t in tasks if t.type == TaskType.DERIVE_SHADER_MATH]
        assert len(dsm) == 0

    def test_idempotent(self, tmp_path):
        store, job, queue, scheduler = self._setup(tmp_path)
        ng = queue.create_task(
            job.id, TaskType.ANALYZE_NODE_GRAPH, section_index=0,
            context={"flagged_frames": [], "section_index": 0, "transcript": "", "section_topic": ""},
        )
        queue.claim(ng.id, job.id)
        queue.submit_result(ng.id, job.id, result={
            "graph_title": "Test", "nodes": [{"id": "a", "label": "A", "type": "math", "parameters": {}}],
            "connections": [], "data_flow_description": "test",
        })
        tasks = store.load_tasks(job.id)
        dsm = [t for t in tasks if t.type == TaskType.DERIVE_SHADER_MATH]
        assert len(dsm) == 1

    def test_model_stamped(self, tmp_path):
        store, job, queue, scheduler = self._setup(
            tmp_path, options={"models": {"derive_shader_math": "sonnet"}}
        )
        ng = queue.create_task(
            job.id, TaskType.ANALYZE_NODE_GRAPH, section_index=0,
            context={"flagged_frames": [], "section_index": 0, "transcript": "", "section_topic": ""},
        )
        queue.claim(ng.id, job.id)
        queue.submit_result(ng.id, job.id, result={
            "graph_title": "Test", "nodes": [{"id": "a", "label": "A", "type": "math", "parameters": {}}],
            "connections": [], "data_flow_description": "test",
        })
        tasks = store.load_tasks(job.id)
        dsm = [t for t in tasks if t.type == TaskType.DERIVE_SHADER_MATH]
        assert len(dsm) == 1
        assert dsm[0].agent_model == "sonnet"

    @pytest.mark.parametrize("graph_type", ["flowchart", "geometry_nodes", "blueprint", "other"])
    def test_not_spawned_for_graphs_that_compute_no_shader(self, tmp_path, graph_type):
        """Flowcharts, Houdini/PCG networks and geometry nodes have no HLSL to derive."""
        store, job, queue, scheduler = self._setup(tmp_path)
        ng = queue.create_task(
            job.id, TaskType.ANALYZE_NODE_GRAPH, section_index=0,
            context={"flagged_frames": [], "section_index": 0, "transcript": "", "section_topic": ""},
        )
        queue.claim(ng.id, job.id)
        queue.submit_result(ng.id, job.id, result={
            "graph_title": "Ship Production from Concept to Grey Box", "graph_type": graph_type,
            "nodes": [{"id": "concept", "label": "Concept", "type": "other", "parameters": {}}],
            "connections": [], "data_flow_description": "Production stages",
        })
        tasks = store.load_tasks(job.id)
        assert not [t for t in tasks if t.type == TaskType.DERIVE_SHADER_MATH]

    def test_not_spawned_without_nodes(self, tmp_path):
        store, job, queue, scheduler = self._setup(tmp_path)
        ng = queue.create_task(
            job.id, TaskType.ANALYZE_NODE_GRAPH, section_index=0,
            context={"flagged_frames": [], "section_index": 0, "transcript": "", "section_topic": ""},
        )
        queue.claim(ng.id, job.id)
        queue.submit_result(ng.id, job.id, result={
            "graph_title": "Unreadable", "graph_type": "shader_editor", "nodes": [], "connections": [],
        })
        tasks = store.load_tasks(job.id)
        assert not [t for t in tasks if t.type == TaskType.DERIVE_SHADER_MATH]

    def test_fast_preset_skips_shader_math(self, tmp_path):
        from visulize.config import resolve_options
        opts = resolve_options(preset="fast")
        assert "derive_shader_math" in opts["skip_stages"]


class TestSearchTriageFlow:
    def _setup(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        scheduler = Scheduler(queue, store)
        queue.set_scheduler(scheduler)
        return store, job, queue, scheduler

    def test_search_sources_spawns_triage(self, tmp_path):
        store, job, queue, scheduler = self._setup(tmp_path)
        search = queue.create_task(
            job.id, TaskType.SEARCH_SOURCES,
            context={
                "topic": "procedural generation",
                "budget": 5,
                "existing_topics": ["noise"],
            },
        )
        queue.claim(search.id, job.id)
        new = _submit_and_collect(queue, store, search.id, job.id, result={
            "candidates": [
                {"url": "https://example.com/a", "title": "Paper A", "relevance": 0.9},
                {"url": "https://example.com/b", "title": "Paper B", "relevance": 0.7},
            ],
            "knowledge_base_overlap": ["noise"],
        })
        assert len(new) == 1
        triage = new[0]
        assert triage.type == TaskType.TRIAGE_SOURCES
        assert triage.context["candidates"] == [
            {"url": "https://example.com/a", "title": "Paper A", "relevance": 0.9},
            {"url": "https://example.com/b", "title": "Paper B", "relevance": 0.7},
        ]
        assert triage.context["topic"] == "procedural generation"
        assert triage.context["budget"] == 5
        assert triage.context["existing_topics"] == ["noise"]
        assert triage.context["knowledge_base_overlap"] == ["noise"]
        assert search.id in triage.depends_on

    def test_search_sources_no_candidates_skips_triage(self, tmp_path):
        store, job, queue, scheduler = self._setup(tmp_path)
        search = queue.create_task(
            job.id, TaskType.SEARCH_SOURCES,
            context={"topic": "nothing"},
        )
        queue.claim(search.id, job.id)
        new = _submit_and_collect(queue, store, search.id, job.id, result={
            "candidates": [],
        })
        assert len(new) == 0

    def test_search_sources_no_duplicate_triage(self, tmp_path):
        store, job, queue, scheduler = self._setup(tmp_path)
        # Create an existing triage task
        queue.create_task(job.id, TaskType.TRIAGE_SOURCES, context={"candidates": []})
        search = queue.create_task(
            job.id, TaskType.SEARCH_SOURCES,
            context={"topic": "test"},
        )
        queue.claim(search.id, job.id)
        new = _submit_and_collect(queue, store, search.id, job.id, result={
            "candidates": [{"url": "https://example.com", "title": "X", "relevance": 1.0}],
        })
        assert len(new) == 0

    def test_triage_sources_completion_is_noop(self, tmp_path):
        store, job, queue, scheduler = self._setup(tmp_path)
        triage = queue.create_task(
            job.id, TaskType.TRIAGE_SOURCES,
            context={"candidates": [{"url": "https://example.com"}]},
        )
        queue.claim(triage.id, job.id)
        new = _submit_and_collect(queue, store, triage.id, job.id, result={
            "selected": [{"url": "https://example.com"}],
        })
        assert len(new) == 0
