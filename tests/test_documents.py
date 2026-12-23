"""Tests for document compilation."""

import os
from pathlib import Path
from unittest.mock import patch

from visulize.export.documents import (
    compile_knowledge_doc,
    compile_skill_doc,
    _render_annotated_frames,
    _strip_markdown_headers,
    _merge_techniques,
    _fuzzy_dedup_techniques,
    _is_nontechnical_section,
    _normalize_node_graph,
    _strip_step_prefix,
    _extract_first_paragraph,
    _relative_path,
    _resolve_frame_path,
    _build_index_to_title,
    _normalize_compiled_summary,
    _normalize_skill,
    _normalize_abstract,
    _unwrap_summary,
    _timestamp_label,
    _get_summary_text,
    _strip_trailing_timestamp,
    _compute_section_quality,
    _heading_slug,
    _append_variant_evidence,
)


def _make_rich_context(**overrides):
    """Build a realistic COMPILE_DOCUMENTS context with all cascade data."""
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
                    "id": "P1",
                    "name": "Vertex Attribute-Driven Placement",
                    "description": "Use painted vertex colors as density masks.",
                    "evidence": [
                        {"section_index": 0, "technique": "Color Attribute painted"},
                        {"section_index": 1, "technique": "Named Attribute reads mask"},
                    ],
                    "generalized_applications": [
                        "Scattered object systems",
                        "Terrain texture blending",
                    ],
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
            "prerequisites": ["Basic Blender nav", "Geometry Nodes familiarity"],
            "skill_tree": {
                "core_skills": [
                    {
                        "id": "S1",
                        "name": "Surface & Vertex Mask",
                        "description": "Create subdivided plane with vertex color mask.",
                        "techniques": [
                            "Subdivide mesh",
                            "Paint B&W Color Attribute",
                        ],
                        "section_refs": [0, 1],
                    },
                    {
                        "id": "S2",
                        "name": "GN Grass Scattering",
                        "description": "Distribute grass instances via Geometry Nodes.",
                        "techniques": [
                            "Distribute Points on Faces",
                            "Instance on Points",
                        ],
                        "section_refs": [1, 2],
                    },
                ],
                "optimization_skills": [
                    {
                        "id": "O1",
                        "name": "Performance Optimization",
                        "description": "Maintain quality at lower cost.",
                        "techniques": ["Gradient density falloff", "Billboard grass"],
                    },
                ],
            },
            "transferable_concepts": [
                "Vertex color masking for procedural placement",
                "Shader to RGB cel-shading pipeline",
            ],
        },
        "sections": [
            {
                "section_index": 0,
                "keyframe_paths": ["/data/job/sections/000/keyframes/f0.png"],
                "analysis": {
                    "frame_descriptions": [
                        {
                            "frame": "f0.png",
                            "description": "Anime grass field with dirt path.",
                        }
                    ],
                    "techniques_observed": [
                        "Cel-shaded rendering",
                        "Vertex color masking",
                    ],
                },
                "summary": {
                    "summary": "Introduction to anime grass workflow.",
                    "key_points": [
                        "5-step pipeline",
                        "UE-inspired painting",
                    ],
                    "timestamp_range": [0, 180],
                },
                "annotations": {
                    "section_title": "Introduction & Overview",
                    "key_techniques": ["Cel shading", "Vertex masking"],
                },
            },
            {
                "section_index": 1,
                "keyframe_paths": [
                    "/data/job/sections/001/keyframes/f1.png",
                    "/data/job/sections/001/keyframes/f2.png",
                ],
                "analysis": {
                    "frame_descriptions": [
                        {
                            "frame": "f1.png",
                            "description": "Subdivided plane with vertex paint.",
                        }
                    ],
                    "techniques_observed": ["Vertex color painting"],
                },
                "summary": {
                    "summary": "Step 1: Create ground plane with subdivision surface modifier.",
                    "key_points": [
                        "Create subdivided plane",
                        "Paint B&W mask",
                    ],
                    "timestamp_range": [180, 310],
                },
                "annotations": {
                    "section_title": "Step 1: Surface & Vertex Mask",
                    "key_techniques": ["Vertex painting", "Subdivision"],
                },
            },
        ],
    }
    ctx.update(overrides)
    return ctx


class TestHelpers:
    def test_strip_step_prefix(self):
        assert _strip_step_prefix("Step 1: Create plane") == "Create plane"
        assert _strip_step_prefix("Step 4a: Cel shader") == "Cel shader"
        assert _strip_step_prefix("Introduction text") == "Introduction text"

    def test_extract_first_paragraph(self):
        text = "**Title**\n\nFirst real sentence here.\n\nSecond paragraph."
        assert _extract_first_paragraph(text) == "First real sentence here."

    def test_extract_first_paragraph_no_headers(self):
        text = "Just a plain sentence.\n\nAnother paragraph."
        assert _extract_first_paragraph(text) == "Just a plain sentence."

    def test_merge_techniques_deduplicates(self):
        section = {
            "analysis": {
                "techniques_observed": ["Cel shading", "Vertex masking"],
            },
            "annotations": {
                "key_techniques": ["Cel Shading", "UE-inspired painting"],
            },
        }
        merged = _merge_techniques(section)
        assert len(merged) == 3
        lower = [t.lower() for t in merged]
        assert "cel shading" in lower
        assert "vertex masking" in lower
        assert "ue-inspired painting" in lower

    def test_relative_path(self, tmp_path):
        out = tmp_path / "output"
        out.mkdir()
        # Absolute path within same parent → ../sections/f.png
        assert _relative_path(str(tmp_path / "sections" / "f.png"), out) == "../sections/f.png"

    def test_relative_path_reroots_renamed_dir(self, tmp_path):
        """Paths from an old (pre-rename) job dir get re-rooted via /sections/ marker."""
        out = tmp_path / "new-name" / "output"
        out.mkdir(parents=True)
        old_path = "/data/old-id/sections/001/keyframes/f0.png"
        result = _relative_path(old_path, out)
        assert result == "../sections/001/keyframes/f0.png"

    def test_resolve_frame_path_already_relative(self, tmp_path):
        job_dir = tmp_path / "job"
        result = _resolve_frame_path("sections/000/keyframes/f.png", job_dir)
        assert result == str(job_dir / "sections/000/keyframes/f.png")

    def test_resolve_frame_path_absolute_stale(self, tmp_path):
        job_dir = tmp_path / "c0b-my-job"
        old_abs = "/data/c0b/sections/001/keyframes/f0.png"
        result = _resolve_frame_path(old_abs, job_dir)
        assert result == str(job_dir / "sections/001/keyframes/f0.png")

    def test_build_index_to_title(self):
        sections = [
            {"section_index": 0, "annotations": {"section_title": "Intro"}},
            {"section_index": 1, "annotations": {"section_title": "Step 1"}},
        ]
        mapping = _build_index_to_title(sections)
        assert mapping[0] == "Intro"
        assert mapping[1] == "Step 1"

    def test_strip_markdown_headers(self):
        text = "# Title\n\nSome text\n\n## Subtitle"
        result = _strip_markdown_headers(text)
        assert "# " not in result
        assert "**Title**" in result
        assert "**Subtitle**" in result


class TestNormalizeSummary:
    def test_expected_schema(self):
        assert _normalize_compiled_summary({"compiled_summary": "hello"}) == "hello"

    def test_nested_overview(self):
        """Agent returned {summary: {overview: ...}} instead of {compiled_summary: ...}."""
        result = _normalize_compiled_summary({
            "summary": {"title": "Test", "overview": "The overview text"}
        })
        assert result == "The overview text"

    def test_nested_text(self):
        result = _normalize_compiled_summary({"summary": {"text": "Some text"}})
        assert result == "Some text"

    def test_direct_string(self):
        result = _normalize_compiled_summary({"summary": "Direct string"})
        assert result == "Direct string"

    def test_documents_tutorial_guide(self):
        result = _normalize_compiled_summary({
            "documents": {"tutorial_guide": {"overview": "Guide overview"}}
        })
        assert result == "Guide overview"

    def test_empty(self):
        assert _normalize_compiled_summary({}) == ""
        assert _normalize_compiled_summary(None) == ""


