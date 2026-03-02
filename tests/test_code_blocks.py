"""Tests for code block extraction pipeline."""

from __future__ import annotations

import pytest

from visulize.work.models import Job, TaskType, TaskStatus
from visulize.work.queue import WorkQueue
from visulize.work.scheduler import Scheduler
from visulize.work.schemas import RESULT_SCHEMAS
from visulize.storage import Storage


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


def _submit_and_collect(queue, store, task_id, job_id, result):
    """Submit result and return newly spawned tasks."""
    before_ids = {t.id for t in store.load_tasks(job_id)}
    queue.submit_result(task_id, job_id, result=result)
    after = store.load_tasks(job_id)
    return [t for t in after if t.id not in before_ids]


class TestCodeBlockSpawning:
    def _setup(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        scheduler = Scheduler(queue, store)
        queue.set_scheduler(scheduler)
        return store, job, queue, scheduler

    def test_code_block_flagged_spawns_extract(self, tmp_path):
        """Completing ANALYZE_FRAMES with contains_code_block=true spawns EXTRACT_CODE_BLOCKS."""
        store, job, queue, scheduler = self._setup(tmp_path)
        t = queue.create_task(
            job.id, TaskType.ANALYZE_FRAMES,
            section_index=3,
            context={
                "frame_paths": ["/f0.png", "/f1.png", "/f2.png"],
                "transcript": "here we write the shader code",
            },
        )
        queue.claim(t.id, job.id)
        new = _submit_and_collect(queue, store, t.id, job.id, result={
            "analysis": {
                "section_topic": "Shader Code",
                "frame_descriptions": [
                    {"description": "Viewport", "contains_node_graph": False, "contains_code_block": False},
                    {"description": "IDE with Python", "contains_node_graph": False,
                     "contains_code_block": True, "code_language": "python", "code_context": "Shader parameter setup"},
                    {"description": "Terminal output", "contains_node_graph": False,
                     "contains_code_block": True, "code_language": "bash", "code_context": "Build commands"},
                ],
                "techniques_observed": ["Python scripting"],
            }
        })
        cb_tasks = [t for t in new if t.type == TaskType.EXTRACT_CODE_BLOCKS]
        assert len(cb_tasks) == 1
        ctx = cb_tasks[0].context
        assert len(ctx["flagged_frames"]) == 2
        assert ctx["flagged_frames"][0]["frame_path"] == "/f1.png"
        assert ctx["flagged_frames"][0]["code_language"] == "python"

    def test_no_code_blocks_no_spawn(self, tmp_path):
        """No EXTRACT_CODE_BLOCKS task if no frames contain code."""
        store, job, queue, scheduler = self._setup(tmp_path)
        t = queue.create_task(
            job.id, TaskType.ANALYZE_FRAMES,
            section_index=0,
            context={"frame_paths": ["/f0.png"], "transcript": "just talking"},
        )
        queue.claim(t.id, job.id)
        new = _submit_and_collect(queue, store, t.id, job.id, result={
            "analysis": {
                "section_topic": "Intro",
                "frame_descriptions": [
                    {"description": "Talking head", "contains_node_graph": False, "contains_code_block": False},
                ],
                "techniques_observed": [],
            }
        })
        cb_tasks = [t for t in new if t.type == TaskType.EXTRACT_CODE_BLOCKS]
        assert len(cb_tasks) == 0

    def test_idempotent_no_duplicate_spawn(self, tmp_path):
        """Should not spawn duplicate EXTRACT_CODE_BLOCKS for same section."""
        store, job, queue, scheduler = self._setup(tmp_path)
        queue.create_task(job.id, TaskType.EXTRACT_CODE_BLOCKS, section_index=3, context={"flagged_frames": []})
        t = queue.create_task(
            job.id, TaskType.ANALYZE_FRAMES,
            section_index=3,
            context={"frame_paths": ["/f0.png"], "transcript": "code here"},
        )
        queue.claim(t.id, job.id)
        new = _submit_and_collect(queue, store, t.id, job.id, result={
            "analysis": {
                "section_topic": "Code",
                "frame_descriptions": [
                    {"description": "IDE", "contains_node_graph": False,
                     "contains_code_block": True, "code_language": "python", "code_context": "test"},
                ],
                "techniques_observed": [],
            }
        })
        cb_tasks = [t for t in new if t.type == TaskType.EXTRACT_CODE_BLOCKS]
        assert len(cb_tasks) == 0


class TestCodeBlockServerIntegration:
    def test_code_blocks_task_round_trip(self, tmp_path):
        """EXTRACT_CODE_BLOCKS task should store and retrieve results correctly."""
        store = Storage(data_dir=str(tmp_path / "data"))
        job = Job.create(source="test.mp4")
        store.save_job(job)

        queue = WorkQueue(store)
        t = queue.create_task(
            job.id, TaskType.EXTRACT_CODE_BLOCKS,
            section_index=0,
            context={"flagged_frames": []},
        )
        queue.claim(t.id, job.id)
        queue.submit_result(t.id, job.id, result={
            "code_blocks": [
                {"code": "print('hello')", "language": "python", "source": "visual",
                 "context": "Hello world", "complete": True}
            ],
            "summary": "Basic Python",
        })

        tasks = store.load_tasks(job.id)
        cb_tasks = [t for t in tasks if t.type == TaskType.EXTRACT_CODE_BLOCKS
                     and t.status == TaskStatus.COMPLETED]
        assert len(cb_tasks) == 1
        assert cb_tasks[0].result["code_blocks"][0]["code"] == "print('hello')"


class TestCodeBlockExport:
    def test_knowledge_doc_renders_code_examples(self, tmp_path):
        """knowledge.md should render code blocks when code_blocks context provided."""
        from tests.test_documents import _make_rich_context
        from visulize.export.documents import compile_knowledge_doc

        context = _make_rich_context()
        context["code_blocks"] = {
            1: {
                "code_blocks": [
                    {
                        "code": "shader.set_parameter('roughness', 0.5)\nshader.compile()",
                        "language": "python",
                        "source": "visual",
                        "context": "Setting PBR material parameters",
                        "frame_index": 0,
                        "timestamp": 125.5,
                        "complete": True,
                    }
                ],
                "summary": "Python shader configuration code",
            }
        }
        path = compile_knowledge_doc(context, tmp_path / "output")
        text = path.read_text()
        assert "## Code Examples" in text
        assert "```python" in text
        assert "shader.set_parameter" in text
        assert "Setting PBR material parameters" in text

    def test_knowledge_doc_no_code_section_when_empty(self, tmp_path):
        """No Code Examples section when no code_blocks in context."""
        from tests.test_documents import _make_rich_context
        from visulize.export.documents import compile_knowledge_doc

        context = _make_rich_context()
        path = compile_knowledge_doc(context, tmp_path / "output")
        text = path.read_text()
        assert "## Code Examples" not in text

    def test_normalize_code_blocks_handles_variations(self):
        """Normalization should accept field name variations."""
        from visulize.export.documents import _normalize_code_blocks

        result = _normalize_code_blocks({
            "code_blocks": [{"code": "x = 1", "language": "Python"}],
        })
        assert len(result["code_blocks"]) == 1
        assert result["code_blocks"][0]["language"] == "python"

        result = _normalize_code_blocks({
            "code_examples": [{"code": "y = 2", "language": "JS"}],
        })
        assert len(result["code_blocks"]) == 1

        result = _normalize_code_blocks({})
        assert result["code_blocks"] == []
