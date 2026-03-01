"""End-to-end integration test of the full pipeline + work queue cycle."""

from unittest.mock import patch
from pathlib import Path

from visulize.storage import Storage
from visulize.work.models import Job, JobStatus, TaskType, TaskStatus
from visulize.work.queue import WorkQueue
from visulize.work.scheduler import Scheduler
from visulize.pipeline.runner import run_pipeline
from visulize.server import (
    _handle_poll_work,
    _handle_claim_task,
    _handle_submit_result,
    _handle_export_artifacts,
)


class TestEndToEnd:
    @patch("visulize.pipeline.runner.extract_keyframes")
    @patch("visulize.pipeline.runner.build_sections")
    @patch("visulize.pipeline.runner.detect_scenes")
    @patch("visulize.pipeline.runner.get_transcript")
    @patch("visulize.pipeline.runner.download_video")
    def test_full_cycle(self, mock_dl, mock_tr, mock_sc, mock_sect, mock_ex, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="https://youtube.com/watch?v=dQw4w9WgXcQ")
        store.save_job(job)

        # Create a fake .mp4 in ref_assets (shared video directory)
        ref_dir = store.get_ref_dir("dQw4w9WgXcQ")
        (ref_dir / "dQw4w9WgXcQ.mp4").write_bytes(b"\x00")

        mock_dl.return_value = {"id": "test", "title": "Test", "duration": 20}
        mock_tr.return_value = {
            "language": "en",
            "segments": [{"start": 0, "end": 20, "text": "content"}],
        }
        mock_sc.return_value = [(0.0, 20.0)]
        mock_sect.return_value = [
            {
                "index": 0,
                "start": 0.0,
                "end": 20.0,
                "transcript": "content",
                "dir_name": "000",
                "timestamp_range": [0.0, 20.0],
            },
        ]
        mock_ex.return_value = [{"path": "/f.png", "timestamp": 10.0}]

        # 1. Run pipeline — creates initial tasks
        run_pipeline(job.id, store)
        assert store.load_job(job.id).status.value == "ready"

        # 2. Agent polls work — should get analyze_frames + summarize_transcript
        poll_result = _handle_poll_work(job.id, 10, store)
        tasks = poll_result["tasks"]
        assert len(tasks) == 2
        task_types = {t["type"] for t in tasks}
        assert "analyze_frames" in task_types
        assert "summarize_transcript" in task_types

        # 3. Agent claims and completes analyze_frames
        analyze = [t for t in tasks if t["type"] == "analyze_frames"][0]
        _handle_claim_task(analyze["id"], job.id, store)
        _handle_submit_result(
            analyze["id"],
            job.id,
            {"analysis": {"description": "Shows Unity editor"}},
            store,
        )

        # 4. Agent claims and completes summarize_transcript
        summarize = [t for t in tasks if t["type"] == "summarize_transcript"][0]
        _handle_claim_task(summarize["id"], job.id, store)
        r = _handle_submit_result(
            summarize["id"],
            job.id,
            {"summary": {"text": "Intro to shaders"}},
            store,
        )
        # Both analyze + summarize done => annotate_section should spawn
        assert len(r["spawned_tasks"]) == 1

        # 5. Complete annotate_section
        tasks2 = _handle_poll_work(job.id, 10, store)["tasks"]
        annotate = [t for t in tasks2 if t["type"] == "annotate_section"][0]
        _handle_claim_task(annotate["id"], job.id, store)
        r2 = _handle_submit_result(annotate["id"], job.id, {"annotations": []}, store)
        # All annotate tasks done => consolidate_topics + generate_variants should spawn
        spawned_types = set()
        for tid in r2["spawned_tasks"]:
            all_tasks = _handle_poll_work(job.id, 10, store)["tasks"]
            for t in all_tasks:
                if t["id"] == tid:
                    spawned_types.add(t["type"])
        assert "consolidate_topics" in spawned_types

        # 5b. Complete consolidate_topics, generate_variants, and extract_section_operations
        tasks2b = _handle_poll_work(job.id, 20, store)["tasks"]
        # Complete generate_variants first if it exists
        gen_var = [t for t in tasks2b if t["type"] == "generate_variants"]
        for gv in gen_var:
            _handle_claim_task(gv["id"], job.id, store)
            _handle_submit_result(gv["id"], job.id, {"variants": []}, store)
        # Complete extract_section_operations
        tasks2b = _handle_poll_work(job.id, 20, store)["tasks"]
        sec_ops = [t for t in tasks2b if t["type"] == "extract_section_operations"]
        for so in sec_ops:
            _handle_claim_task(so["id"], job.id, store)
            _handle_submit_result(so["id"], job.id, {
                "section_index": 0,
                "operations": [{"id": "op_001", "name": "add_node", "category": "node_graph",
                                "parameters": {}, "description": "Add a node"}],
                "sequence": {"steps": [
                    {"op": "op_001", "bindings": {"type": "noise"}, "note": "Add noise node"},
                ]},
            }, store)
        # Complete consolidate_topics
        tasks2b = _handle_poll_work(job.id, 20, store)["tasks"]
        consolidate = [t for t in tasks2b if t["type"] == "consolidate_topics"][0]
        _handle_claim_task(consolidate["id"], job.id, store)
        r2b = _handle_submit_result(
            consolidate["id"], job.id, {"consolidated_index": {}, "merge_log": []}, store
        )
        # consolidate_topics done => compile_summary should spawn
        assert len(r2b["spawned_tasks"]) == 1

        # 6. Complete compile_summary
        tasks3 = _handle_poll_work(job.id, 10, store)["tasks"]
        compile_t = [t for t in tasks3 if t["type"] == "compile_summary"][0]
        _handle_claim_task(compile_t["id"], job.id, store)
        r3 = _handle_submit_result(
            compile_t["id"], job.id, {"compiled_summary": "Full summary text"}, store
        )
        # compile_summary done => extract_knowledge should spawn
        assert len(r3["spawned_tasks"]) == 1

        # 7. Complete extract_knowledge (merged skill + abstract)
        tasks4 = _handle_poll_work(job.id, 10, store)["tasks"]
        extract_k = [t for t in tasks4 if t["type"] == "extract_knowledge"][0]
        _handle_claim_task(extract_k["id"], job.id, store)
        r4 = _handle_submit_result(
            extract_k["id"], job.id, {
                "skill": {"skill_name": "Test", "steps": []},
                "abstract": {"core_principles": [], "design_patterns": [], "optimization_strategies": []},
            }, store
        )
        # extract_knowledge done => consolidate_operations should spawn (section ops already done)
        assert len(r4["spawned_tasks"]) == 1
        tasks4_all = _handle_poll_work(job.id, 20, store)["tasks"]
        assert any(t["type"] == "consolidate_operations" for t in tasks4_all)

        # 7b. Complete consolidate_operations
        co_task = [t for t in tasks4_all if t["type"] == "consolidate_operations"][0]
        _handle_claim_task(co_task["id"], job.id, store)
        r4b = _handle_submit_result(
            co_task["id"], job.id, {
                "domain": "Test",
                "operations": [{"id": "op_001", "name": "add_node", "category": "node_graph",
                                "parameters": {}, "description": "Add a node"}],
                "sequences": [],
            }, store
        )
        # consolidate_operations done => compile_documents should spawn
        assert len(r4b["spawned_tasks"]) == 1

        # 8. Complete compile_documents
        tasks5 = _handle_poll_work(job.id, 10, store)["tasks"]
        compile_doc = [t for t in tasks5 if t["type"] == "compile_documents"][0]
        _handle_claim_task(compile_doc["id"], job.id, store)
        _handle_submit_result(
            compile_doc["id"], job.id, {"documents": ["knowledge.md", "skill.md"]}, store
        )

        # 9. Export artifacts
        result = _handle_export_artifacts(job.id, store)
        assert Path(result["files"]["summary"]).name in ("summary.md", "knowledge.md")
        assert Path(result["files"]["skill"]).name == "skill.md"

        # 10. All tasks should be completed
        all_tasks = store.load_tasks(job.id)
        assert all(t.status == TaskStatus.COMPLETED for t in all_tasks)
        # analyze + summarize + annotate + generate_variants + extract_section_operations
        # + consolidate_topics + compile_summary + extract_knowledge
        # + consolidate_operations + compile_documents = 10
        assert len(all_tasks) == 10