class TestNormalizeSkill:
    def test_expected_schema(self):
        skill = {"skill_name": "Test", "skill_tree": {"core_skills": []}}
        assert _normalize_skill(skill) == skill

    def test_flat_skills_list(self):
        """Agent returned {skills: [...]} instead of {skill_name, skill_tree}."""
        result = _normalize_skill({
            "skills": [
                {
                    "name": "Shader Setup",
                    "description": "Create shaders",
                    "difficulty": "intermediate",
                    "prerequisites": ["Blender basics"],
                    "steps": ["Open Blender", "Add node"],
                    "techniques": ["Node wrangler"],
                    "tips": ["Use shortcuts"],
                },
                {
                    "name": "Lighting",
                    "description": "Set up lights",
                    "steps": ["Add sun"],
                    "techniques": ["HDRI"],
                    "tips": ["Check viewport"],
                },
            ]
        })
        assert result["skill_name"] == "Shader Setup"
        assert result["difficulty"] == "intermediate"
        assert result["prerequisites"] == ["Blender basics"]
        assert len(result["skill_tree"]["core_skills"]) == 2
        assert result["skill_tree"]["core_skills"][0]["name"] == "Shader Setup"
        assert result["skill_tree"]["core_skills"][0]["techniques"] == ["Node wrangler"]
        assert len(result["steps"]) == 3  # Combined
        assert len(result["transferable_concepts"]) == 2  # Combined tips

    def test_empty(self):
        assert _normalize_skill({}) == {}
        assert _normalize_skill(None) == {}

    def test_core_techniques_format(self):
        """compile_documents skill_reference uses core_techniques, not skill_tree."""
        result = _normalize_skill({
            "skill_name": "Anime-Style Grass Creation",
            "category": "3D Art",
            "difficulty": "intermediate",
            "core_techniques": [
                {
                    "name": "Vertex Mask Painting",
                    "steps": ["Create Color Attribute", "Paint mask"],
                },
                {
                    "name": "Geometry Nodes Scattering",
                    "steps": ["Distribute Points", "Instance on Points"],
                },
            ],
            "optimization_techniques": ["Gradient map density", "Billboard grass"],
        })
        assert result["skill_name"] == "Anime-Style Grass Creation"
        assert result["difficulty"] == "intermediate"
        # core_techniques should be converted to skill_tree.core_skills
        tree = result.get("skill_tree", {})
        assert len(tree["core_skills"]) == 2
        assert tree["core_skills"][0]["name"] == "Vertex Mask Painting"
        assert tree["core_skills"][0]["techniques"] == [
            "Create Color Attribute", "Paint mask"
        ]
        assert tree["core_skills"][1]["name"] == "Geometry Nodes Scattering"
        assert tree["core_skills"][1]["techniques"] == [
            "Distribute Points", "Instance on Points"
        ]
        # optimization_techniques should map to skill_tree.optimization_skills
        assert len(tree["optimization_skills"]) == 2
        assert tree["optimization_skills"][0]["name"] == "Gradient map density"
        assert tree["optimization_skills"][1]["name"] == "Billboard grass"

    def test_core_techniques_end_to_end(self, tmp_path):
        """skill.md should render Skill Breakdown (not 'No steps extracted') for core_techniques format."""
        context = {
            "video_meta": {"title": "Grass Tutorial"},
            "summary": {"compiled_summary": "A tutorial on grass."},
            "abstract": {},
            "skill": {
                "skill_name": "Anime-Style Grass Creation",
                "category": "3D Art",
                "difficulty": "intermediate",
                "core_techniques": [
                    {
                        "name": "Vertex Mask Painting",
                        "steps": ["Create Color Attribute", "Paint mask"],
                    },
                    {
                        "name": "Geometry Nodes Scattering",
                        "steps": ["Distribute Points", "Instance on Points"],
                    },
                ],
                "optimization_techniques": ["Gradient map density", "Billboard grass"],
            },
            "sections": [],
        }
        path = compile_skill_doc(context, tmp_path / "output")
        text = path.read_text()
        assert "## Skill Breakdown" in text
        assert "Vertex Mask Painting" in text
        assert "Geometry Nodes Scattering" in text
        assert "Create Color Attribute" in text
        assert "Gradient map density" in text
        assert "No steps extracted." not in text


class TestNormalizeAbstract:
    def test_expected_schema(self):
        abstract = {"core_principles": [{"name": "P1"}], "design_patterns": []}
        assert _normalize_abstract(abstract) == abstract

    def test_flat_knowledge_list(self):
        """Agent returned {knowledge: [...]} instead of {core_principles, ...}."""
        result = _normalize_abstract({
            "knowledge": [
                {
                    "principle": "Composability",
                    "description": "Build from small parts",
                    "applications": ["Game dev", "Web dev"],
                    "source_skills": ["Shader Setup"],
                },
            ]
        })
        assert len(result["core_principles"]) == 1
        p = result["core_principles"][0]
        assert p["name"] == "Composability"
        assert p["description"] == "Build from small parts"
        assert "Game dev" in p["generalized_applications"]
        assert result["design_patterns"] == []
        assert result["optimization_strategies"] == []

    def test_empty(self):
        assert _normalize_abstract({}) == {}
        assert _normalize_abstract(None) == {}


class TestSchemaResilientExport:
    """End-to-end tests with agent-style results (non-standard schemas)."""

    def test_knowledge_with_agent_schemas(self, tmp_path):
        """Simulate actual agent output from the stress test."""
        context = {
            "video_meta": {"title": "Test Video", "url": "https://example.com"},
            "summary": {
                "summary": {
                    "title": "Test Summary",
                    "overview": "This is the agent's overview text.",
                }
            },
            "abstract": {
                "knowledge": [
                    {
                        "principle": "Modularity",
                        "description": "Build modular systems",
                        "applications": ["Software", "Hardware"],
                        "source_skills": ["Design"],
                    }
                ]
            },
            "skill": {
                "skills": [
                    {
                        "name": "Test Skill",
                        "description": "A test",
                        "steps": ["Step 1"],
                        "techniques": ["Tech 1"],
                        "tips": ["Tip 1"],
                    }
                ]
            },
            "sections": [],
        }
        path = compile_knowledge_doc(context, tmp_path / "output")
        text = path.read_text()
        assert "This is the agent's overview text." in text
        assert "## Core Principles" in text
        assert "### Modularity" in text
        assert "Build modular systems" in text
        assert "No summary available." not in text

    def test_skill_with_agent_schemas(self, tmp_path):
        context = {
            "video_meta": {"title": "Test Video"},
            "summary": {"summary": {"overview": "Agent overview."}},
            "abstract": {},
            "skill": {
                "skills": [
                    {
                        "name": "Agent Skill",
                        "description": "From agent",
                        "difficulty": "advanced",
                        "steps": ["Do thing"],
                        "techniques": ["Method A"],
                        "tips": ["Helpful tip"],
                    }
                ]
            },
            "sections": [],
        }
        path = compile_skill_doc(context, tmp_path / "output")
        text = path.read_text()
        assert "Agent overview." in text
        assert "## Skill Breakdown" in text
        assert "Agent Skill" in text
        assert "Method A" in text
        assert "Helpful tip" in text
        assert "No summary available." not in text
        assert "No steps extracted." not in text


class TestCompileKnowledgeDoc:
    def test_has_preamble(self, tmp_path):
        context = _make_rich_context()
        path = compile_knowledge_doc(context, tmp_path / "output")
        text = path.read_text()
        assert "comprehensive reference" in text
        assert "skill.md" in text

    def test_renders_core_principles_with_section_titles(self, tmp_path):
        context = _make_rich_context()
        path = compile_knowledge_doc(context, tmp_path / "output")
        text = path.read_text()
        assert "## Core Principles" in text
        assert "### Vertex Attribute-Driven Placement" in text
        # Evidence should use section titles, not raw indices
        assert "Introduction & Overview: Color Attribute painted" in text
        assert "Step 1: Surface & Vertex Mask: Named Attribute reads mask" in text

    def test_renders_design_patterns(self, tmp_path):
        context = _make_rich_context()
        path = compile_knowledge_doc(context, tmp_path / "output")
        text = path.read_text()
        assert "## Design Patterns" in text
        assert "Grass inherits" in text

    def test_renders_optimization_strategies(self, tmp_path):
        context = _make_rich_context()
        path = compile_knowledge_doc(context, tmp_path / "output")
        text = path.read_text()
        assert "## Optimization Strategies" in text
        assert "Popping at LOD boundaries" in text

    def test_section_titles_and_timestamps(self, tmp_path):
        context = _make_rich_context()
        path = compile_knowledge_doc(context, tmp_path / "output")
        text = path.read_text()
        assert "Introduction & Overview" in text
        assert "Step 1: Surface & Vertex Mask" in text
        assert "0:00" in text

    def test_strips_step_prefix_from_summary(self, tmp_path):
        context = _make_rich_context()
        path = compile_knowledge_doc(context, tmp_path / "output")
        text = path.read_text()
        # Section 1 summary starts with "Step 1:" — should be stripped
        # The section heading already says "Step 1: Surface & Vertex Mask"
        assert "\nCreate ground plane with subdivision" in text

    def test_merged_techniques_no_duplication(self, tmp_path):
        context = _make_rich_context()
        path = compile_knowledge_doc(context, tmp_path / "output")
        text = path.read_text()
        # Should have a single "Techniques:" block, not two separate ones
        assert "**Techniques observed:**" not in text
        assert "**Key techniques:**" not in text
        assert "**Techniques:**" in text

    def test_relative_frame_paths(self, tmp_path):
        context = _make_rich_context()
        path = compile_knowledge_doc(context, tmp_path / "output")
        text = path.read_text()
        # Paths should be relative, not absolute
        assert "](/data/job/" not in text
        assert "../" in text or "sections/" in text

    def test_descriptive_frame_alt_text(self, tmp_path):
        context = _make_rich_context()
        path = compile_knowledge_doc(context, tmp_path / "output")
        text = path.read_text()
        # Alt text should use section title, not opaque "S0:F0"
        assert "![S0:F0]" not in text
        assert "Introduction & Overview - frame 0" in text

    def test_duration(self, tmp_path):
        context = _make_rich_context()
        path = compile_knowledge_doc(context, tmp_path / "output")
        text = path.read_text()
        assert "18:28" in text

    def test_empty_context(self, tmp_path):
        context = {}
        path = compile_knowledge_doc(context, tmp_path / "output")
        assert path.exists()
        text = path.read_text()
        assert "Knowledge Document" in text
        assert "No summary available." in text

    def test_legacy_techniques_key(self, tmp_path):
        context = {
            "video_meta": {"title": "Legacy Test"},
            "abstract": {
                "techniques": [
                    {"name": "Scatter", "description": "Distributes instances"}
                ]
            },
            "summary": {},
            "sections": [],
        }
        path = compile_knowledge_doc(context, tmp_path / "output")
        text = path.read_text()
        assert "Scatter" in text

    def test_legacy_techniques_with_parameters(self, tmp_path):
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

    def test_legacy_section_fields(self, tmp_path):
        context = {
            "video_meta": {"title": "Legacy Sections"},
            "summary": {"compiled_summary": "Overview"},
            "abstract": {},
            "sections": [
                {
                    "section_index": 0,
                    "keyframe_paths": [],
                    "analysis": {"description": "Shows node graph"},
                    "summary": {"text": "Section about nodes"},
                },
            ],
        }
        path = compile_knowledge_doc(context, tmp_path / "output")
        text = path.read_text()
        # Summary text is rendered; visual descriptions are omitted for conciseness
        assert "Section about nodes" in text

    def test_frame_references(self, tmp_path):
        context = {
            "video_meta": {"title": "Frames"},
            "summary": {},
            "abstract": {},
            "sections": [
                {
                    "section_index": 0,
                    "keyframe_paths": ["/fake/f0.png", "/fake/f1.png"],
                    "annotations": {"key_techniques": ["Frame Test Technique"]},
                    "analysis": {},
                    "summary": {},
                },
            ],
        }
        path = compile_knowledge_doc(context, tmp_path / "output")
        text = path.read_text()
        # Should still have frame references (just with relative paths now)
        assert "f0.png" in text
        assert "f1.png" in text


