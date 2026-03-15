"""Tests for export format options (compact, JSON, dispatcher)."""

from visulize.export.documents import (
    compile_compact_doc,
    compile_json_export,
    compile_documents,
    compile_knowledge_doc,
)


def _make_minimal_context(**overrides):
    """Build a minimal COMPILE_DOCUMENTS context for testing."""
    ctx = {
        "video_meta": {
            "title": "Anime Grass Tutorial",
            "url": "https://example.com/v123",
            "duration": 1108,
        },
        "summary": {
            "compiled_summary": "A 5-step pipeline for anime grass in Blender.",
        },
        "abstract": {
            "core_principles": [
                {
                    "name": "Vertex Attribute-Driven Placement",
                    "description": "Use painted vertex colors as density masks.",
                    "evidence": [
                        {"section_index": 0, "technique": "Color Attribute painted"},
                    ],
                    "generalized_applications": ["Scattered object systems"],
                },
            ],
            "design_patterns": [
                {
                    "name": "Mask Inheritance",
                    "description": "Instances inherit vertex attrs from host.",
                    "example": "Grass inherits color mask from ground plane.",
                },
            ],
            "optimization_strategies": [
                {
                    "name": "Distance-Based Density LOD",
                    "description": "Gradient reduces density with camera distance.",
                    "tradeoff": "Popping at LOD boundaries.",
                },
            ],
        },
        "skill": {
            "skill_name": "Anime Grass Setup",
            "skill_category": "3D Art / Stylized Environment",
            "difficulty": "intermediate",
            "software": ["Blender 3.x+", "Eevee"],
            "prerequisites": ["Basic Blender nav"],
            "skill_tree": {
                "core_skills": [
                    {
                        "id": "S1",
                        "name": "Surface & Vertex Mask",
                        "description": "Create subdivided plane with vertex color mask.",
                        "techniques": ["Subdivide mesh", "Paint B&W Color Attribute"],
                        "section_refs": [0],
                    },
                ],
                "optimization_skills": [],
            },
        },
        "sections": [
            {
                "section_index": 0,
                "keyframe_paths": ["/data/job/sections/000/keyframes/f0.png"],
                "analysis": {
                    "frame_descriptions": [
                        {"frame": "f0.png", "description": "Anime grass field."}
                    ],
                    "techniques_observed": ["Cel-shaded rendering", "Vertex color masking"],
                },
                "summary": {
                    "summary": "Introduction to anime grass workflow.",
                    "key_points": ["5-step pipeline"],
                    "timestamp_range": [0, 180],
                },
                "annotations": {
                    "section_title": "Introduction & Overview",
                    "key_techniques": ["Cel shading", "Vertex masking"],
                },
            },
        ],
    }
    ctx.update(overrides)
    return ctx


class TestCompileCompactDoc:
    def test_returns_shorter_than_full(self, tmp_path):
        context = _make_minimal_context()
        compact = compile_compact_doc(context)
        full_path = compile_knowledge_doc(context, tmp_path / "output")
        full_text = full_path.read_text()
        assert len(compact) < len(full_text)

    def test_includes_title(self):
        context = _make_minimal_context()
        compact = compile_compact_doc(context)
        assert "Anime Grass Tutorial" in compact

    def test_includes_principles(self):
        context = _make_minimal_context()
        compact = compile_compact_doc(context)
        assert "Core Principles" in compact
        assert "Vertex Attribute-Driven Placement" in compact

    def test_includes_section_titles_and_techniques(self):
        context = _make_minimal_context()
        compact = compile_compact_doc(context)
        assert "Introduction & Overview" in compact
        assert "Cel-shaded rendering" in compact

    def test_skips_frame_descriptions(self):
        context = _make_minimal_context()
        compact = compile_compact_doc(context)
        assert "Anime grass field." not in compact

    def test_includes_design_patterns(self):
        context = _make_minimal_context()
        compact = compile_compact_doc(context)
        assert "Design Patterns" in compact
        assert "Mask Inheritance" in compact

    def test_includes_optimization_strategies(self):
        context = _make_minimal_context()
        compact = compile_compact_doc(context)
        assert "Optimization Strategies" in compact
        assert "Distance-Based Density LOD" in compact


class TestCompileJsonExport:
    def test_returns_dict(self):
        context = _make_minimal_context()
        result = compile_json_export(context)
        assert isinstance(result, dict)

    def test_has_expected_keys(self):
        context = _make_minimal_context()
        result = compile_json_export(context)
        assert "title" in result
        assert "url" in result
        assert "summary" in result
        assert "core_principles" in result
        assert "design_patterns" in result
        assert "optimization_strategies" in result
        assert "skill" in result
        assert "sections" in result

    def test_section_structure(self):
        context = _make_minimal_context()
        result = compile_json_export(context)
        assert len(result["sections"]) == 1
        sec = result["sections"][0]
        assert sec["section_index"] == 0
        assert sec["title"] == "Introduction & Overview"
        assert "Cel-shaded rendering" in sec["techniques"]
        assert sec["timestamp_range"] == [0, 180]

    def test_skill_info(self):
        context = _make_minimal_context()
        result = compile_json_export(context)
        assert result["skill"]["name"] == "Anime Grass Setup"
        assert result["skill"]["difficulty"] == "intermediate"

    def test_includes_operations_when_present(self):
        context = _make_minimal_context()
        context["operations"] = {"sequences": [{"name": "test"}]}
        result = compile_json_export(context)
        assert "operations" in result
        assert result["operations"]["sequences"][0]["name"] == "test"

    def test_no_operations_when_absent(self):
        context = _make_minimal_context()
        result = compile_json_export(context)
        assert "operations" not in result


class TestCompileDocumentsDispatcher:
    def test_full_format(self):
        context = _make_minimal_context()
        result = compile_documents(context, export_format="full")
        assert "knowledge_md" in result
        assert "skill_md" in result

    def test_compact_format(self):
        context = _make_minimal_context()
        result = compile_documents(context, export_format="compact")
        assert "knowledge_md" in result
        assert isinstance(result["knowledge_md"], str)
        assert "Anime Grass Tutorial" in result["knowledge_md"]

    def test_json_format(self):
        context = _make_minimal_context()
        result = compile_documents(context, export_format="json")
        assert "structured_data" in result
        assert isinstance(result["structured_data"], dict)
        assert result["structured_data"]["title"] == "Anime Grass Tutorial"

    def test_default_is_full(self):
        context = _make_minimal_context()
        result = compile_documents(context)
        assert "knowledge_md" in result
        assert "skill_md" in result
