"""Tests for task dependency scheduler."""

from visulize.work.queue import WorkQueue
from visulize.work.scheduler import Scheduler
from visulize.work.models import Job, TaskType, TaskStatus
from visulize.storage import Storage


class TestScheduler:
    def _setup(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        scheduler = Scheduler(queue, store)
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
        new1 = scheduler.evaluate(job.id, analyze)
        assert len(new1) == 0

        queue.claim(summarize.id, job.id)
        queue.submit_result(summarize.id, job.id, result={"summary": "things"})
        new2 = scheduler.evaluate(job.id, summarize)
        assert len(new2) == 1
        assert new2[0].type == TaskType.ANNOTATE_SECTION

    def test_completing_all_annotate_spawns_compile(self, tmp_path):
        store, job, queue, scheduler = self._setup(tmp_path)
        sections = [{"index": 0, "frame_paths": ["/f.png"], "transcript": "hi", "timestamp_range": [0, 5]}]
        scheduler.spawn_initial_tasks(job.id, sections)
        tasks = store.load_tasks(job.id)

        for t in tasks:
            queue.claim(t.id, job.id)
            queue.submit_result(t.id, job.id, result={"data": "x"})
            scheduler.evaluate(job.id, t)

        tasks = store.load_tasks(job.id)
        annotate = [t for t in tasks if t.type == TaskType.ANNOTATE_SECTION][0]
        queue.claim(annotate.id, job.id)
        queue.submit_result(annotate.id, job.id, result={"annotations": []})
        new = scheduler.evaluate(job.id, annotate)
        assert any(t.type == TaskType.COMPILE_SUMMARY for t in new)

    def test_completing_compile_spawns_extract_skill(self, tmp_path):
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
                scheduler.evaluate(job.id, t)

        tasks = store.load_tasks(job.id)
        types = {t.type for t in tasks}
        assert TaskType.EXTRACT_SKILL in types
        assert all(t.status == TaskStatus.COMPLETED for t in tasks if t.type != TaskType.EXTRACT_SKILL)

    def test_completing_extract_skill_spawns_abstract_knowledge(self, tmp_path):
        store, job, queue, scheduler = self._setup(tmp_path)
        sections = [{"index": 0, "frame_paths": ["/f.png"], "transcript": "hi", "timestamp_range": [0, 5]}]
        scheduler.spawn_initial_tasks(job.id, sections)

        # Drive all tasks through to extract_skill (but don't complete it)
        for _ in range(15):
            tasks = store.load_tasks(job.id)
            pending_or_claimed = [
                t for t in tasks
                if t.status in (TaskStatus.PENDING, TaskStatus.CLAIMED)
                and t.type != TaskType.EXTRACT_SKILL
            ]
            if not pending_or_claimed:
                break
            for t in pending_or_claimed:
                if t.status == TaskStatus.PENDING:
                    queue.claim(t.id, job.id)
                queue.submit_result(t.id, job.id, result={"data": "x"})
                scheduler.evaluate(job.id, t)

        # Now complete extract_skill
        tasks = store.load_tasks(job.id)
        extract = [t for t in tasks if t.type == TaskType.EXTRACT_SKILL][0]
        queue.claim(extract.id, job.id)
        queue.submit_result(extract.id, job.id, result={"skill_name": "Test Skill", "steps": []})
        new = scheduler.evaluate(job.id, extract)

        assert len(new) == 1
        assert new[0].type == TaskType.ABSTRACT_KNOWLEDGE
        # Context should include the extract_skill result and section annotations
        assert "skill" in new[0].context
        assert "sections" in new[0].context
        assert new[0].context["skill"]["skill_name"] == "Test Skill"

    def test_abstract_knowledge_context_includes_evidence(self, tmp_path):
        """The abstract_knowledge context should include section keyframes and annotations for evidence linking."""
        store, job, queue, scheduler = self._setup(tmp_path)
        sections = [
            {"index": 0, "frame_paths": ["/frame_000.png", "/frame_001.png"], "transcript": "hello world", "timestamp_range": [0, 10]},
            {"index": 1, "frame_paths": ["/frame_010.png"], "transcript": "goodbye", "timestamp_range": [10, 20]},
        ]
        scheduler.spawn_initial_tasks(job.id, sections)

        # Drive all tasks through to completion (but not extract_skill)
        for _ in range(20):
            tasks = store.load_tasks(job.id)
            pending_or_claimed = [
                t for t in tasks
                if t.status in (TaskStatus.PENDING, TaskStatus.CLAIMED)
                and t.type != TaskType.EXTRACT_SKILL
            ]
            if not pending_or_claimed:
                break
            for t in pending_or_claimed:
                if t.status == TaskStatus.PENDING:
                    queue.claim(t.id, job.id)
                queue.submit_result(t.id, job.id, result={"data": "x"})
                scheduler.evaluate(job.id, t)

        # Complete extract_skill
        tasks = store.load_tasks(job.id)
        extract = [t for t in tasks if t.type == TaskType.EXTRACT_SKILL][0]
        queue.claim(extract.id, job.id)
        queue.submit_result(extract.id, job.id, result={"skill_name": "S", "steps": ["a"]})
        new = scheduler.evaluate(job.id, extract)

        abstract = new[0]
        ctx = abstract.context
        # Should have 2 sections with keyframe paths
        assert len(ctx["sections"]) == 2
        assert ctx["sections"][0]["keyframe_paths"] == ["/frame_000.png", "/frame_001.png"]
        assert ctx["sections"][1]["keyframe_paths"] == ["/frame_010.png"]
        # Should carry the skill result
        assert ctx["skill"]["steps"] == ["a"]

    def test_completing_abstract_knowledge_spawns_compile_documents(self, tmp_path):
        store, job, queue, scheduler = self._setup(tmp_path)
        sections = [{"index": 0, "frame_paths": ["/f.png"], "transcript": "hi", "timestamp_range": [0, 5]}]
        scheduler.spawn_initial_tasks(job.id, sections)

        # Drive all tasks through to abstract_knowledge (but don't complete it)
        for _ in range(20):
            tasks = store.load_tasks(job.id)
            pending_or_claimed = [
                t for t in tasks
                if t.status in (TaskStatus.PENDING, TaskStatus.CLAIMED)
                and t.type != TaskType.ABSTRACT_KNOWLEDGE
            ]
            if not pending_or_claimed:
                break
            for t in pending_or_claimed:
                if t.status == TaskStatus.PENDING:
                    queue.claim(t.id, job.id)
                queue.submit_result(t.id, job.id, result={"data": "x"})
                scheduler.evaluate(job.id, t)

        # Now complete abstract_knowledge
        tasks = store.load_tasks(job.id)
        abstract = [t for t in tasks if t.type == TaskType.ABSTRACT_KNOWLEDGE][0]
        queue.claim(abstract.id, job.id)
        queue.submit_result(abstract.id, job.id, result={"techniques": ["A"], "visual_target": {}})
        new = scheduler.evaluate(job.id, abstract)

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
        queue.submit_result(refine.id, job.id, result={
            "sections": [
                {
                    "frame_paths": ["/f0.png", "/f1.png"],
                    "transcript": "hello world",
                    "timestamp_range": [0, 60],
                },
            ],
        })
        new = scheduler.evaluate(job.id, refine)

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
        queue.submit_result(refine.id, job.id, result={
            "sections": [
                {"frame_paths": ["/f0.png"], "transcript": "first part.", "timestamp_range": [0, 30]},
                {"frame_paths": ["/f1.png", "/f2.png"], "transcript": "second part.", "timestamp_range": [30, 60]},
            ],
        })
        new = scheduler.evaluate(job.id, refine)

        assert len(new) == 4  # 2 analyze + 2 summarize
        analyze = [t for t in new if t.type == TaskType.ANALYZE_FRAMES]
        summarize = [t for t in new if t.type == TaskType.SUMMARIZE_TRANSCRIPT]
        assert len(analyze) == 2
        assert len(summarize) == 2
        # Sub-sections: chunk 0 split → indices 0 and 1
        indices = sorted(t.section_index for t in new)
        assert indices == [0, 0, 1, 1]
