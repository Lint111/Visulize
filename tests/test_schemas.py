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


def test_analyze_frames_prompt_instructs_annotations():
    """Annotations are produced by analyze_frames (not annotate_section)."""
    prompt = RESULT_SCHEMAS[TaskType.ANALYZE_FRAMES]["_prompt"]
    assert "annotation" in prompt.lower()
    assert "frame_index" in prompt.lower()
    assert "normalized" in prompt.lower()


def test_validate_result_catches_empty():
    from visulize.work.schemas import validate_result

    errors = validate_result(TaskType.REFINE_SCENES, {})
    assert len(errors) > 0
    assert any("empty" in e.lower() for e in errors)


def test_validate_result_catches_empty_list():
    from visulize.work.schemas import validate_result

    errors = validate_result(TaskType.REFINE_SCENES, {"sections": []})
    assert len(errors) > 0


def test_validate_result_passes_valid():
    from visulize.work.schemas import validate_result

    errors = validate_result(TaskType.COMPILE_SUMMARY, {"compiled_summary": "Test summary"})
    assert len(errors) == 0


def test_analyze_variant_schema_has_importance():
    from visulize.work.schemas import RESULT_SCHEMAS
    from visulize.work.models import TaskType
    schema = RESULT_SCHEMAS[TaskType.ANALYZE_VARIANT]
    assert "importance" in schema, "analyze_variant schema must include importance field"
    assert "importance_rationale" in schema, "analyze_variant schema must include importance_rationale"


def test_analyze_variant_prompt_mentions_importance_scoring():
    from visulize.work.schemas import RESULT_SCHEMAS
    from visulize.work.models import TaskType
    schema = RESULT_SCHEMAS[TaskType.ANALYZE_VARIANT]
    prompt = schema["_prompt"]
    assert "importance" in prompt.lower(), "prompt must instruct agent on importance scoring"
    assert "1" in prompt and "5" in prompt, "prompt must define 1-5 scale"
