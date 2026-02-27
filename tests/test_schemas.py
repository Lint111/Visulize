"""Tests for result schemas."""

from visulize.work.models import TaskType
from visulize.work.schemas import RESULT_SCHEMAS


def test_analyze_node_graph_prompt_uses_br_not_newline():
    """Mermaid labels must use <br/> not \\n for line breaks."""
    schema = RESULT_SCHEMAS[TaskType.ANALYZE_NODE_GRAPH]
    prompt = schema["_prompt"]
    assert "\\n" not in prompt, "Prompt teaches \\n but mermaid requires <br/>"
    assert "<br/>" in prompt, "Prompt must teach <br/> for mermaid line breaks"


def test_analyze_frames_schema_has_selected_frames():
    schema = RESULT_SCHEMAS[TaskType.ANALYZE_FRAMES]
    analysis = schema["analysis"]
    assert "selected_frames" in analysis
    assert isinstance(analysis["selected_frames"], list)
    entry = analysis["selected_frames"][0]
    assert "frame_index" in entry
    assert "keep" in entry
    assert "reason" in entry


def test_analyze_frames_prompt_mentions_frame_selection():
    prompt = RESULT_SCHEMAS[TaskType.ANALYZE_FRAMES]["_prompt"]
    assert "selected_frames" in prompt.lower() or "frame selection" in prompt.lower()