class TestStreamingPipeline:
    @patch("visulize.pipeline.runner.extract_keyframes")
    @patch("visulize.pipeline.runner.get_transcript")
    @patch("visulize.pipeline.runner.download_video")
    def test_streaming_spawns_refine_scenes_per_chunk(
        self, mock_dl, mock_tr, mock_ex, tmp_path
    ):
        from visulize.pipeline.runner import run_streaming_pipeline

        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(
            source="https://youtube.com/watch?v=dQw4w9WgXcQ",
            options={"streaming": True, "chunk_seconds": 60.0},
        )
        store.save_job(job)

        # Create fake .mp4 in shared ref_assets
        ref_dir = store.get_ref_dir("dQw4w9WgXcQ")
        (ref_dir / "dQw4w9WgXcQ.mp4").write_bytes(b"\x00")

        mock_dl.return_value = {"id": "dQw4w9WgXcQ", "title": "Test", "duration": 120}
        mock_tr.return_value = {
            "language": "en",
            "segments": [
                {"start": 0, "end": 60, "text": "first chunk"},
                {"start": 60, "end": 120, "text": "second chunk"},
            ],
        }
        mock_ex.return_value = [{"path": "/f.png", "timestamp": 30.0}]

        # Run streaming pipeline — no scene detection, heuristic chunks dispatched directly
        run_streaming_pipeline(job.id, store)

        # 2 transcript segments at 60s chunk_target = 2 heuristic chunks = 2 REFINE_SCENES tasks
        tasks = store.load_tasks(job.id)
        assert len(tasks) == 2
        assert all(t.type == TaskType.REFINE_SCENES for t in tasks)
        assert {t.section_index for t in tasks} == {0, 1}

        # Job should be READY
        loaded_job = store.load_job(job.id)
        assert loaded_job.status == JobStatus.READY

        # Complete all REFINE_SCENES (no splitting)
        for t in tasks:
            _handle_claim_task(t.id, job.id, store)
            r = _handle_submit_result(t.id, job.id, {
                "sections": [{
                    "frame_paths": t.context["frame_paths"],
                    "transcript": t.context["transcript"],
                    "timestamp_range": t.context["timestamp_range"],
                }],
            }, store)
            # Each REFINE_SCENES spawns 2 tasks (analyze + summarize)
            assert len(r["spawned_tasks"]) == 2

        # Should now have 2 REFINE + 4 (2 analyze + 2 summarize) = 6 tasks
        all_tasks = store.load_tasks(job.id)
        assert len(all_tasks) == 6