class TestCompileSkillDoc:
    def test_has_preamble(self, tmp_path):
        context = _make_rich_context()
        path = compile_skill_doc(context, tmp_path / "output")
        text = path.read_text()
        assert "actionable skill guide" in text
        assert "knowledge.md" in text

    def test_concise_summary_not_full_copy(self, tmp_path):
        context = _make_rich_context(
            summary={
                "compiled_summary": "# Big Title\n\nFirst paragraph of summary.\n\n## Pipeline\n1. Step one\n2. Step two"
            }
        )
        path = compile_skill_doc(context, tmp_path / "output")
        text = path.read_text()
        # Should have just the first paragraph, not the full pipeline
        assert "First paragraph of summary." in text
        assert "## Pipeline" not in text
        assert "Step one" not in text

    def test_no_duplicated_principles_or_patterns(self, tmp_path):
        context = _make_rich_context()
        path = compile_skill_doc(context, tmp_path / "output")
        text = path.read_text()
        # skill.md should NOT have these sections (they belong in knowledge.md)
        assert "## Generalized Principles" not in text
        assert "## Design Patterns" not in text

    def test_skill_tree_with_section_titles(self, tmp_path):
        context = _make_rich_context()
        path = compile_skill_doc(context, tmp_path / "output")
        text = path.read_text()
        assert "## Skill Breakdown" in text
        assert "### S1: Surface & Vertex Mask" in text
        # Section refs should use titles, not raw indices
        assert "Introduction & Overview" in text

    def test_metadata(self, tmp_path):
        context = _make_rich_context()
        path = compile_skill_doc(context, tmp_path / "output")
        text = path.read_text()
        assert "3D Art / Stylized Environment" in text
        assert "intermediate" in text

    def test_transferable_concepts(self, tmp_path):
        context = _make_rich_context()
        path = compile_skill_doc(context, tmp_path / "output")
        text = path.read_text()
        assert "## Transferable Concepts" in text
        assert "Vertex color masking" in text

    def test_evidence_with_section_titles_and_relative_paths(self, tmp_path):
        context = _make_rich_context()
        path = compile_skill_doc(context, tmp_path / "output")
        text = path.read_text()
        assert "Introduction & Overview" in text
        assert "Step 1: Surface & Vertex Mask" in text
        # Paths should be relative
        assert "](/data/job/" not in text

    def test_evidence_descriptive_labels(self, tmp_path):
        context = _make_rich_context()
        path = compile_skill_doc(context, tmp_path / "output")
        text = path.read_text()
        # Should use section title, not opaque S0:F0
        assert "[S0:F0]" not in text
        assert "Introduction & Overview - frame 0" in text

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

    def test_legacy_flat_steps(self, tmp_path):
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


class TestNormalizeCompileDocumentsResult:
    def test_documents_shape(self):
        """Standard compile_documents result with documents key."""
        from visulize.export.documents import _normalize_compile_documents_result

        result = {
            "documents": {
                "tutorial_guide": {"overview": "Guide overview", "sections": []},
                "skill_reference": {"skill_name": "Test", "skill_tree": {"core_skills": []}},
                "knowledge_base": {"core_principles": [{"name": "P1"}]},
            }
        }
        ctx = _normalize_compile_documents_result(result, {"video_meta": {"title": "T"}})
        assert ctx["summary"]["compiled_summary"] == "Guide overview"
        assert ctx["skill"]["skill_name"] == "Test"
        assert len(ctx["abstract"]["core_principles"]) == 1
        assert ctx["video_meta"]["title"] == "T"

    def test_empty_result_returns_none(self):
        from visulize.export.documents import _normalize_compile_documents_result

        assert _normalize_compile_documents_result({}, {}) is None
        assert _normalize_compile_documents_result({"status": "complete"}, {}) is None

    def test_partial_result_uses_context_fallback(self):
        """If result only has some fields, others fall back to context."""
        from visulize.export.documents import _normalize_compile_documents_result

        result = {
            "documents": {
                "tutorial_guide": {"overview": "From result"},
            }
        }
        context = {
            "video_meta": {"title": "From context"},
            "abstract": {"core_principles": [{"name": "Context P"}]},
            "skill": {"skill_name": "Context Skill"},
            "sections": [{"section_index": 0}],
        }
        ctx = _normalize_compile_documents_result(result, context)
        assert ctx["summary"]["compiled_summary"] == "From result"
        assert ctx["abstract"]["core_principles"][0]["name"] == "Context P"
        assert ctx["skill"]["skill_name"] == "Context Skill"
        assert len(ctx["sections"]) == 1

    def test_non_dict_result_returns_none(self):
        from visulize.export.documents import _normalize_compile_documents_result

        assert _normalize_compile_documents_result("string", {}) is None
        assert _normalize_compile_documents_result(42, {}) is None
        assert _normalize_compile_documents_result(None, {}) is None

    def test_empty_documents_returns_none(self):
        from visulize.export.documents import _normalize_compile_documents_result

        assert _normalize_compile_documents_result({"documents": {}}, {}) is None
        assert _normalize_compile_documents_result({"documents": "not a dict"}, {}) is None


class TestUnwrapSummary:
    """Tests for _unwrap_summary handling of double-nested summary dicts."""

    def test_double_nested_summary_unwraps(self):
        """summarize_transcript wraps result: {summary: {summary: {text, timestamp_range, key_points}}}."""
        section = {
            "summary": {
                "summary": {
                    "text": "foo",
                    "timestamp_range": [10, 20],
                    "key_points": ["kp1"],
                }
            }
        }
        result = _unwrap_summary(section)
        assert result.get("text") == "foo"
        assert result.get("timestamp_range") == [10, 20]
        assert result.get("key_points") == ["kp1"]

    def test_double_nested_timestamp_label(self):
        """_timestamp_label should return a timestamp string from double-nested summary."""
        section = {
            "summary": {
                "summary": {
                    "text": "foo",
                    "timestamp_range": [10, 20],
                    "key_points": ["kp1"],
                }
            }
        }
        label = _timestamp_label(section)
        assert label == "0:10\u20130:20"

    def test_double_nested_get_summary_text(self):
        """_get_summary_text should return text from double-nested summary."""
        section = {
            "summary": {
                "summary": {
                    "text": "foo",
                    "timestamp_range": [10, 20],
                    "key_points": ["kp1"],
                }
            }
        }
        assert _get_summary_text(section) == "foo"

    def test_double_nested_key_points_in_knowledge_doc(self, tmp_path):
        """End-to-end: key_points from double-nested summary render in knowledge.md."""
        context = {
            "video_meta": {"title": "Test"},
            "summary": {},
            "abstract": {},
            "sections": [
                {
                    "section_index": 0,
                    "keyframe_paths": [],
                    "annotations": {"key_techniques": ["Node Setup"]},
                    "analysis": {},
                    "summary": {
                        "summary": {
                            "text": "Section about nodes",
                            "timestamp_range": [60, 120],
                            "key_points": ["point A", "point B"],
                        }
                    },
                }
            ],
        }
        path = compile_knowledge_doc(context, tmp_path / "output")
        text = path.read_text()
        assert "1:00\u20132:00" in text
        assert "point A" in text
        assert "point B" in text

    def test_flat_summary_still_works(self):
        """Non-nested summary (direct keys) must not regress."""
        section = {
            "summary": {
                "summary": "Introduction to anime grass workflow.",
                "key_points": ["5-step pipeline", "UE-inspired painting"],
                "timestamp_range": [0, 180],
            }
        }
        result = _unwrap_summary(section)
        assert result.get("timestamp_range") == [0, 180]
        assert result.get("key_points") == ["5-step pipeline", "UE-inspired painting"]
        assert _get_summary_text(section) == "Introduction to anime grass workflow."
        assert _timestamp_label(section) == "0:00\u20133:00"

    def test_empty_summary(self):
        """Empty or missing summary should not crash."""
        assert _unwrap_summary({}) == {}
        assert _unwrap_summary({"summary": "not a dict"}) == {}
        assert _timestamp_label({}) == ""
        assert _get_summary_text({}) == ""


class TestTopicIndexExport:
    def test_merge_techniques_uses_topic_index(self):
        """_merge_techniques should use topic index to canonicalize technique names."""
        from visulize.topic_index import TopicIndex
        idx = TopicIndex()
        idx.add("Distribute Points on Faces for object scattering", task_id="t1", section_index=0)
        idx.add("Distribute Points on Faces for surface scattering", task_id="t2", section_index=1)

        section = {
            "analysis": {
                "techniques_observed": ["Distribute Points on Faces for object scattering"]
            },
            "annotations": {
                "key_techniques": ["Distribute Points on Faces for surface scattering", "Color Ramp"]
            },
        }

        result = _merge_techniques(section, topic_index=idx)
        # Both "Distribute Points on Faces" variants should merge to one canonical
        canonicals = [t for t in result if t.lower().startswith("distribute")]
        assert len(canonicals) == 1
        # Color Ramp should still appear
        assert "Color Ramp" in result

    def test_merge_techniques_without_index_unchanged(self):
        """Without topic_index, _merge_techniques should work as before."""
        section = {
            "analysis": {
                "techniques_observed": ["Color Ramp", "Noise Texture"]
            },
            "annotations": {
                "key_techniques": ["color ramp", "Mix Color"]
            },
        }
        result = _merge_techniques(section)
        # "Color Ramp" and "color ramp" deduplicate by lowercase
        assert len(result) == 3

    def test_knowledge_doc_includes_key_topics_section(self, tmp_path):
        """knowledge.md should include a Key Topics table when topic index is provided."""
        from visulize.topic_index import TopicIndex
        idx = TopicIndex()
        idx.add("Color Ramp", task_id="t1", section_index=0)
        entry = list(idx._entries.values())[0]
        entry["category"] = "node"

        ctx = _make_rich_context()
        ctx["topic_index"] = idx.to_dict()

        path = compile_knowledge_doc(ctx, tmp_path / "output")
        text = path.read_text()
        assert "## Key Topics" in text
        assert "Color Ramp" in text
        assert "node" in text

    def test_knowledge_doc_no_key_topics_without_index(self, tmp_path):
        """knowledge.md should NOT have Key Topics section without topic index."""
        ctx = _make_rich_context()
        path = compile_knowledge_doc(ctx, tmp_path / "output")
        text = path.read_text()
        assert "## Key Topics" not in text


