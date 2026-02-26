"""Tests for document compilation."""

from pathlib import Path
from unittest.mock import patch

from visulize.export.documents import (
    compile_knowledge_doc,
    compile_skill_doc,
    _render_annotated_frames,
)


class TestCompileKnowledgeDoc:
    def test_basic(self, tmp_path):
        context = {
            "video_meta": {"title": "Test Video", "url": "https://example.com"},
            "summary": {"compiled_summary": "Overview text"},
            "abstract": {
                "techniques": [
                    {"name": "Scatter", "description": "Distributes instances"}
                ]
            },
            "skill": {},
            "sections": [
                {
                    "section_index": 0,
                    "keyframe_paths": ["/f0.png"],
                    "analysis": {"description": "Shows node graph"},
                    "summary": {"text": "Section about nodes"},
                    "annotations": {},
                },
            ],
        }
        path = compile_knowledge_doc(context, tmp_path / "output")
        assert path.exists()
        text = path.read_text()
        assert "Test Video" in text
        assert "Overview text" in text
        assert "Scatter" in text
        assert "Section 0" in text

    def test_empty_context(self, tmp_path):
        context = {}
        path = compile_knowledge_doc(context, tmp_path / "output")
        assert path.exists()
        text = path.read_text()
        assert "Knowledge Document" in text
        assert "No summary available." in text

    def test_techniques_with_parameters(self, tmp_path):
        context = {
            "video_meta": {"title": "Param Test"},
            "abstract": {
                "techniques": [
                    {
                        "name": "Noise",
                        "description": "Procedural noise",
                        "parameters": {"scale": 0.5, "octaves": 4},
                    }
                ]
            },
            "summary": {},
            "sections": [],
        }
        path = compile_knowledge_doc(context, tmp_path / "output")
        text = path.read_text()
        assert "`scale`" in text
        assert "`octaves`" in text

    def test_multiple_sections(self, tmp_path):
        context = {
            "video_meta": {"title": "Multi"},
            "summary": {"compiled_summary": "Multi section test"},
            "abstract": {"techniques": []},
            "sections": [
                {
                    "section_index": 0,
                    "keyframe_paths": [],
                    "analysis": {"description": "First section"},
                    "summary": {"text": "Summary 0"},
                },
                {
                    "section_index": 1,
                    "keyframe_paths": [],
                    "analysis": {"description": "Second section"},
                    "summary": {"text": "Summary 1"},
                },
            ],
        }
        path = compile_knowledge_doc(context, tmp_path / "output")
        text = path.read_text()
        assert "Section 0" in text
        assert "Section 1" in text
        assert "Summary 0" in text
        assert "Summary 1" in text

    def test_frame_references(self, tmp_path):
        context = {
            "video_meta": {"title": "Frames"},
            "summary": {},
            "abstract": {},
            "sections": [
                {
                    "section_index": 0,
                    "keyframe_paths": ["/fake/f0.png", "/fake/f1.png"],
                    "analysis": {},
                    "summary": {},
                },
            ],
        }
        path = compile_knowledge_doc(context, tmp_path / "output")
        text = path.read_text()
        assert "![S0:F0]" in text
        assert "![S0:F1]" in text


