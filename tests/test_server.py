"""Tests for MCP server tool handlers (unit-level, no actual MCP transport)."""

from pathlib import Path

import cv2
import numpy as np

from visulize.storage import Storage
from visulize.work.models import Job, JobStatus, Task, TaskType, TaskStatus, Section
from visulize.work.queue import WorkQueue
from visulize.work.scheduler import Scheduler

from visulize.server import (
    _get_storage,
    _handle_get_job_status,
    _handle_list_jobs,
    _handle_poll_work,
    _handle_claim_task,
    _handle_batch_claim,
    _handle_submit_result,
    _handle_fail_task,
    _handle_get_task,
    _handle_get_manifest,
    _handle_export_artifacts,
    _handle_unclaim_task,
    _handle_batch_submit,
    _handle_poll_and_claim,
    _handle_release_task,
    _handle_search_tasks,
    _handle_revert_task,
    _truncate_poll_response,
    _parse_batch_file,
    _select_fields,
    _validate_path_in_data_dir,
)


class TestServerHandlers:
    def _setup(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        return store

    def test_handle_get_job_status(self, tmp_path):
        store = self._setup(tmp_path)
        job = Job.create(source="test.mp4")
        job.update_status(JobStatus.READY, progress=1.0)
        store.save_job(job)
        queue = WorkQueue(store)
        queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={})
        t = queue.create_task(job.id, TaskType.SUMMARIZE_TRANSCRIPT, context={})
        queue.claim(t.id, job.id)
        queue.submit_result(t.id, job.id, result={})

        result = _handle_get_job_status(job.id, store)
        assert result["status"] == "ready"
        assert result["tasks"]["completed"] == 1
        assert result["tasks"]["pending"] == 1

    def test_handle_poll_and_claim(self, tmp_path):
        store = self._setup(tmp_path)
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        t = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={"x": 1})

        result = _handle_poll_work(job.id, 5, store)
        assert len(result["tasks"]) == 1
        assert result["tasks"][0]["id"] == t.id

        claimed = _handle_claim_task(t.id, job.id, store)
        assert claimed["status"] == "claimed"

    def test_poll_work_includes_groups(self, tmp_path):
        """poll_work should include groups clustering tasks by section_index."""
        store = self._setup(tmp_path)
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)

        queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={}, section_index=0)
        queue.create_task(job.id, TaskType.SUMMARIZE_TRANSCRIPT, context={}, section_index=0)
        queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={}, section_index=1)
        queue.create_task(job.id, TaskType.SUMMARIZE_TRANSCRIPT, context={}, section_index=1)

        result = _handle_poll_work(job.id, 10, store)
        assert "groups" in result
        assert "tasks" in result
        groups = result["groups"]
        assert "0" in groups
        assert "1" in groups
        assert len(groups["0"]) == 2
        assert len(groups["1"]) == 2

    def test_handle_submit_result_triggers_scheduler(self, tmp_path):
        store = self._setup(tmp_path)
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        t1 = queue.create_task(
            job.id, TaskType.ANALYZE_FRAMES, context={}, section_index=0
        )
        t2 = queue.create_task(
            job.id, TaskType.SUMMARIZE_TRANSCRIPT, context={}, section_index=0
        )

        queue.claim(t1.id, job.id)
        _handle_submit_result(t1.id, job.id, {"analysis": "x"}, store)
        queue.claim(t2.id, job.id)
        result = _handle_submit_result(t2.id, job.id, {"summary": "y"}, store)

        assert len(result["spawned_tasks"]) == 1

    def test_handle_export_artifacts(self, tmp_path):
        store = self._setup(tmp_path)
        job = Job.create(source="test.mp4")
        store.save_job(job)
        sections = [
            Section(index=0, start=0.0, end=10.0, transcript="hi", keyframe_paths=[])
        ]
        store.save_manifest(job.id, sections, {"title": "Test", "url": ""})

        queue = WorkQueue(store)
        t = queue.create_task(
            job.id,
            TaskType.COMPILE_SUMMARY,
            context={
                "sections": [
                    {
                        "section_index": 0,
                        "analysis": {"description": "x"},
                        "summary": {"text": "y"},
                    }
                ]
            },
        )
        queue.claim(t.id, job.id)
        queue.submit_result(t.id, job.id, result={"compiled_summary": "Full summary"})

        result = _handle_export_artifacts(job.id, store)
        assert "summary" in result["files"]
        assert "instructions" in result["files"]
        assert "skill" in result["files"]

    def test_export_prefers_compile_documents_result(self, tmp_path):
        """export_artifacts should use compile_documents result over context when available."""
        store = self._setup(tmp_path)
        job = Job.create(source="test.mp4")
        store.save_job(job)
        sections = [
            Section(index=0, start=0.0, end=10.0, transcript="hi", keyframe_paths=[])
        ]
        store.save_manifest(job.id, sections, {"title": "Test", "url": ""})

        queue = WorkQueue(store)
        t = queue.create_task(
            job.id,
            TaskType.COMPILE_DOCUMENTS,
            context={
                "video_meta": {"title": "Context Title", "url": ""},
                "summary": {"compiled_summary": "Context summary"},
                "abstract": {},
                "skill": {},
                "sections": [],
            },
        )
        queue.claim(t.id, job.id)
        queue.submit_result(t.id, job.id, result={
            "documents": {
                "tutorial_guide": {"overview": "Result overview from agent"},
                "skill_reference": {"skill_name": "Result Skill"},
                "knowledge_base": {
                    "core_principles": [
                        {"name": "Result Principle", "description": "From result"}
                    ]
                },
            },
        })

        result = _handle_export_artifacts(job.id, store)
        knowledge_text = Path(result["files"]["summary"]).read_text()
        assert "Result overview from agent" in knowledge_text
        assert "Result Principle" in knowledge_text

    def test_submit_result_includes_unlocked(self, tmp_path):
        """submit_result response should include compact info about spawned+unlocked tasks."""
        store = self._setup(tmp_path)
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        t1 = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={}, section_index=0)
        t2 = queue.create_task(job.id, TaskType.SUMMARIZE_TRANSCRIPT, context={}, section_index=0)

        queue.claim(t1.id, job.id)
        _handle_submit_result(t1.id, job.id, {"analysis": "x"}, store)
        queue.claim(t2.id, job.id)
        result = _handle_submit_result(t2.id, job.id, {"summary": "y"}, store)

        assert "unlocked" in result
        assert len(result["unlocked"]) == 1
        unlocked = result["unlocked"][0]
        assert "id" in unlocked
        assert unlocked["type"] == "annotate_section"
        assert unlocked["section_index"] == 0

    def test_handle_unclaim_task(self, tmp_path):
        store = self._setup(tmp_path)
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        t = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={"x": 1})
        queue.claim(t.id, job.id)

        result = _handle_unclaim_task(t.id, job.id, store)
        assert result["status"] == "unclaimed"
        assert result["task_id"] == t.id

    def test_handle_claim_task_compact(self, tmp_path):
        """claim_task with compact=True returns only id/type/section_index/status."""
        store = self._setup(tmp_path)
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        t = queue.create_task(
            job.id, TaskType.ANALYZE_FRAMES,
            context={"large_payload": "x" * 1000},
            section_index=2,
        )

        result = _handle_claim_task(t.id, job.id, store, compact=True)

        # Compact response has exactly these keys
        assert result["id"] == t.id
        assert result["type"] == "analyze_frames"
        assert result["section_index"] == 2
        assert result["status"] == "claimed"

        # Compact response must NOT contain heavy keys
        assert "context" not in result
        assert "result" not in result
        assert "depends_on" not in result
        assert "job_id" not in result
        assert "claimed_at" not in result

    def test_handle_claim_task_full_by_default(self, tmp_path):
        """claim_task without compact returns the full task payload (backward compat)."""
        store = self._setup(tmp_path)
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        t = queue.create_task(
            job.id, TaskType.ANALYZE_FRAMES,
            context={"payload": "data"},
        )

        result = _handle_claim_task(t.id, job.id, store)

        # Full response includes context and other fields
        assert "context" in result
        assert result["context"]["payload"] == "data"
        assert "depends_on" in result

    def test_export_includes_topic_index(self, tmp_path):
        """export_artifacts should load topic index and include it in the export context."""
        from visulize.topic_index import TopicIndex
        store = self._setup(tmp_path)
        job = Job.create(source="test.mp4")
        store.save_job(job)
        sections = [Section(index=0, start=0.0, end=10.0, transcript="hi", keyframe_paths=[])]
        store.save_manifest(job.id, sections, {"title": "Test", "url": ""})

        # Save a topic index
        idx = TopicIndex()
        idx.add("Color Ramp", task_id="t1", section_index=0)
        entry = list(idx._entries.values())[0]
        entry["category"] = "node"
        store.save_topic_index(job.id, idx)

        queue = WorkQueue(store)
        t = queue.create_task(
            job.id, TaskType.COMPILE_DOCUMENTS,
            context={
                "video_meta": {"title": "Test", "url": ""},
                "summary": {"compiled_summary": "Summary text"},
                "abstract": {},
                "skill": {},
                "sections": [
                    {
                        "section_index": 0,
                        "annotations": {"section_title": "Color Ramp Section"},
                        "summary": {"summary": "test", "timestamp_range": [0, 10]},
                    },
                ],
            },
        )
        queue.claim(t.id, job.id)
        queue.submit_result(t.id, job.id, result={"status": "complete"})

        result = _handle_export_artifacts(job.id, store)
        knowledge_text = Path(result["files"]["summary"]).read_text()
        assert "Key Topics" in knowledge_text
        assert "Color Ramp" in knowledge_text

    def test_handle_batch_submit(self, tmp_path):
        """batch_submit should complete multiple tasks and trigger scheduler for each."""
        store = self._setup(tmp_path)
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        t1 = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={}, section_index=0)
        t2 = queue.create_task(job.id, TaskType.SUMMARIZE_TRANSCRIPT, context={}, section_index=0)
        queue.claim(t1.id, job.id)
        queue.claim(t2.id, job.id)

        result = _handle_batch_submit(
            [
                {"task_id": t1.id, "result": {"analysis": "x"}},
                {"task_id": t2.id, "result": {"summary": "y"}},
            ],
            job.id,
            store,
        )

        assert result["submitted"] == 2
        # Second submission triggers annotate_section spawn
        assert len(result["spawned_tasks"]) == 1
        assert result["unlocked"][0]["type"] == "annotate_section"

    def test_handle_poll_and_claim_atomic(self, tmp_path):
        """poll_and_claim should return already-claimed tasks in one call."""
        store = self._setup(tmp_path)
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        t1 = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={"x": 1})
        t2 = queue.create_task(job.id, TaskType.SUMMARIZE_TRANSCRIPT, context={"y": 2})

        result = _handle_poll_and_claim(job.id, 5, store)

        assert len(result["tasks"]) == 2
        # Tasks should be claimed
        for task_dict in result["tasks"]:
            assert task_dict["status"] == "claimed"

    def test_handle_release_task_unclaim(self, tmp_path):
        """release_task with permanent=False should unclaim (revert to pending)."""
        store = self._setup(tmp_path)
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        t = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={})
        queue.claim(t.id, job.id)

        result = _handle_release_task(t.id, job.id, store, permanent=False)
        assert result["status"] == "unclaimed"

    def test_handle_release_task_permanent(self, tmp_path):
        """release_task with permanent=True should mark as failed."""
        store = self._setup(tmp_path)
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        t = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={})
        queue.claim(t.id, job.id)

        result = _handle_release_task(t.id, job.id, store, permanent=True, reason="broken")
        assert result["status"] == "failed"

        # Verify the task is actually failed in storage
        task = queue.get_task(t.id, job.id)
        assert task.status == TaskStatus.FAILED

    def test_search_tasks_by_task_id(self, tmp_path):
        """search_tasks with task_id should return only the matching task."""
        store = self._setup(tmp_path)
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        t1 = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={})
        t2 = queue.create_task(job.id, TaskType.SUMMARIZE_TRANSCRIPT, context={})

        result = _handle_search_tasks(job.id, store, task_id=t1.id)
        assert len(result) == 1
        assert result[0]["id"] == t1.id

    def test_export_includes_operations(self, tmp_path):
        """export_artifacts should include operations.json when EXTRACT_OPERATIONS is completed."""
        import json
        store = self._setup(tmp_path)
        job = Job.create(source="test.mp4")
        store.save_job(job)
        sections = [Section(index=0, start=0.0, end=10.0, transcript="hi", keyframe_paths=[])]
        store.save_manifest(job.id, sections, {"title": "Test", "url": ""})

        queue = WorkQueue(store)

        # Create and complete EXTRACT_OPERATIONS task
        eo = queue.create_task(
            job.id, TaskType.EXTRACT_OPERATIONS,
            context={},
        )
        queue.claim(eo.id, job.id)
        queue.submit_result(eo.id, job.id, result={
            "domain": "Blender 4.0",
            "abstract_categories": [
                {"domain": "object_manipulation", "abstract": "scene_object_management",
                 "rationale": "Adding/transforming objects is universal across 3D tools"},
            ],
            "operations": [
                {"id": "op_001", "name": "add_cube", "category": "object_manipulation",
                 "parameters": {}, "description": "Add a cube",
                 "abstract": {
                     "name": "add_primitive_shape",
                     "description": "Insert a predefined geometric primitive into the scene",
                     "category": "scene_object_management",
                     "parameters": {},
                 }}
            ],
            "sequences": [
                {"name": "Basic Modeling", "skill_ref": "s1", "steps": ["op_001"], "bindings": {},
                 "abstract": {
                     "name": "Primitive-Based Modeling",
                     "description": "Construct geometry starting from primitive shapes",
                     "workflow_pattern": "mesh_modeling",
                 }}
            ],
        })

        # Create and complete COMPILE_DOCUMENTS task
        cd = queue.create_task(
            job.id, TaskType.COMPILE_DOCUMENTS,
            context={
                "video_meta": {"title": "Test", "url": ""},
                "summary": {"compiled_summary": "Test summary"},
                "abstract": {},
                "skill": {},
                "sections": [],
            },
        )
        queue.claim(cd.id, job.id)
        queue.submit_result(cd.id, job.id, result={"status": "complete"})

        result = _handle_export_artifacts(job.id, store)
        assert "operations" in result["files"]
        ops_data = json.loads(Path(result["files"]["operations"]).read_text())
        assert ops_data["domain"] == "Blender 4.0"
        assert len(ops_data["operations"]) == 1
        assert ops_data["operations"][0]["name"] == "add_cube"
        # Verify abstract fields flow through
        assert len(ops_data["abstract_categories"]) == 1
        assert ops_data["abstract_categories"][0]["abstract"] == "scene_object_management"
        assert ops_data["operations"][0]["abstract"]["name"] == "add_primitive_shape"
        assert ops_data["operations"][0]["abstract"]["category"] == "scene_object_management"
        assert ops_data["sequences"][0]["abstract"]["workflow_pattern"] == "mesh_modeling"

    def test_handle_revert_task(self, tmp_path):
        """revert_task should reset a completed task to pending."""
        store = self._setup(tmp_path)
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        t = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={"x": 1})
        queue.claim(t.id, job.id)
        queue.submit_result(t.id, job.id, result={"analysis": "done"})

        result = _handle_revert_task(t.id, job.id, False, store)
        assert result["status"] == "reverted"
        assert result["task_id"] == t.id
        assert result["cascade_affected"] == []

        # Verify task is actually pending in storage
        reverted = queue.get_task(t.id, job.id)
        assert reverted.status == TaskStatus.PENDING
        assert reverted.result is None

    def test_handle_revert_task_cascade(self, tmp_path):
        """revert_task with cascade=True should fail downstream tasks."""
        store = self._setup(tmp_path)
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        t1 = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={})
        t2 = queue.create_task(job.id, TaskType.ANNOTATE_SECTION, context={}, depends_on=[t1.id])
        queue.claim(t1.id, job.id)
        queue.submit_result(t1.id, job.id, result={"analysis": "x"})

        result = _handle_revert_task(t1.id, job.id, True, store)
        assert result["status"] == "reverted"
        assert t2.id in result["cascade_affected"]

        # Downstream task should be failed
        downstream = queue.get_task(t2.id, job.id)
        assert downstream.status == TaskStatus.FAILED
        assert "Cascade-reverted" in downstream.error

    def test_truncate_poll_response_strips_large_context(self):
        """_truncate_poll_response should strip context when response is too large."""
        import json

        tasks = [{"id": f"t{i}", "type": "analyze", "context": {"data": "x" * 50000}} for i in range(10)]
        response = {"tasks": tasks, "groups": {}}
        truncated = _truncate_poll_response(response, max_chars=200_000)
        assert len(json.dumps(truncated, default=str)) <= 200_000
        # Context should be truncated
        for t in truncated["tasks"]:
            if "context" in t:
                assert t["context"].get("_truncated") is True or "context" not in t

    def test_truncate_poll_response_passes_small(self):
        """_truncate_poll_response should pass through small responses unchanged."""
        response = {"tasks": [{"id": "t1", "context": {"small": "data"}}], "groups": {}}
        truncated = _truncate_poll_response(response)
        assert truncated["tasks"][0]["context"] == {"small": "data"}

    def test_parse_batch_file_dict_format(self, tmp_path, monkeypatch):
        """_parse_batch_file should handle dict format {task_id: result}."""
        import json
        import visulize.server as _srv

        monkeypatch.setattr(_srv, "DATA_DIR", tmp_path)
        data = {"task_1": {"key": "val1"}, "task_2": {"key": "val2"}}
        f = tmp_path / "results.json"
        f.write_text(json.dumps(data))
        parsed = _parse_batch_file(str(f))
        assert len(parsed) == 2
        ids = {p["task_id"] for p in parsed}
        assert ids == {"task_1", "task_2"}

    def test_parse_batch_file_list_format(self, tmp_path, monkeypatch):
        """_parse_batch_file should handle list format [{task_id, result}]."""
        import json
        import visulize.server as _srv

        monkeypatch.setattr(_srv, "DATA_DIR", tmp_path)
        data = [{"task_id": "t1", "result": {"k": "v"}}]
        f = tmp_path / "results.json"
        f.write_text(json.dumps(data))
        parsed = _parse_batch_file(str(f))
        assert len(parsed) == 1
        assert parsed[0]["task_id"] == "t1"

    def test_parse_batch_file_rejects_outside_data_dir(self, tmp_path, monkeypatch):
        """_parse_batch_file must reject paths outside DATA_DIR."""
        import json
        import visulize.server as _srv

        data_dir = tmp_path / "data"
        data_dir.mkdir()
        monkeypatch.setattr(_srv, "DATA_DIR", data_dir)

        # Write the file outside DATA_DIR
        outside = tmp_path / "secrets.json"
        outside.write_text(json.dumps([{"task_id": "t1", "result": {}}]))

        import pytest
        with pytest.raises(ValueError, match="outside the allowed data directory"):
            _parse_batch_file(str(outside))

    def test_export_reconstructs_sections_from_annotate_tasks(self, tmp_path):
        """When compile_documents has no sections (pyramid path), export should
        reconstruct them from completed annotate_section tasks."""
        store = self._setup(tmp_path)
        job = Job.create(source="test.mp4")
        store.save_job(job)
        sections = [
            Section(index=0, start=0.0, end=30.0, transcript="hello", keyframe_paths=["/f0.png"]),
            Section(index=1, start=30.0, end=60.0, transcript="world", keyframe_paths=["/f1.png"]),
        ]
        store.save_manifest(job.id, sections, {"title": "Pyramid Test", "url": ""})

        queue = WorkQueue(store)

        # Create annotate_section tasks (completed) with per-section data
        for i, sec in enumerate(sections):
            at = queue.create_task(
                job.id, TaskType.ANNOTATE_SECTION,
                section_index=i,
                context={
                    "frame_paths": sec.keyframe_paths,
                    "analysis": {"description": f"analysis {i}"},
                    "summary": {"text": f"summary {i}"},
                },
            )
            queue.claim(at.id, job.id)
            queue.submit_result(at.id, job.id, result={
                "section_title": f"Section {i}",
                "key_techniques": [f"technique_{i}"],
            })

        # Create compile_documents task with distilled_chunks but NO sections (pyramid path)
        cd = queue.create_task(
            job.id, TaskType.COMPILE_DOCUMENTS,
            context={
                "video_meta": {"title": "Pyramid Test", "url": ""},
                "summary": {"compiled_summary": "A summary"},
                "abstract": {},
                "skill": {},
                "sections": [],
                "distilled_chunks": [{"chunk_index": 0, "summary": "chunk 0"}],
            },
        )
        queue.claim(cd.id, job.id)
        queue.submit_result(cd.id, job.id, result={
            "documents": {
                "tutorial_guide": {"overview": "Pyramid overview"},
                "skill_reference": {"skill_name": "PyramidSkill"},
                "knowledge_base": {
                    "core_principles": [{"name": "P1", "description": "d1"}]
                },
            },
        })

        result = _handle_export_artifacts(job.id, store)
        knowledge_text = Path(result["files"]["summary"]).read_text()
        # Verify sections were reconstructed — section titles from annotations appear
        assert "Section 0" in knowledge_text
        assert "Section 1" in knowledge_text