class TestRenderAnnotatedFrames:
    def test_empty_sections(self, tmp_path):
        result, stats = _render_annotated_frames([], tmp_path / "out")
        assert result == {}

    def test_missing_image_falls_back(self, tmp_path):
        out_dir = tmp_path / "out"
        sections = [
            {
                "section_index": 0,
                "keyframe_paths": ["/nonexistent/sections/000/keyframes/f0.png"],
                "analysis": {"annotations": [{"type": "box", "x": 0, "y": 0}]},
            }
        ]
        result, _ = _render_annotated_frames(sections, out_dir)
        # Path gets re-rooted to job_dir (out_dir.parent) / sections/...
        assert "sections/000/keyframes/f0.png" in result["S0"][0]

    def test_empty_annotations_falls_back(self, tmp_path):
        out_dir = tmp_path / "out"
        sections = [
            {
                "section_index": 0,
                "keyframe_paths": ["/some/sections/000/frame.png"],
                "analysis": {"annotations": []},
            }
        ]
        result, _ = _render_annotated_frames(sections, out_dir)
        assert "sections/000/frame.png" in result["S0"][0]

    def test_no_keyframes(self, tmp_path):
        sections = [
            {
                "section_index": 0,
                "keyframe_paths": [],
                "analysis": {"annotations": [{"type": "box"}]},
            }
        ]
        result, _ = _render_annotated_frames(sections, tmp_path / "out")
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
        _render_annotated_frames(sections, out_dir)  # ignore return for dir check
        assert (out_dir / "annotated").is_dir()

    def test_reads_from_unwrapped_analysis(self, tmp_path):
        """Annotations nested under analysis.analysis should be found."""
        import cv2
        import numpy as np

        job_dir = tmp_path / "job"
        sec_dir = job_dir / "sections" / "000" / "keyframes"
        sec_dir.mkdir(parents=True)
        frame = sec_dir / "frame_000.png"
        cv2.imwrite(str(frame), np.zeros((100, 200, 3), dtype=np.uint8))

        out_dir = job_dir / "output"
        sections = [
            {
                "section_index": 0,
                "keyframe_paths": [str(frame)],
                "analysis": {
                    "analysis": {
                        "annotations": [
                            {
                                "type": "box",
                                "x": 0.1,
                                "y": 0.2,
                                "w": 0.5,
                                "h": 0.3,
                                "frame_index": 0,
                                "label": "test",
                                "color": "green",
                            }
                        ],
                    }
                },
            }
        ]
        result, _ = _render_annotated_frames(sections, out_dir)
        # Should produce an annotated file, not fall back to original
        assert "annotated" in result["S0"][0]

    def test_per_frame_filtering(self, tmp_path):
        """Annotations with frame_index should only apply to matching frame."""
        import cv2
        import numpy as np

        job_dir = tmp_path / "job"
        sec_dir = job_dir / "sections" / "000" / "keyframes"
        sec_dir.mkdir(parents=True)
        f0 = sec_dir / "frame_000.png"
        f1 = sec_dir / "frame_001.png"
        cv2.imwrite(str(f0), np.zeros((100, 200, 3), dtype=np.uint8))
        cv2.imwrite(str(f1), np.zeros((100, 200, 3), dtype=np.uint8))

        out_dir = job_dir / "output"
        sections = [
            {
                "section_index": 0,
                "keyframe_paths": [str(f0), str(f1)],
                "analysis": {
                    "analysis": {
                        "annotations": [
                            {
                                "type": "box",
                                "x": 0.1,
                                "y": 0.2,
                                "w": 0.3,
                                "h": 0.3,
                                "frame_index": 0,
                                "label": "only frame 0",
                                "color": "green",
                            }
                        ],
                    }
                },
            }
        ]
        result, _ = _render_annotated_frames(sections, out_dir)
        # Frame 0 should be annotated, frame 1 should be original
        assert "annotated" in result["S0"][0]
        assert "annotated" not in result["S0"][1]

    def test_render_annotated_frames_returns_stats(self, tmp_path):
        """_render_annotated_frames returns annotation stats as second element."""
        out_dir = tmp_path / "out"
        sections = [
            {
                "section_index": 0,
                "keyframe_paths": ["/nonexistent/sections/000/keyframes/f0.png"],
                "analysis": {
                    "annotations": [
                        # Oversized: 0.8 * 0.8 = 0.64 > 0.5
                        {"frame_index": 0, "type": "box", "x": 0.1, "y": 0.1,
                         "w": 0.8, "h": 0.8, "label": "big"},
                        # Normal: 0.3 * 0.3 = 0.09
                        {"frame_index": 0, "type": "box", "x": 0.1, "y": 0.1,
                         "w": 0.3, "h": 0.3, "label": "small"},
                    ],
                },
            }
        ]
        _, stats = _render_annotated_frames(sections, out_dir)
        assert stats["total_annotations"] == 2
        assert stats["oversized_count"] == 1
        # avg_coverage_pct = ((0.64 + 0.09) / 2) * 100 = 36.5
        assert 0 < stats["avg_coverage_pct"] < 100

    def test_oversized_annotation_gets_label_suffix(self, tmp_path):
        """Annotations with >50% coverage get [oversized] appended to label."""
        out_dir = tmp_path / "out"
        annotations = [
            {"frame_index": 0, "type": "box", "x": 0, "y": 0,
             "w": 0.8, "h": 0.8, "label": "huge"},
            {"frame_index": 0, "type": "box", "x": 0, "y": 0,
             "w": 0.2, "h": 0.2, "label": "tiny"},
        ]
        sections = [
            {
                "section_index": 0,
                "keyframe_paths": ["/nonexistent/sections/000/keyframes/f0.png"],
                "analysis": {"annotations": annotations},
            }
        ]
        _render_annotated_frames(sections, out_dir)
        assert annotations[0]["label"].endswith("[oversized]")
        assert "[oversized]" not in annotations[1]["label"]


class TestContentHashDedup:
    def test_identical_frames_deduplicated_in_knowledge(self, tmp_path):
        """Byte-identical frames with different names should be deduplicated."""
        # Create two identical frame files
        job_dir = tmp_path / "job"
        sec_dir = job_dir / "sections" / "017" / "keyframes"
        sec_dir.mkdir(parents=True)
        content = b"identical frame data"
        (sec_dir / "frame_000.png").write_bytes(content)
        (sec_dir / "frame_001.png").write_bytes(content)
        (sec_dir / "frame_002.png").write_bytes(b"different frame")

        output_dir = job_dir / "output"
        context = {
            "video_meta": {"title": "Dedup Test"},
            "summary": {},
            "abstract": {},
            "sections": [
                {
                    "section_index": 17,
                    "keyframe_paths": [
                        str(sec_dir / "frame_000.png"),
                        str(sec_dir / "frame_001.png"),
                        str(sec_dir / "frame_002.png"),
                    ],
                    "annotations": {"key_techniques": ["Geometry Nodes"]},
                    "analysis": {"section_topic": "Geometry Nodes Setup"},
                    "summary": {"summary": "Setting up the node graph"},
                },
            ],
        }
        path = compile_knowledge_doc(context, output_dir)
        text = path.read_text()
        # Should have exactly 2 frame references (not 3)
        frame_lines = [l for l in text.splitlines() if l.startswith("![")]
        assert len(frame_lines) == 2

    def test_skill_evidence_limited_to_one_frame(self, tmp_path):
        """skill.md Evidence should show at most 1 frame per section."""
        job_dir = tmp_path / "job"
        sec_dir = job_dir / "sections" / "000" / "keyframes"
        sec_dir.mkdir(parents=True)
        (sec_dir / "f0.png").write_bytes(b"frame 0")
        (sec_dir / "f1.png").write_bytes(b"frame 1")
        (sec_dir / "f2.png").write_bytes(b"frame 2")

        output_dir = job_dir / "output"
        context = {
            "video_meta": {"title": "Test"},
            "summary": {},
            "abstract": {},
            "skill": {"skill_name": "Test Skill"},
            "sections": [
                {
                    "section_index": 0,
                    "keyframe_paths": [
                        str(sec_dir / "f0.png"),
                        str(sec_dir / "f1.png"),
                        str(sec_dir / "f2.png"),
                    ],
                    "analysis": {"section_topic": "Step 1"},
                    "summary": {"summary": "Summary", "timestamp_range": [0, 10]},
                    "annotations": {"section_title": "Step 1"},
                },
            ],
        }
        path = compile_skill_doc(context, output_dir)
        text = path.read_text()
        evidence_lines = [l for l in text.splitlines() if l.startswith("- [")]
        assert len(evidence_lines) == 1

    def test_skill_evidence_no_double_timestamp(self, tmp_path):
        """skill.md Evidence headers should not duplicate timestamps."""
        job_dir = tmp_path / "job"
        sec_dir = job_dir / "sections" / "000" / "keyframes"
        sec_dir.mkdir(parents=True)
        (sec_dir / "f0.png").write_bytes(b"frame 0")

        output_dir = job_dir / "output"
        context = {
            "video_meta": {"title": "Test"},
            "summary": {},
            "abstract": {},
            "skill": {"skill_name": "Test Skill"},
            "sections": [
                {
                    "section_index": 0,
                    "keyframe_paths": [str(sec_dir / "f0.png")],
                    "analysis": {"section_topic": "Step 1"},
                    "summary": {"summary": "Summary", "timestamp_range": [30, 60]},
                    "annotations": {"section_title": "Noise Setup (0:30-1:00)"},
                },
            ],
        }
        path = compile_skill_doc(context, output_dir)
        text = path.read_text()
        import re
        doubled = re.findall(
            r"\([0-9:]+[-\u2013][0-9:]+\).*\([0-9:]+[-\u2013][0-9:]+\)",
            text,
        )
        assert len(doubled) == 0, f"Found doubled timestamps: {doubled}"


