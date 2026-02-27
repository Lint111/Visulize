"""Tests for result schemas."""

from visulize.work.models import TaskType
from visulize.work.schemas import RESULT_SCHEMAS


def test_analyze_node_graph_prompt_uses_br_not_newline():
    """Mermaid labels must use <br/> not \\n for line breaks."""
    schema = RESULT_SCHEMAS[TaskType.ANALYZE_NODE_GRAPH]
    prompt = schema["_prompt"]
    assert "\\n" not in prompt, "Prompt teaches \\n but mermaid requires <br/>"
    assert "<br/>" in prompt, "Prompt must teach <br/> for mermaid line breaks"