def _make_frame(tmp_path, w=200, h=100):
    """Create a small test frame with a red square."""
    img = np.zeros((h, w, 3), dtype=np.uint8)
    img[10:20, 10:20] = (0, 0, 255)
    path = tmp_path / "frame.png"
    cv2.imwrite(str(path), img)
    return path


class TestFrameOpTools:
    async def test_crop_frame(self, tmp_path, monkeypatch):
        import visulize.server as _srv
        monkeypatch.setattr(_srv, "DATA_DIR", tmp_path)
        from visulize.server import crop_frame

        frame = _make_frame(tmp_path)
        result = await crop_frame(str(frame), x=0, y=0, w=50, h=50)
        assert "cropped_path" in result
        assert Path(result["cropped_path"]).exists()
        assert result["dimensions"] == [50, 50]

    async def test_grid_split_frame(self, tmp_path, monkeypatch):
        import visulize.server as _srv
        monkeypatch.setattr(_srv, "DATA_DIR", tmp_path)
        from visulize.server import grid_split_frame

        frame = _make_frame(tmp_path)
        result = await grid_split_frame(str(frame), rows=2, cols=2)
        assert len(result["tiles"]) == 4
        for tile in result["tiles"]:
            assert Path(tile["path"]).exists()

    async def test_composite_frame(self, tmp_path, monkeypatch):
        import visulize.server as _srv
        monkeypatch.setattr(_srv, "DATA_DIR", tmp_path)
        from visulize.server import composite_frame

        frame = _make_frame(tmp_path)
        result = await composite_frame(str(frame), operations=[
            {"type": "crop", "x": 0, "y": 0, "w": 100, "h": 50},
        ])
        assert "output_path" in result
        assert Path(result["output_path"]).exists()
        assert result["operations_applied"] == 1