class TestFuzzyDedupTechniques:
    def test_prefix_dedup(self):
        techniques = [
            "Low-poly grass blade modeling",
            "Low-poly grass blade modeling (16 triangles)",
            "Pivot point placement at grass root",
            "Pivot point placement at grass root base",
        ]
        result = _fuzzy_dedup_techniques(techniques)
        assert len(result) == 2
        # Should keep the longer variants
        assert any("16 triangles" in t for t in result)
        assert any("root base" in t for t in result)

    def test_no_false_positives(self):
        techniques = ["Color Ramp", "Color Attribute", "Mix Color"]
        result = _fuzzy_dedup_techniques(techniques)
        assert len(result) == 3

    def test_empty_and_single(self):
        assert _fuzzy_dedup_techniques([]) == []
        assert _fuzzy_dedup_techniques(["One"]) == ["One"]

    def test_preserves_order(self):
        techniques = ["Zebra", "Alpha", "Alpha extended"]
        result = _fuzzy_dedup_techniques(techniques)
        assert result == ["Zebra", "Alpha extended"]

    def test_techniques_rendered_as_bullets(self, tmp_path):
        """knowledge.md should render techniques as bullets, not comma-separated."""
        context = _make_rich_context()
        path = compile_knowledge_doc(context, tmp_path / "output")
        text = path.read_text()
        # Techniques should NOT appear as inline comma-separated
        assert "**Techniques:** " not in text
        # Should appear as bullet list items
        assert "- Cel-shaded rendering" in text or "- Cel shading" in text


class TestNontechnicalFilter:
    def test_intro_section_filtered(self):
        section = {
            "annotations": {"section_title": "Introduction and Overview"},
            "analysis": {"techniques_observed": []},
        }
        assert _is_nontechnical_section(section) is True

    def test_outro_section_filtered(self):
        section = {
            "annotations": {"section_title": "Tutorial Outro and Creator Social Links"},
            "analysis": {"techniques_observed": []},
        }
        assert _is_nontechnical_section(section) is True

    def test_technical_section_not_filtered(self):
        section = {
            "annotations": {"section_title": "Vertex Color Mask Painting"},
            "analysis": {"techniques_observed": ["Vertex Painting"]},
        }
        assert _is_nontechnical_section(section) is False

    def test_intro_with_techniques_kept(self):
        """An intro section that teaches real techniques should be kept."""
        section = {
            "annotations": {"section_title": "Introduction to Cel Shading"},
            "analysis": {"techniques_observed": ["Shader to RGB", "Color Ramp"]},
        }
        assert _is_nontechnical_section(section) is False

    def test_patreon_filtered(self):
        section = {"annotations": {"section_title": "Patreon Goals and Upcoming Streams"}}
        assert _is_nontechnical_section(section) is True

    def test_schedule_filtered(self):
        section = {"annotations": {"section_title": "Stream Schedule for Next Week"}}
        assert _is_nontechnical_section(section) is True

    def test_thanks_for_watching_filtered(self):
        section = {"annotations": {"section_title": "Thanks For Watching"}}
        assert _is_nontechnical_section(section) is True

    def test_sponsor_filtered(self):
        section = {"annotations": {"section_title": "Today's Sponsor: ToolCo"}}
        assert _is_nontechnical_section(section) is True

    def test_meta_prefix_filtered(self):
        section = {"annotations": {"section_title": "[META] Community Plans"}}
        assert _is_nontechnical_section(section) is True

    def test_technical_with_meta_keyword_kept(self):
        section = {
            "annotations": {"section_title": "Announcement: New Shader Technique"},
            "analysis": {"analysis": {"techniques_observed": ["PBR Shader Setup"]}},
        }
        assert _is_nontechnical_section(section) is False


class TestNormalizeNodeGraph:
    def test_expected_schema(self):
        ng = {
            "graph_title": "Grass Scattering",
            "graph_type": "geometry_nodes",
            "software": "Blender",
            "mermaid": "```mermaid\ngraph LR\n  A --> B\n```",
            "nodes": [{"id": "A", "label": "Node A", "type": "input"}],
            "connections": [],
            "data_flow_description": "Points scattered on faces.",
        }
        result = _normalize_node_graph(ng)
        assert result["graph_title"] == "Grass Scattering"
        assert result["mermaid"].startswith("```mermaid")

    def test_wraps_bare_mermaid(self):
        ng = {"mermaid_code": "graph LR\n  A --> B"}
        result = _normalize_node_graph(ng)
        assert result["mermaid"].startswith("```mermaid")
        assert result["mermaid"].endswith("```")
        assert "graph LR" in result["mermaid"]

    def test_alternate_field_names(self):
        ng = {"title": "My Graph", "diagram": "graph LR\n  X --> Y", "description": "Flow desc"}
        result = _normalize_node_graph(ng)
        assert result["graph_title"] == "My Graph"
        assert result["data_flow_description"] == "Flow desc"
        assert "```mermaid" in result["mermaid"]

    def test_empty_dict(self):
        result = _normalize_node_graph({})
        assert result["graph_title"] == "Node Graph"
        assert result["mermaid"] == ""

    def test_non_dict(self):
        assert _normalize_node_graph("string") == {}
        assert _normalize_node_graph(None) == {}

    def test_sanitizes_backslash_n(self):
        """Mermaid labels with \\n should be converted to <br/>."""
        ng = {
            "graph_title": "Test Graph",
            "mermaid": "```mermaid\ngraph LR\n  a[Noise\\nScale: 5] -->|out| b[Mix\\nFac: 0.5]\n```",
        }
        result = _normalize_node_graph(ng)
        mermaid = result["mermaid"]
        import re
        bracket_labels = re.findall(r'\[([^\]]+)\]', mermaid)
        for label in bracket_labels:
            assert "\\n" not in label, f"Label still has \\n: {label}"
            if "Scale" in label or "Fac" in label:
                assert "<br/>" in label, f"Label missing <br/>: {label}"

    def test_preserves_valid_mermaid(self):
        """Valid mermaid with <br/> should pass through unchanged."""
        ng = {
            "mermaid": "```mermaid\ngraph LR\n  a[Noise<br/>Scale: 5] -->|out| b[Mix]\n```",
        }
        result = _normalize_node_graph(ng)
        assert "<br/>" in result["mermaid"]


class TestMermaidRendering:
    def test_knowledge_doc_renders_mermaid_inline(self, tmp_path):
        """knowledge.md should render mermaid diagrams inline when node_graphs provided."""
        context = _make_rich_context()
        context["node_graphs"] = {
            1: {
                "graph_title": "Grass Scattering Setup",
                "graph_type": "geometry_nodes",
                "software": "Blender",
                "mermaid": "```mermaid\ngraph LR\n  dist[Distribute Points] --> inst[Instance on Points]\n```",
                "nodes": [
                    {"id": "dist", "label": "Distribute Points", "type": "transform"},
                    {"id": "inst", "label": "Instance on Points", "type": "transform"},
                ],
                "connections": [],
                "data_flow_description": "Points distributed then instanced.",
            }
        }
        path = compile_knowledge_doc(context, tmp_path / "output")
        text = path.read_text()
        assert "## Node Graph Diagrams" in text
        assert "```mermaid" in text
        assert "Distribute Points" in text
        assert "Grass Scattering Setup" in text

    def test_knowledge_doc_no_mermaid_without_node_graphs(self, tmp_path):
        context = _make_rich_context()
        path = compile_knowledge_doc(context, tmp_path / "output")
        text = path.read_text()
        assert "## Node Graph Diagrams" not in text
        assert "```mermaid" not in text

    def test_skill_doc_references_diagrams(self, tmp_path):
        """skill.md Evidence should reference knowledge.md for node graph diagrams."""
        context = _make_rich_context()
        context["node_graphs"] = {
            1: {
                "graph_title": "Grass Scattering Setup",
                "mermaid": "```mermaid\ngraph LR\n  A --> B\n```",
            }
        }
        path = compile_skill_doc(context, tmp_path / "output")
        text = path.read_text()
        assert "knowledge.md" in text
        assert "Grass Scattering Setup" in text


class TestSkillParameterPropagation:
    def test_operations_params_injected(self, tmp_path):
        """skill.md should show parameter values from operations bindings."""
        context = _make_rich_context()
        context["operations"] = {
            "operations": [
                {"id": "op_001", "name": "add_grid_mesh"},
                {"id": "op_013", "name": "add_random_value"},
            ],
            "sequences": [
                {
                    "name": "Vertex Mask Setup",
                    "skill_ref": "S1",
                    "steps": ["op_001"],
                    "bindings": {"op_001.subdivisions": 100},
                },
            ],
        }
        path = compile_skill_doc(context, tmp_path / "output")
        text = path.read_text()
        assert "**Parameters:**" in text
        assert "subdivisions=100" in text


class TestVariantRendering:
    def test_generated_figures_rendered_in_knowledge(self, tmp_path):
        """knowledge.md renders generated_figures from node graphs inline."""
        context = _make_rich_context()
        context["node_graphs"] = {
            1: {
                "graph_title": "Grass Distribution",
                "graph_type": "geometry_nodes",
                "software": "Blender",
                "mermaid": "```mermaid\ngraph LR\n  A --> B\n```",
                "data_flow_description": "Points on faces.",
                "generated_figures": [
                    {
                        "path": "../sections/001/keyframes/variants/frame_001_crop_0.png",
                        "caption": "Distribution node cluster detail",
                        "purpose": "detail",
                    },
                    {
                        "path": "../sections/001/keyframes/variants/frame_001_callouts.png",
                        "caption": "Key parameters annotated",
                        "purpose": "callout",
                    },
                ],
            }
        }
        path = compile_knowledge_doc(context, tmp_path / "output")
        text = path.read_text()
        assert "Distribution node cluster detail" in text
        assert "Key parameters annotated" in text
        assert "variants/frame_001_crop_0.png" in text
        assert "variants/frame_001_callouts.png" in text
        assert "**Visual Reference:**" in text

    def test_no_figures_when_absent(self, tmp_path):
        """No Visual Reference section when generated_figures is empty."""
        context = _make_rich_context()
        context["node_graphs"] = {
            1: {
                "graph_title": "Simple Graph",
                "mermaid": "```mermaid\ngraph LR\n  A --> B\n```",
            }
        }
        path = compile_knowledge_doc(context, tmp_path / "output")
        text = path.read_text()
        assert "**Visual Reference:**" not in text


