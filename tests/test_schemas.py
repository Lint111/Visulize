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


def test_annotate_section_prompt_enforces_box_size():
    from visulize.work.schemas import RESULT_SCHEMAS
    from visulize.work.models import TaskType
    prompt = RESULT_SCHEMAS[TaskType.ANNOTATE_SECTION]["_prompt"]
    assert "40%" in prompt or "0.4" in prompt, "prompt must limit annotation box size"


def test_annotate_section_prompt_requires_color_coding():
    from visulize.work.schemas import RESULT_SCHEMAS
    from visulize.work.models import TaskType
    prompt = RESULT_SCHEMAS[TaskType.ANNOTATE_SECTION]["_prompt"]
    assert "cyan" in prompt.lower(), "prompt must specify color coding for tools"
    assert "yellow" in prompt.lower(), "prompt must specify color coding for parameters"


def test_generate_variants_prompt_requires_callouts_for_important():
    from visulize.work.schemas import RESULT_SCHEMAS
    from visulize.work.models import TaskType
    prompt = RESULT_SCHEMAS[TaskType.GENERATE_VARIANTS]["_prompt"]
    assert "callout" in prompt.lower() or "numbered" in prompt.lower(), \
        "prompt must require callout variants for important frames"


def test_analyze_variant_schema_has_headline():
    """analyze_variant result schema includes headline field."""
    schema = RESULT_SCHEMAS[TaskType.ANALYZE_VARIANT]
    assert "headline" in schema, "headline field missing from analyze_variant schema"


def test_annotate_section_schema_has_transition():
    """annotate_section result schema includes transition_from_previous field."""
    schema = RESULT_SCHEMAS[TaskType.ANNOTATE_SECTION]
    assert "transition_from_previous" in schema


def test_derive_shader_math_schema():
    from visulize.work.schemas import get_schema
    schema = get_schema(TaskType.DERIVE_SHADER_MATH)
    assert schema is not None
    assert "_prompt" in schema
    assert "hlsl" in schema
    assert "functions" in schema
    assert "math" in schema
    assert "section_index" in schema
    assert "HLSL" in schema["_prompt"]
    assert "LaTeX" in schema["_prompt"]


def test_search_sources_schema_exists():
    schema = RESULT_SCHEMAS[TaskType.SEARCH_SOURCES]
    assert "candidates" in schema
    assert "_prompt" in schema


def test_triage_sources_schema_exists():
    schema = RESULT_SCHEMAS[TaskType.TRIAGE_SOURCES]
    assert "prioritized" in schema
    assert "deferred" in schema
    assert "_prompt" in schema