class TestPathValidation:
    """Tests for _validate_path_in_data_dir path-traversal protection."""

    def test_path_inside_data_dir_is_accepted(self, tmp_path, monkeypatch):
        import visulize.server as _srv
        monkeypatch.setattr(_srv, "DATA_DIR", tmp_path)

        inner = tmp_path / "jobs" / "abc123" / "frame.png"
        inner.parent.mkdir(parents=True)
        inner.touch()
        result = _validate_path_in_data_dir(str(inner))
        assert result == inner.resolve()

    def test_path_outside_data_dir_raises(self, tmp_path, monkeypatch):
        import pytest
        import visulize.server as _srv

        data_dir = tmp_path / "data"
        data_dir.mkdir()
        monkeypatch.setattr(_srv, "DATA_DIR", data_dir)

        outside = tmp_path / "outside.png"
        outside.touch()
        with pytest.raises(ValueError, match="outside the allowed data directory"):
            _validate_path_in_data_dir(str(outside))

    def test_symlink_traversal_is_blocked(self, tmp_path, monkeypatch):
        """A symlink that resolves outside DATA_DIR must be rejected."""
        import pytest
        import visulize.server as _srv

        data_dir = tmp_path / "data"
        data_dir.mkdir()
        monkeypatch.setattr(_srv, "DATA_DIR", data_dir)

        secret = tmp_path / "secret.txt"
        secret.write_text("sensitive")
        link = data_dir / "evil_link.txt"
        link.symlink_to(secret)

        # The resolved path of the symlink is outside data_dir
        with pytest.raises(ValueError, match="outside the allowed data directory"):
            _validate_path_in_data_dir(str(link))