class TestStripTrailingTimestamp:
    def test_strips_hyphen_timestamp(self):
        assert _strip_trailing_timestamp("Noise Setup (40:30-42:50)") == "Noise Setup"

    def test_strips_en_dash_timestamp(self):
        assert _strip_trailing_timestamp("Noise Setup (40:30\u201342:50)") == "Noise Setup"

    def test_strips_hours_format(self):
        assert _strip_trailing_timestamp("Long Section (1:40:30-1:42:50)") == "Long Section"

    def test_no_timestamp_unchanged(self):
        assert _strip_trailing_timestamp("Plain Title") == "Plain Title"

    def test_parenthetical_non_timestamp_kept(self):
        assert _strip_trailing_timestamp("Noise Setup (Advanced)") == "Noise Setup (Advanced)"


class TestDuplicateTimestampRegression:
    def test_section_heading_no_double_timestamp(self, tmp_path):
        """Section titles with embedded timestamps should not get doubled."""
        context = _make_rich_context()
        context["sections"] = [
            {
                "section_index": 0,
                "annotations": {"section_title": "Noise Setup (0:30-1:00)", "key_techniques": ["Noise"]},
                "timestamp_range": [30, 60],
                "summary": {"summary": {"text": "Noise setup explained.", "timestamp_range": [30, 60]}},
            }
        ]
        path = compile_knowledge_doc(context, tmp_path / "output")
        text = path.read_text()
        # Find the heading line
        heading_lines = [l for l in text.splitlines() if l.startswith("### ") and "Noise Setup" in l]
        assert len(heading_lines) == 1
        heading = heading_lines[0]
        # Timestamp should appear exactly once
        import re
        ts_matches = re.findall(r"\d+:\d+", heading)
        # A range has 2 timestamps (start, end) — should be exactly 2, not 4
        assert len(ts_matches) == 2, f"Expected 2 timestamp parts, got {len(ts_matches)} in: {heading}"


class TestRelativePathPortability:
    def test_relative_input_resolves_through_job_dir(self, tmp_path):
        """Relative path like 'sections/000/keyframes/f.png' should resolve correctly."""
        job_dir = tmp_path / "job"
        (job_dir / "sections" / "000" / "keyframes").mkdir(parents=True)
        (job_dir / "sections" / "000" / "keyframes" / "f.png").touch()
        output_dir = job_dir / "output"
        output_dir.mkdir()
        result = _relative_path("sections/000/keyframes/f.png", output_dir)
        assert result == os.path.join("..", "sections", "000", "keyframes", "f.png")

    def test_no_data_dir_in_relative_path(self, tmp_path):
        """Relative frame paths should never produce ../data/ references."""
        job_dir = tmp_path / "job"
        (job_dir / "sections" / "000" / "keyframes").mkdir(parents=True)
        (job_dir / "sections" / "000" / "keyframes" / "f.png").touch()
        output_dir = job_dir / "output"
        output_dir.mkdir()
        result = _relative_path("sections/000/keyframes/f.png", output_dir)
        assert "../data/" not in result


class TestSectionQuality:
    def test_high_quality(self):
        section = {
            "analysis": {"analysis": {
                "techniques_observed": ["A", "B", "C"],
                "annotations": [{"frame_index": 0}],
            }},
            "annotations": {"key_techniques": ["A", "B", "C"]},
            "summary": {"summary": {"text": "A detailed summary " * 10}},
        }
        q = _compute_section_quality(section, node_graphs={0: {}})
        assert q["quality_tier"] == "high"

    def test_medium_quality(self):
        section = {
            "annotations": {"key_techniques": ["A"]},
            "summary": {"summary": {"text": "Short."}},
        }
        q = _compute_section_quality(section, node_graphs={})
        assert q["quality_tier"] == "medium"

    def test_low_quality(self):
        section = {"section_index": 5}
        q = _compute_section_quality(section, node_graphs={})
        assert q["quality_tier"] == "low"


class TestBriefSectionsAppendix:
    def test_low_quality_sections_in_appendix(self, tmp_path):
        """Low-quality sections should appear under Brief Sections, not Detailed Sections."""
        context = _make_rich_context()
        context["sections"] = [
            {
                "section_index": 0,
                "annotations": {"section_title": "Rich Section", "key_techniques": ["A", "B", "C"]},
                "analysis": {"analysis": {"techniques_observed": ["A", "B", "C"]}},
                "summary": {"summary": {"text": "Detailed explanation of techniques.", "timestamp_range": [0, 30]}},
                "timestamp_range": [0, 30],
            },
            {
                "section_index": 1,
                "annotations": {"section_title": "Sparse Section"},
                "timestamp_range": [30, 60],
            },
        ]
        path = compile_knowledge_doc(context, tmp_path / "output")
        text = path.read_text()
        assert "## Brief Sections" in text
        # Rich section should be in detailed, sparse in brief
        detailed_idx = text.index("## Detailed Sections")
        brief_idx = text.index("## Brief Sections")
        rich_idx = text.index("### Rich Section")
        sparse_idx = text.index("### Sparse Section")
        assert rich_idx > detailed_idx and rich_idx < brief_idx
        assert sparse_idx > brief_idx


class TestTableOfContents:
    def test_knowledge_doc_has_toc(self, tmp_path):
        context = _make_rich_context()
        path = compile_knowledge_doc(context, tmp_path / "output")
        text = path.read_text()
        assert "## Table of Contents" in text

    def test_toc_contains_section_links(self, tmp_path):
        context = _make_rich_context()
        path = compile_knowledge_doc(context, tmp_path / "output")
        text = path.read_text()
        toc_start = text.index("## Table of Contents")
        # TOC should end before the next major section
        overview_start = text.index("## Overview")
        toc_block = text[toc_start:overview_start]
        # Should contain markdown links for section headings
        assert "](#" in toc_block


class TestTopicIndexLinks:
    def test_topic_sections_are_links(self, tmp_path):
        """Topic index Sections column should contain anchor links, not bare numbers."""
        context = _make_rich_context()
        path = compile_knowledge_doc(context, tmp_path / "output")
        text = path.read_text()
        if "## Key Topics" not in text:
            # No topic index in this context — skip
            return
        topic_start = text.index("## Key Topics")
        # Find the table rows (skip header and separator)
        topic_section = text[topic_start:text.index("\n## ", topic_start + 1)]
        # Section numbers should be links like [0](#slug)
        assert "](#" in topic_section

    def test_unresolved_section_refs_excluded(self, tmp_path):
        """Topic index should not contain bare numbers for sections without headings."""
        context = _make_rich_context()
        # Inject a topic entry that references a non-existent section index
        if "topic_index" in context:
            from visulize.topic_index import TopicIndex
            ti = context["topic_index"]
            # Add a topic that only references a section not in the sections list
            ti.add("phantom_technique", 9999, "technique")
        path = compile_knowledge_doc(context, tmp_path / "output")
        text = path.read_text()
        if "## Key Topics" not in text:
            return
        topic_start = text.index("## Key Topics")
        next_section = text.find("\n## ", topic_start + 1)
        topic_section = text[topic_start:next_section] if next_section != -1 else text[topic_start:]
        import re
        # No bare numbers outside of links — all numbers should be inside [N](#slug)
        for line in topic_section.splitlines():
            if not line.startswith("|") or line.startswith("|--"):
                continue
            cells = line.split("|")
            if len(cells) >= 4:
                sections_cell = cells[3].strip()
                if not sections_cell:
                    continue
                # Should not have bare number refs like "9999"
                bare = re.findall(r'(?<!\[)\b\d{2,}\b(?!\])', sections_cell)
                assert not bare, f"Found bare number refs in topic row: {bare} in '{line}'"


class TestSkillSectionRefs:
    def test_see_refs_are_links(self, tmp_path):
        context = _make_rich_context()
        path = compile_skill_doc(context, tmp_path / "output")
        text = path.read_text()
        # Skill doc should have "See:" refs that are links
        if "*See:" in text:
            see_idx = text.index("*See:")
            see_line = text[see_idx:text.index("\n", see_idx)]
            assert "knowledge.md#" in see_line

    def test_heading_slug_basic(self):
        section = {
            "annotations": {"section_title": "Noise Setup"},
            "timestamp_range": [30, 60],
        }
        slug = _heading_slug(section)
        assert slug == "noise-setup-030100"


class TestVariantEvidenceRendering:
    """Verify variant findings are rendered by importance tier."""

    def _make_section(self, idx, variant_findings):
        return {
            "section_index": idx,
            "keyframe_paths": [],
            "analysis": {"annotations": [], "techniques_observed": ["Smooth Mesh"]},
            "summary": {"summary": {"text": "Test summary.", "key_points": []}},
            "annotations": {"section_title": f"Test Section {idx}", "key_techniques": ["Smooth Mesh"]},
            "variant_findings": variant_findings,
        }

    def test_high_importance_variants_rendered_as_images(self, tmp_path):
        """Importance 5 variants should produce image markdown in knowledge.md."""
        import cv2
        import numpy as np

        # Create a fake variant image
        variant_dir = tmp_path / "variants"
        variant_dir.mkdir()
        img = np.zeros((100, 100, 3), dtype=np.uint8)
        variant_path = str(variant_dir / "crop.png")
        cv2.imwrite(variant_path, img)

        sections = [self._make_section(0, [
            {
                "importance": 5,
                "variant_path": variant_path,
                "variant_type": "crop",
                "description": "Channel Box showing Taper=0.03",
                "key_observations": ["Extrude Along Curve"],
                "ui_elements": [{"element_type": "parameter", "name": "Taper", "values": {"taper": "0.03"}}],
            },
        ])]
        context = {
            "video_meta": {"title": "Test"},
            "summary": {"compiled_summary": "Test."},
            "abstract": {},
            "sections": sections,
        }
        out = compile_knowledge_doc(context, tmp_path / "output")
        content = out.read_text()
        assert "Detail Evidence" in content or "detail evidence" in content.lower()
        assert "Taper" in content
        assert "0.03" in content

    def test_low_importance_variants_skipped(self, tmp_path):
        """Importance 1-2 variants should not appear in knowledge.md."""
        sections = [self._make_section(0, [
            {
                "importance": 1,
                "variant_path": "/tmp/nonexistent.png",
                "variant_type": "grid_tile",
                "description": "Generic viewport angle",
                "key_observations": [],
                "ui_elements": [],
            },
        ])]
        context = {
            "video_meta": {"title": "Test"},
            "summary": {"compiled_summary": "Test."},
            "abstract": {},
            "sections": sections,
        }
        out = compile_knowledge_doc(context, tmp_path / "output")
        content = out.read_text()
        assert "Generic viewport angle" not in content

    def test_medium_importance_text_only(self, tmp_path):
        """Importance 3 variants should appear as text but not images."""
        sections = [self._make_section(0, [
            {
                "importance": 3,
                "variant_path": "/tmp/nonexistent.png",
                "variant_type": "crop",
                "description": "Wireframe topology detail",
                "key_observations": ["Clean quad flow"],
                "ui_elements": [],
            },
        ])]
        context = {
            "video_meta": {"title": "Test"},
            "summary": {"compiled_summary": "Test."},
            "abstract": {},
            "sections": sections,
        }
        out = compile_knowledge_doc(context, tmp_path / "output")
        content = out.read_text()
        assert "Wireframe topology detail" in content
        # Should NOT have an image link for this variant
        assert "S0_V" not in content