class TestCompileSkillDoc:
    def test_basic(self, tmp_path):
        context = {
            "video_meta": {"title": "Test Tutorial", "url": "https://example.com"},
            "summary": {"compiled_summary": "Summary text"},
            "abstract": {
                "techniques": [{"name": "Scatter", "description": "Distributes"}]
            },
            "skill": {
                "skill_name": "Grass Setup",
                "steps": ["Create plane", "Add scatter"],
            },
            "sections": [
                {
                    "section_index": 0,
                    "keyframe_paths": ["/f0.png"],
                    "analysis": {},
                    "summary": {},
                    "annotations": {},
                },
            ],
        }
        path = compile_skill_doc(context, tmp_path / "output")
        assert path.exists()
        text = path.read_text()
        assert "Grass Setup" in text
        assert "Create plane" in text
        assert "Scatter" in text
        assert "[S0:F0]" in text

    def test_empty_context(self, tmp_path):
        context = {}
        path = compile_skill_doc(context, tmp_path / "output")
        assert path.exists()
        text = path.read_text()
        assert "Extracted Skill" in text
        assert "No summary available." in text
        assert "No steps extracted." in text

    def test_yaml_frontmatter(self, tmp_path):
        context = {
            "video_meta": {"title": "My Tutorial"},
            "skill": {"skill_name": "Foliage Workflow"},
            "summary": {},
            "abstract": {},
            "sections": [],
        }
        path = compile_skill_doc(context, tmp_path / "output")
        text = path.read_text()
        assert text.startswith("---")
        assert "name: foliage-workflow" in text
        assert "description: Foliage Workflow" in text

    def test_numbered_steps(self, tmp_path):
        context = {
            "video_meta": {"title": "Steps Test"},
            "skill": {
                "skill_name": "Test",
                "steps": ["Step A", "Step B", "Step C"],
            },
            "summary": {},
            "abstract": {},
            "sections": [],
        }
        path = compile_skill_doc(context, tmp_path / "output")
        text = path.read_text()
        assert "1. Step A" in text
        assert "2. Step B" in text
        assert "3. Step C" in text

    def test_source_url(self, tmp_path):
        context = {
            "video_meta": {"title": "URL Test", "url": "https://youtube.com/v123"},
            "skill": {},
            "summary": {},
            "abstract": {},
            "sections": [],
        }
        path = compile_skill_doc(context, tmp_path / "output")
        text = path.read_text()
        assert "https://youtube.com/v123" in text

    def test_evidence_references_multiple_frames(self, tmp_path):
        context = {
            "video_meta": {"title": "Evidence"},
            "skill": {"skill_name": "Ev Test"},
            "summary": {},
            "abstract": {},
            "sections": [
                {
                    "section_index": 0,
                    "keyframe_paths": ["/a.png", "/b.png"],
                    "analysis": {},
                    "summary": {},
                },
                {
                    "section_index": 1,
                    "keyframe_paths": ["/c.png"],
                    "analysis": {},
                    "summary": {},
                },
            ],
        }
        path = compile_skill_doc(context, tmp_path / "output")
        text = path.read_text()
        assert "[S0:F0]" in text
        assert "[S0:F1]" in text
        assert "[S1:F0]" in text


class TestRenderAnnotatedFrames:
    def test_empty_sections(self, tmp_path):
        result = _render_annotated_frames([], tmp_path / "out")
        assert result == {}

    def test_missing_image_falls_back(self, tmp_path):
        sections = [
            {
                "section_index": 0,
                "keyframe_paths": ["/nonexistent/f0.png"],
                "analysis": {"annotations": [{"type": "box", "x": 0, "y": 0}]},
            }
        ]
        result = _render_annotated_frames(sections, tmp_path / "out")
        assert result["S0"] == ["/nonexistent/f0.png"]

    def test_empty_annotations_falls_back(self, tmp_path):
        sections = [
            {
                "section_index": 0,
                "keyframe_paths": ["/some/frame.png"],
                "analysis": {"annotations": []},
            }
        ]
        result = _render_annotated_frames(sections, tmp_path / "out")
        assert result["S0"] == ["/some/frame.png"]

    def test_no_keyframes(self, tmp_path):
        sections = [
            {
                "section_index": 0,
                "keyframe_paths": [],
                "analysis": {"annotations": [{"type": "box"}]},
            }
        ]
        result = _render_annotated_frames(sections, tmp_path / "out")
        assert result["S0"] == []

    def test_creates_annotated_dir(self, tmp_path):
        sections = [
            {
                "section_index": 0,
                "keyframe_paths": ["/nonexistent.png"],
                "analysis": {},
            }
        ]
        out_dir = tmp_path / "out"
        _render_annotated_frames(sections, out_dir)
        assert (out_dir / "annotated").is_dir()
