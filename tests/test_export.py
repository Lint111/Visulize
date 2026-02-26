"""Tests for export modules."""

from pathlib import Path
from visulize.export.summary import compile_summary
from visulize.export.instructions import compile_instructions
from visulize.export.skill import compile_skill


class TestCompileSummary:
    def test_produces_markdown(self, tmp_path):
        sections = [
            {"section_index": 0, "analysis": {"description": "Shows inspector"}, "summary": {"text": "Intro to shaders"}},
            {"section_index": 1, "analysis": {"description": "Tweaks smoothness"}, "summary": {"text": "Adjusting material"}},
        ]
        video_meta = {"title": "Unity Shader Tutorial", "url": "https://youtube.com/watch?v=abc"}
        output = tmp_path / "summary.md"
        compile_summary(sections, video_meta, output)
        content = output.read_text()
        assert "Unity Shader Tutorial" in content
        assert "inspector" in content.lower()


class TestCompileInstructions:
    def test_produces_numbered_steps(self, tmp_path):
        sections = [
            {"section_index": 0, "analysis": {"description": "Open material inspector"}, "summary": {"text": "First open the material"}},
            {"section_index": 1, "analysis": {"description": "Set smoothness to 0.7"}, "summary": {"text": "Then adjust smoothness"}},
        ]
        output = tmp_path / "instructions.md"
        compile_instructions(sections, {}, output)
        content = output.read_text()
        assert "Step 1" in content


class TestCompileSkill:
    def test_produces_skill_format(self, tmp_path):
        video_meta = {"title": "Ghibli Shader Look", "url": "https://youtube.com/watch?v=abc"}
        summary_text = "This video shows how to create a Ghibli-style shader."
        sections = [{"section_index": 0, "analysis": {"description": "Setup URP"}, "summary": {"text": "Setting up URP"}}]
        output = tmp_path / "skill.md"
        compile_skill(sections, video_meta, summary_text, output)
        content = output.read_text()
        assert "---" in content
        assert "name:" in content
        assert "Ghibli" in content