class TestCrossSectionDedup:
    """Verify consecutive sections with >70% technique overlap are grouped."""

    def _make_section(self, idx, title, techniques):
        return {
            "section_index": idx,
            "keyframe_paths": [],
            "analysis": {"annotations": [], "techniques_observed": techniques},
            "summary": {"summary": {"text": f"Section {idx} summary.", "key_points": []}},
            "annotations": {"section_title": title, "key_techniques": techniques},
        }

    def test_similar_sections_grouped(self, tmp_path):
        """Three consecutive sections with 80% overlap should be grouped."""
        from visulize.export.documents import compile_knowledge_doc

        sections = [
            self._make_section(0, "Branch Extrusion Setup", ["EP Curve", "Circularize", "Extrude Along Curve", "Taper", "Smooth Preview", "Delete History"]),
            self._make_section(1, "Second Branch Extrusion", ["EP Curve", "Circularize", "Extrude Along Curve", "Taper", "Smooth Preview", "Slide Edge Loop"]),
            self._make_section(2, "Third Branch Extrusion", ["EP Curve", "Circularize", "Extrude Along Curve", "Taper", "Smooth Preview", "Insert Edge Loop"]),
        ]
        context = {
            "video_meta": {"title": "Test"},
            "summary": {"compiled_summary": "Test."},
            "abstract": {},
            "sections": sections,
        }
        out = compile_knowledge_doc(context, tmp_path / "output")
        content = out.read_text()
        # Should have a progression table or grouped heading, not 3 separate detailed sections
        assert "Variation" in content or "variation" in content

    def test_dissimilar_sections_not_grouped(self, tmp_path):
        """Sections with <70% overlap should remain separate."""
        from visulize.export.documents import compile_knowledge_doc

        sections = [
            self._make_section(0, "Stone Modeling", ["Smooth Mesh", "Soft Modification", "Edge Spin"]),
            self._make_section(1, "UV Unwrapping", ["Planar Mapping", "Cylindrical Mapping", "UV Unfold"]),
        ]
        context = {
            "video_meta": {"title": "Test"},
            "summary": {"compiled_summary": "Test."},
            "abstract": {},
            "sections": sections,
        }
        out = compile_knowledge_doc(context, tmp_path / "output")
        content = out.read_text()
        assert "Stone Modeling" in content
        assert "UV Unwrapping" in content
        # Both should be separate headings
        assert content.count("### ") >= 2


class TestAnnotationCoverageWarning:
    """Verify oversized annotations log warnings."""

    def test_large_annotation_logs_warning(self, tmp_path, caplog):
        """Annotations covering >50% of frame should log a warning."""
        import logging
        from visulize.export.documents import _render_annotated_frames
        import cv2
        import numpy as np

        # Create a test image
        img = np.zeros((100, 200, 3), dtype=np.uint8)
        frame_path = str(tmp_path / "frame.png")
        cv2.imwrite(frame_path, img)

        sections = [{
            "section_index": 0,
            "keyframe_paths": [frame_path],
            "analysis": {
                "annotations": [
                    {"frame_index": 0, "type": "box", "x": 0.0, "y": 0.0, "w": 0.9, "h": 0.9, "label": "huge box"},
                ],
            },
        }]
        with caplog.at_level(logging.WARNING):
            _, stats = _render_annotated_frames(sections, tmp_path)

        assert any("coverage" in r.message.lower() or "oversized" in r.message.lower() for r in caplog.records), \
            "Should warn about annotation covering >50% of frame"


class TestVariantImportanceEndToEnd:
    """Full pipeline context → knowledge.md with variant evidence."""

    def test_full_context_renders_tiered_variants(self, tmp_path):
        from visulize.export.documents import compile_knowledge_doc
        import cv2
        import numpy as np

        # Create fake variant images
        variant_dir = tmp_path / "variants"
        variant_dir.mkdir()
        for name in ["high.png", "medium.png"]:
            img = np.zeros((100, 100, 3), dtype=np.uint8)
            cv2.imwrite(str(variant_dir / name), img)

        sections = [{
            "section_index": 0,
            "keyframe_paths": [],
            "analysis": {"annotations": [], "techniques_observed": ["Smooth Mesh", "Soft Mod", "Edge Spin"]},
            "summary": {"summary": {"text": "Stone modeling from cube.", "key_points": ["Soft Mod shapes stone"]}},
            "annotations": {"section_title": "Stone Blocking (0:08-4:10)", "key_techniques": ["Smooth Mesh"]},
            "variant_findings": [
                {"importance": 5, "variant_path": str(variant_dir / "high.png"), "variant_type": "crop",
                 "description": "Channel Box parameters", "key_observations": ["polySmoothFace"],
                 "ui_elements": [{"element_type": "parameter", "name": "Divisions", "values": {"divisions": "2"}}]},
                {"importance": 3, "variant_path": str(variant_dir / "medium.png"), "variant_type": "grid_tile",
                 "description": "Wireframe topology", "key_observations": ["Quad flow"],
                 "ui_elements": []},
                {"importance": 1, "variant_path": "/nonexistent.png", "variant_type": "grid_tile",
                 "description": "Generic angle", "key_observations": [],
                 "ui_elements": []},
            ],
        }]

        context = {
            "video_meta": {"title": "Test Tutorial", "url": "https://example.com"},
            "summary": {"compiled_summary": "Stone modeling tutorial."},
            "abstract": {"core_principles": [], "design_patterns": [], "optimization_strategies": []},
            "sections": sections,
        }

        out = compile_knowledge_doc(context, tmp_path / "output")
        content = out.read_text()

        # High importance (5) → image + parameter table
        assert "Channel Box parameters" in content
        assert "Divisions" in content
        assert "S0_V" in content  # variant image reference

        # Medium importance (3) → text only
        assert "Wireframe topology" in content

        # Low importance (1) → skipped
        assert "Generic angle" not in content


def test_parameter_table_filters_generic_ui_state():
    """Generic UI state values (visible, hidden, enabled) are excluded from parameter tables."""
    variant_entries = [
        {
            "render_mode": "image",
            "path": "/fake/variant.png",
            "description": "Test variant",
            "ui_elements": [
                {
                    "name": "Brush Settings",
                    "values": {"radius": "0.048", "opacity": "106%"},
                },
                {
                    "name": "Sidebar",
                    "values": {"workspace": "visible", "tabs": "enabled"},
                },
                {
                    "name": "Details Panel",
                    "values": {"Filtered": "false (unchecked)", "Live Preview": "enabled (highlighted)"},
                },
                {
                    "name": "Viewport",
                    "values": {"drag_mode": "Select Box", "shading": "Solid"},
                },
            ],
        },
    ]
    lines: list[str] = []
    _append_variant_evidence(lines, variant_entries, Path("/fake/output"))
    joined = "\n".join(lines)
    # Domain-relevant params kept
    assert "radius" in joined
    assert "opacity" in joined
    # Generic state filtered
    assert "visible" not in joined
    assert "enabled" not in joined
    assert "drag_mode" not in joined
    assert "Select Box" not in joined
    # Generic values with parenthetical qualifiers filtered
    assert "false (unchecked)" not in joined
    assert "enabled (highlighted)" not in joined
    # Non-generic viewport param kept
    assert "shading" in joined


def test_variant_evidence_uses_headline_for_alt_text():
    """Image alt-text uses headline field when available, falls back to truncated description."""
    variant_entries = [
        {
            "render_mode": "image",
            "path": "/fake/variant1.png",
            "description": "A very long description that goes on and on about the layer panel showing multiple layers stacked vertically",
            "headline": "Layer panel with 6 paint layers",
            "ui_elements": [],
        },
        {
            "render_mode": "image",
            "path": "/fake/variant2.png",
            "description": "Another very long description that explains the brush settings toolbar in great detail with many parameters listed and various options shown",
            "ui_elements": [],
        },
    ]
    lines: list[str] = []
    _append_variant_evidence(lines, variant_entries, Path("/fake/output"))
    joined = "\n".join(lines)
    # Uses headline when present
    assert "Layer panel with 6 paint layers" in joined
    # Falls back to truncated description (not full long description)
    assert "Another very long description that explains the brush settings toolbar in great detail with many parameters listed and various options shown" not in joined


def test_section_renders_transition_text(tmp_path):
    """Sections with transition_from_previous render an italic transition line."""
    ctx = _make_rich_context()
    # Add transition_from_previous to section 1's annotations
    ctx["sections"][1]["annotations"]["transition_from_previous"] = (
        "With the mesh modeled, the workflow shifts to UV preparation for texturing."
    )
    # Section 0 has no transition (first section)
    ctx["sections"][0]["annotations"]["transition_from_previous"] = ""
    path = compile_knowledge_doc(ctx, output_dir=tmp_path / "output")
    text = path.read_text()
    assert "*With the mesh modeled, the workflow shifts to UV preparation for texturing.*" in text