class TestSelectFields:
    """Tests for _select_fields and get_task with fields param."""

    def test_select_top_level_fields(self):
        task_dict = {
            "id": "t1",
            "type": "annotate_section",
            "section_index": 0,
            "status": "completed",
            "context": {
                "summary": {"text": "sum"},
                "analysis": {"desc": "A", "frame_descriptions": [1, 2]},
                "frame_paths": ["/a.png"],
            },
            "result": {"title": "T"},
        }
        filtered = _select_fields(task_dict, ["summary", "frame_paths"])
        assert filtered["context"]["summary"] == {"text": "sum"}
        assert filtered["context"]["frame_paths"] == ["/a.png"]
        assert "analysis" not in filtered["context"]
        # Core fields always included
        assert filtered["id"] == "t1"
        assert filtered["result"] == {"title": "T"}

    def test_select_nested_fields(self):
        task_dict = {
            "id": "t1",
            "type": "annotate_section",
            "status": "completed",
            "context": {
                "analysis": {
                    "description": "A",
                    "frame_descriptions": [1, 2],
                    "section_topic": "Topic",
                },
            },
        }
        filtered = _select_fields(task_dict, ["analysis.description", "analysis.section_topic"])
        assert filtered["context"]["analysis"]["description"] == "A"
        assert filtered["context"]["analysis"]["section_topic"] == "Topic"
        assert "frame_descriptions" not in filtered["context"]["analysis"]

    def test_select_missing_fields_graceful(self):
        task_dict = {
            "id": "t1",
            "type": "test",
            "status": "pending",
            "context": {"summary": {"text": "x"}},
        }
        filtered = _select_fields(task_dict, ["nonexistent", "summary"])
        assert filtered["context"]["summary"] == {"text": "x"}
        assert "nonexistent" not in filtered["context"]

    def test_handle_get_task_with_fields(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        t = queue.create_task(
            job.id, TaskType.ANNOTATE_SECTION, section_index=0,
            context={
                "frame_paths": ["/a.png", "/b.png"],
                "analysis": {"description": "A", "frame_descriptions": [1, 2]},
                "summary": {"text": "sum"},
            },
        )

        # With fields — only get summary
        result = _handle_get_task(t.id, job.id, store, fields=["summary"])
        assert "summary" in result["context"]
        assert "frame_paths" not in result["context"]
        assert "analysis" not in result["context"]

    def test_handle_get_task_without_fields_returns_full(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        t = queue.create_task(
            job.id, TaskType.ANNOTATE_SECTION, section_index=0,
            context={
                "frame_paths": ["/a.png"],
                "analysis": {"description": "A"},
                "summary": {"text": "sum"},
            },
        )

        # Without fields — full payload
        result = _handle_get_task(t.id, job.id, store)
        assert result["context"]["frame_paths"] == ["/a.png"]
        assert result["context"]["analysis"]["description"] == "A"
        assert result["context"]["summary"]["text"] == "sum"

