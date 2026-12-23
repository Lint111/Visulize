"""Tests for output quality improvement features."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from visulize.work.models import Job, TaskType, TaskStatus
from visulize.work.schemas import RESULT_SCHEMAS
from visulize.work.queue import WorkQueue
from visulize.work.scheduler import Scheduler
from visulize.storage import Storage


class TestCodeBlockConsolidation:
    def test_extract_function_name_csharp(self):
        from visulize.export.documents import _extract_function_name

        assert _extract_function_name("float CalculateDensity(Vector2 point)\n{\n    return 0;\n}") == "CalculateDensity"
        assert _extract_function_name("void Update()\n{\n}") == "Update"
        assert _extract_function_name("static float SmoothingKernel(float r, float d)\n{}") == "SmoothingKernel"
        assert _extract_function_name("x = 1;") is None
        assert _extract_function_name("Vector2[] positions;") is None

    def test_consolidate_keeps_most_complete(self):
        from visulize.export.documents import _consolidate_code_blocks

        blocks = [
            {"code": "void Update()\n{\n    // v1\n}", "language": "csharp", "context": "First version", "source": "visual", "complete": True},
            {"code": "void Update()\n{\n    velocity += gravity * dt;\n    position += velocity * dt;\n    ResolveCollisions();\n}", "language": "csharp", "context": "Final version", "source": "visual", "complete": True},
        ]
        result = _consolidate_code_blocks(blocks)
        assert len(result) == 1
        assert "ResolveCollisions" in result[0]["code"]

    def test_consolidate_preserves_unique_functions(self):
        from visulize.export.documents import _consolidate_code_blocks

        blocks = [
            {"code": "void Update() { }", "language": "csharp", "context": "Loop", "source": "visual", "complete": True},
            {"code": "float CalculateDensity(Vector2 p) { return 0; }", "language": "csharp", "context": "Density", "source": "visual", "complete": True},
        ]
        result = _consolidate_code_blocks(blocks)
        assert len(result) == 2

    def test_consolidate_handles_non_function_code(self):
        from visulize.export.documents import _consolidate_code_blocks

        blocks = [
            {"code": "Vector2[] positions;\nVector2[] velocities;", "language": "csharp", "context": "Variables", "source": "visual", "complete": True},
            {"code": "void Update() { }", "language": "csharp", "context": "Loop", "source": "visual", "complete": True},
        ]
        result = _consolidate_code_blocks(blocks)
        assert len(result) == 2


class TestSkillHowTo:
    def test_extract_knowledge_schema_has_how_to(self):
        """extract_knowledge skill entries should include how_to field."""
        schema = RESULT_SCHEMAS[TaskType.EXTRACT_KNOWLEDGE]
        skill_section = schema.get("skill", {})
        skill_tree = skill_section.get("skill_tree", {})
        skills_list = skill_tree.get("core_skills", [])
        assert len(skills_list) > 0
        skill_entry = skills_list[0]
        assert "how_to" in skill_entry

    def test_extract_knowledge_prompt_mentions_how_to(self):
        schema = RESULT_SCHEMAS[TaskType.EXTRACT_KNOWLEDGE]
        prompt = schema.get("_prompt", "")
        assert "how_to" in prompt


class TestSkillDocHowTo:
    def test_skill_doc_renders_how_to(self, tmp_path):
        from tests.test_documents import _make_rich_context
        from visulize.export.documents import compile_skill_doc

        context = _make_rich_context()
        context["skill"] = {
            "skill_name": "Test Skill",
            "skill_category": "Programming",
            "difficulty": "intermediate",
            "software": ["Unity"],
            "prerequisites": ["Basic math"],
            "skill_tree": {
                "core_skills": [
                    {
                        "id": "s1",
                        "name": "Particle Basics",
                        "description": "Set up gravity-driven particles.",
                        "how_to": "Create a Vector2[] positions array. In Update(), apply gravity via velocity += Vector2.down * g * dt, then integrate position += velocity * dt.",
                        "techniques": ["Euler Integration"],
                        "section_refs": [0],
                    }
                ],
                "optimization_skills": [],
            },
            "steps": ["s1: Particle Basics"],
            "transferable_concepts": ["Euler integration"],
        }
        path = compile_skill_doc(context, tmp_path / "output")
        text = path.read_text()
        assert "Vector2[] positions array" in text

    def test_skill_doc_without_how_to_still_works(self, tmp_path):
        from tests.test_documents import _make_rich_context
        from visulize.export.documents import compile_skill_doc

        context = _make_rich_context()
        context["skill"] = {
            "skill_name": "Test Skill",
            "skill_category": "Programming",
            "difficulty": "beginner",
            "software": ["Unity"],
            "prerequisites": [],
            "skill_tree": {
                "core_skills": [
                    {
                        "id": "s1",
                        "name": "Basic Skill",
                        "description": "Does stuff.",
                        "techniques": ["Technique A"],
                        "section_refs": [0],
                    }
                ],
                "optimization_skills": [],
            },
            "steps": ["s1: Basic Skill"],
            "transferable_concepts": [],
        }
        path = compile_skill_doc(context, tmp_path / "output")
        text = path.read_text()
        assert "Basic Skill" in text
        assert "Does stuff." in text


class TestEquationExtraction:
    def test_extract_equations_type_exists(self):
        assert TaskType.EXTRACT_EQUATIONS == "extract_equations"

    def test_analyze_frames_has_equation_detection_fields(self):
        schema = RESULT_SCHEMAS[TaskType.ANALYZE_FRAMES]
        frame_desc = schema["analysis"]["frame_descriptions"][0]
        assert "contains_equation" in frame_desc
        assert "equation_topic" in frame_desc

    def test_extract_equations_schema_exists(self):
        schema = RESULT_SCHEMAS[TaskType.EXTRACT_EQUATIONS]
        assert "equations" in schema
        eq = schema["equations"][0]
        assert "latex" in eq
        assert "name" in eq
        assert "variables" in eq

    def test_extract_equations_has_prompt(self):
        schema = RESULT_SCHEMAS[TaskType.EXTRACT_EQUATIONS]
        assert "_prompt" in schema
        assert "LaTeX" in schema["_prompt"] or "latex" in schema["_prompt"].lower()


def _submit_and_collect(queue, store, task_id, job_id, result):
    before_ids = {t.id for t in store.load_tasks(job_id)}
    queue.submit_result(task_id, job_id, result=result)
    after = store.load_tasks(job_id)
    return [t for t in after if t.id not in before_ids]


class TestEquationSpawning:
    def _setup(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        scheduler = Scheduler(queue, store)
        queue.set_scheduler(scheduler)
        return store, job, queue, scheduler

    def test_equation_flagged_spawns_extract(self, tmp_path):
        store, job, queue, scheduler = self._setup(tmp_path)
        t = queue.create_task(
            job.id, TaskType.ANALYZE_FRAMES, section_index=2,
            context={"frame_paths": ["/f0.png", "/f1.png"], "transcript": "the SPH equation"},
        )
        queue.claim(t.id, job.id)
        new = _submit_and_collect(queue, store, t.id, job.id, result={
            "analysis": {
                "section_topic": "SPH Math",
                "frame_descriptions": [
                    {"description": "Viewport", "contains_node_graph": False,
                     "contains_code_block": False, "contains_equation": False},
                    {"description": "SPH formula", "contains_node_graph": False,
                     "contains_code_block": False, "contains_equation": True,
                     "equation_topic": "SPH interpolation"},
                ],
                "techniques_observed": ["SPH"],
            }
        })
        eq_tasks = [t for t in new if t.type == TaskType.EXTRACT_EQUATIONS]
        assert len(eq_tasks) == 1
        assert eq_tasks[0].context["flagged_frames"][0]["equation_topic"] == "SPH interpolation"

    def test_no_equations_no_spawn(self, tmp_path):
        store, job, queue, scheduler = self._setup(tmp_path)
        t = queue.create_task(
            job.id, TaskType.ANALYZE_FRAMES, section_index=0,
            context={"frame_paths": ["/f0.png"], "transcript": "talking"},
        )
        queue.claim(t.id, job.id)
        new = _submit_and_collect(queue, store, t.id, job.id, result={
            "analysis": {
                "section_topic": "Intro",
                "frame_descriptions": [
                    {"description": "Face", "contains_node_graph": False,
                     "contains_code_block": False, "contains_equation": False},
                ],
                "techniques_observed": [],
            }
        })
        eq_tasks = [t for t in new if t.type == TaskType.EXTRACT_EQUATIONS]
        assert len(eq_tasks) == 0


class TestEquationExport:
    def test_knowledge_doc_renders_equations(self, tmp_path):
        from tests.test_documents import _make_rich_context
        from visulize.export.documents import compile_knowledge_doc

        context = _make_rich_context()
        context["equations"] = {
            2: {
                "equations": [
                    {
                        "latex": "A(\\mathbf{x}) = \\sum_i A_i \\frac{m}{\\rho_i} W",
                        "name": "SPH Interpolation",
                        "description": "Kernel-weighted property interpolation",
                        "variables": {"A_i": "property at particle i", "m": "mass"},
                        "frame_index": 0,
                        "complete": True,
                    }
                ],
                "summary": "Core SPH math",
            }
        }
        path = compile_knowledge_doc(context, tmp_path / "output")
        text = path.read_text()
        assert "## Mathematical Formulas" in text
        assert "$$" in text
        assert "\\sum_i" in text
        assert "SPH Interpolation" in text

    def test_knowledge_doc_no_equations_section_when_empty(self, tmp_path):
        from tests.test_documents import _make_rich_context
        from visulize.export.documents import compile_knowledge_doc

        context = _make_rich_context()
        path = compile_knowledge_doc(context, tmp_path / "output")
        text = path.read_text()
        assert "## Mathematical Formulas" not in text

    def test_no_equations_section_when_every_result_is_empty(self, tmp_path):
        """Sections whose extraction found no math must not leave an empty header behind."""
        from tests.test_documents import _make_rich_context
        from visulize.export.documents import compile_knowledge_doc, compile_skill_doc

        context = _make_rich_context()
        context["equations"] = {
            0: {"equations": [], "summary": "No mathematics in this section"},
            1: {"equations": [{"name": "blank", "latex": ""}]},
        }
        knowledge = compile_knowledge_doc(context, tmp_path / "output").read_text()
        skill = compile_skill_doc(context, tmp_path / "output").read_text()
        assert "## Mathematical Formulas" not in knowledge
        assert "for mathematical formulas" not in skill

    def test_normalize_equations(self):
        from visulize.export.documents import _normalize_equations

        result = _normalize_equations({
            "equations": [{"latex": "x=1", "name": "Test", "variables": {}}],
        })
        assert len(result["equations"]) == 1

        result = _normalize_equations({})
        assert result["equations"] == []