def test_quick_reference_card_rendered(tmp_path):
    """knowledge.md includes a Quick Reference section after Overview with software and top params."""
    ctx = _make_rich_context()
    # Ensure skill.software is present
    ctx["skill"]["software"] = ["Blender 4.0", "3D-Coat"]
    # Add variant_findings with high-importance ui_elements to sections
    ctx["sections"][0]["variant_findings"] = [
        {
            "importance": 4,
            "variant_path": "/nonexistent/variant_0a.png",
            "description": "Radius setting in sculpt mode",
            "ui_elements": [
                {"name": "Sculpt Brush", "values": {"radius": "50px", "strength": "0.8"}},
            ],
        },
        {
            "importance": 4,
            "variant_path": "/nonexistent/variant_0b.png",
            "description": "Another sculpt setting",
            "ui_elements": [
                # Node metadata params and engine stats should be excluded from Quick Reference
                {"name": "Sculpt Brush", "values": {
                    "radius": "50px",
                    "description": "Generates wobble", "inputs": "A, B", "output": "UV coordinates",
                    "Texture samplers": "2/16", "Base pass vertex shader": "36 instructions",
                    "Sort Priority": "0", "Parameter Name": "Intensity",
                }},
            ],
        },
    ]
    ctx["sections"][1]["variant_findings"] = [
        {
            "importance": 4,
            "variant_path": "/nonexistent/variant_1a.png",
            "description": "Brush radius again",
            "ui_elements": [
                {"name": "Paint Brush", "values": {"radius": "50px", "falloff": "smooth"}},
            ],
        },
    ]
    path = compile_knowledge_doc(ctx, tmp_path / "output")
    text = path.read_text()
    assert "## Quick Reference" in text
    # Software listed
    assert "Blender 4.0" in text
    assert "3D-Coat" in text
    # Most frequent param (radius appears 3x with value "50px") is in the table
    qr_start = text.index("## Quick Reference")
    # Find end of Quick Reference section (next ## heading)
    next_heading = text.find("\n## ", qr_start + 1)
    qr_section = text[qr_start:next_heading] if next_heading != -1 else text[qr_start:]
    assert "radius" in qr_section
    assert "50px" in qr_section
    # Node metadata params excluded from Quick Reference
    assert "Generates wobble" not in qr_section
    assert "| description |" not in qr_section
    assert "| inputs |" not in qr_section
    assert "| output |" not in qr_section
    # Engine stats excluded from Quick Reference
    assert "Texture samplers" not in qr_section
    assert "vertex shader" not in qr_section
    assert "Sort Priority" not in qr_section
    assert "Parameter Name" not in qr_section
    # Quick Reference appears after Overview
    overview_start = text.index("## Overview")
    assert qr_start > overview_start


def test_quick_reference_card_absent_without_data(tmp_path):
    """knowledge.md should NOT have Quick Reference when no software and no high-importance params."""
    ctx = _make_rich_context()
    ctx["skill"].pop("software", None)
    # No variant_findings on sections
    for sec in ctx["sections"]:
        sec.pop("variant_findings", None)
    path = compile_knowledge_doc(ctx, tmp_path / "output")
    text = path.read_text()
    assert "## Quick Reference" not in text


# ---------------------------------------------------------------------------
# Shader Code section in knowledge.md
# ---------------------------------------------------------------------------


class TestShaderCodeSection:
    def test_shader_code_rendered_in_knowledge(self, tmp_path):
        """Shader math results render as a Shader Code section in knowledge.md."""
        ctx = _make_rich_context()
        ctx["shader_math"] = {
            0: {
                "graph_title": "UV Distortion",
                "hlsl": "float2 offset = normalMap.Sample(s, worldUV).rg * intensity;",
                "functions": [
                    {
                        "name": "ApplyUVDistortion",
                        "signature": "float3 ApplyUVDistortion(...)",
                        "body": "return tex.Sample(s, uv);",
                        "description": "Displaces screen UVs using normal map R,G channels",
                    }
                ],
                "math": [
                    {
                        "concept": "UV Distortion",
                        "latex": "\\mathbf{uv'} = \\mathbf{uv} + \\mathbf{N}_{rg} \\cdot k",
                        "variables": {
                            "uv": "screen-space texture coordinates",
                            "N_rg": "normal map red and green channels",
                            "k": "distortion intensity scalar",
                        },
                    }
                ],
                "section_index": 0,
            },
        }
        path = compile_knowledge_doc(ctx, tmp_path / "output")
        text = path.read_text()

        assert "## Shader Code" in text
        assert "### UV Distortion" in text
        assert "```hlsl" in text
        assert "normalMap.Sample" in text
        assert "$$" in text
        assert "screen-space texture coordinates" in text
        assert "ApplyUVDistortion" in text

    def test_no_shader_code_when_absent(self, tmp_path):
        """No Shader Code section when shader_math is empty."""
        ctx = _make_rich_context()
        # Ensure no shader_math key
        ctx.pop("shader_math", None)
        path = compile_knowledge_doc(ctx, tmp_path / "output")
        text = path.read_text()
        assert "## Shader Code" not in text

    def test_no_shader_code_when_empty_dict(self, tmp_path):
        """No Shader Code section when shader_math is empty dict."""
        ctx = _make_rich_context()
        ctx["shader_math"] = {}
        path = compile_knowledge_doc(ctx, tmp_path / "output")
        text = path.read_text()
        assert "## Shader Code" not in text

    def test_comment_only_hlsl_is_not_rendered(self, tmp_path):
        """A derivation that only explains there is no shader (a flowchart) renders nothing."""
        ctx = _make_rich_context()
        ctx["shader_math"] = {
            0: {
                "graph_title": "Ship Production from Concept to Grey Box",
                "hlsl": "// This graph traces ship production. Shader code cannot be derived.\n/* none */",
                "functions": [],
                "math": [],
            },
        }
        knowledge = compile_knowledge_doc(ctx, tmp_path / "output").read_text()
        skill = compile_skill_doc(ctx, tmp_path / "output").read_text()
        assert "## Shader Code" not in knowledge
        assert "```hlsl" not in knowledge
        assert "shader code*" not in skill

    def test_real_entry_renders_beside_empty_one(self, tmp_path):
        """Only the section with real code appears; the empty derivation is dropped."""
        ctx = _make_rich_context()
        ctx["shader_math"] = {
            0: {"graph_title": "Flowchart", "hlsl": "", "functions": [], "math": []},
            1: {"graph_title": "Toon Ramp", "hlsl": "float t = saturate(dot(n, l));"},
        }
        text = compile_knowledge_doc(ctx, tmp_path / "output").read_text()
        assert "### Toon Ramp" in text
        assert "### Flowchart" not in text


    def test_code_derived_from_a_non_shader_graph_is_not_rendered(self, tmp_path):
        """Older jobs translated gameplay graphs to HLSL; export drops those by graph type."""
        ctx = _make_rich_context()
        ctx["node_graphs"] = {
            0: {"graph_title": "Debug Key Trigger", "graph_type": "other",
                "nodes": [{"id": "key", "label": "Key P"}], "mermaid": "graph LR\n  key[Key P]"},
            1: {"graph_title": "Toon Ramp", "graph_type": "shader_editor",
                "nodes": [{"id": "ramp", "label": "Color Ramp"}], "mermaid": "graph LR\n  ramp[Ramp]"},
        }
        ctx["shader_math"] = {
            0: {"graph_title": "Debug Key Trigger", "hlsl": "struct ImpulseCommand { float3 linear; };"},
            1: {"graph_title": "Toon Ramp", "hlsl": "float t = saturate(dot(n, l));"},
        }
        text = compile_knowledge_doc(ctx, tmp_path / "output").read_text()
        assert "ImpulseCommand" not in text
        assert "saturate(dot(n, l))" in text


class TestIsShaderGraph:
    def test_types(self):
        from visulize.work.schemas import is_shader_graph

        node = [{"id": "a"}]
        assert is_shader_graph({"graph_type": "shader_editor", "nodes": node})
        assert is_shader_graph({"graph_type": "Material_Graph", "nodes": node})
        assert is_shader_graph({"nodes": node}), "untyped results keep the old behaviour"
        assert not is_shader_graph({"graph_type": "flowchart", "nodes": node})
        assert not is_shader_graph({"graph_type": "geometry_nodes", "nodes": node})
        assert not is_shader_graph({"graph_type": "shader_editor", "nodes": []})
        assert not is_shader_graph(None)


class TestHasCode:
    def test_comments_and_blank_lines_are_not_code(self):
        from visulize.export.documents import _has_code

        assert not _has_code("")
        assert not _has_code(None)
        assert not _has_code("// only a note\n\n/* block\n * note */")

    def test_code_with_comments_is_code(self):
        from visulize.export.documents import _has_code

        assert _has_code("// sample the ramp\nfloat t = ramp.Sample(s, uv).r;")
        assert _has_code("#define STEPS 4")


class TestShaderMathSkillCrossRef:
    def test_skill_references_shader_code(self, tmp_path):
        """skill.md cross-references shader code when shader_math exists."""
        ctx = _make_rich_context()
        ctx["shader_math"] = {
            0: {
                "graph_title": "UV Distortion",
                "hlsl": "float x = 1;",
                "functions": [],
                "math": [],
                "section_index": 0,
            },
        }
        path = compile_skill_doc(ctx, tmp_path / "output")
        text = path.read_text()
        assert "shader code" in text.lower()


def test_build_references_section():
    from visulize.export.documents import build_references_section
    sources = [
        {"source_id": "abc", "source_type": "pdf", "title": 'A. Runions, "Space colonization algorithm," 2007.', "url": None},
        {"source_id": "def", "source_type": "video", "title": "Blender Tree Tutorial", "url": "https://youtube.com/watch?v=abc"},
    ]
    md = build_references_section(sources)
    assert "[1]" in md
    assert "[2]" in md
    assert "Runions" in md
    assert "[Online]" in md


def test_build_further_exploration_section():
    from visulize.export.documents import build_further_exploration_section
    deferred = [
        {"title": "Paper X", "url": "https://a.com", "score": 0.78, "defer_reason": "Below budget"},
        {"title": "Paper Y", "url": "https://b.com", "score": 0.65, "defer_reason": "Low relevance"},
    ]
    discovered = [
        {"title": "Weber & Penn 1995", "cited_by": "3 processed sources", "context": "Foundational model"},
    ]
    md = build_further_exploration_section(deferred, discovered)
    assert "Further Exploration" in md
    assert "Paper X" in md
    assert "Weber & Penn" in md
