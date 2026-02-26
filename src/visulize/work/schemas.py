"""Expected result schemas for each task type.

These schemas are included in task context under ``result_schema`` so that
agents know what JSON structure to return.  The export code in
``visulize.export.documents`` also uses normalization functions to handle
variations, but providing the schema upfront reduces mismatches.
"""

from __future__ import annotations

from visulize.work.models import TaskType


RESULT_SCHEMAS: dict[str, dict] = {
    TaskType.REFINE_SCENES: {
        "_description": "Split a rough video chunk into logical sub-sections.",
        "sections": [
            {
                "transcript": "Transcript text for this sub-section",
                "timestamp_range": [0.0, 30.0],
                "frame_paths": [
                    "IMPORTANT: distribute the parent frame_paths among sub-sections. "
                    "Each sub-section should reference the frame(s) most relevant to it."
                ],
            }
        ],
    },
    TaskType.ANALYZE_FRAMES: {
        "_description": "Analyze video frames and produce structured visual analysis.",
        "analysis": {
            "description": "1-2 sentence description of what the frames show",
            "section_topic": "Short title for this section (5-8 words)",
            "annotations": [
                {
                    "type": "box|arrow|highlight",
                    "x": 0, "y": 0, "w": 100, "h": 100,
                    "label": "descriptive label",
                    "color": "red|green|blue|yellow|cyan",
                }
            ],
            "frame_descriptions": [
                {"description": "What this specific frame shows"}
            ],
            "techniques_observed": ["Technique name 1", "Technique name 2"],
        },
    },
    TaskType.SUMMARIZE_TRANSCRIPT: {
        "_description": "Summarize the transcript section concisely.",
        "summary": {
            "text": "2-3 sentence summary of this section",
            "key_points": ["Key point 1", "Key point 2"],
            "timestamp_range": [0.0, 30.0],
        },
    },
    TaskType.ANNOTATE_SECTION: {
        "_description": "Combine analysis + summary into annotated section data.",
        "_prompt": (
            "Combine the visual analysis and transcript summary into a structured annotation. "
            "Extract CONCRETE key_techniques — specific tool operations, settings, or methods taught. "
            "Provide an analytical section_title (5-8 words) that captures WHAT is taught, not 'The speaker discusses...' "
            "Do NOT just describe what happens — extract the actionable knowledge."
        ),
        "section_title": "Short descriptive title for this section",
        "key_techniques": ["Technique 1", "Technique 2"],
        "annotations": [
            {
                "type": "box|arrow|highlight",
                "x": 0, "y": 0, "w": 100, "h": 100,
                "label": "label", "color": "green",
            }
        ],
    },
    TaskType.COMPILE_SUMMARY: {
        "_description": "Synthesize all sections into a coherent overview.",
        "_prompt": (
            "Synthesize ALL section annotations into a coherent multi-paragraph overview. "
            "Structure: (1) what the video teaches and why, (2) the progression of topics, "
            "(3) key techniques and tools used. Be analytical, not descriptive — "
            "explain WHY techniques are used, not just THAT they are used."
        ),
        "compiled_summary": "Multi-paragraph overview of the entire video content...",
    },
    TaskType.EXTRACT_SKILL: {
        "_description": "Extract actionable skills from the compiled summary.",
        "_prompt": (
            "Extract a structured skill tree from the compiled summary. "
            "Each core_skill should be a distinct learnable capability with specific techniques. "
            "List concrete steps (not vague descriptions). "
            "transferable_concepts should be tool-agnostic principles that apply beyond this specific software."
        ),
        "skill_name": "Name of the primary skill taught",
        "skill_category": "Category (e.g., 3D Art, Programming)",
        "difficulty": "beginner|intermediate|advanced",
        "software": ["Tool 1"],
        "prerequisites": ["Prerequisite 1"],
        "skill_tree": {
            "core_skills": [
                {
                    "id": "s1",
                    "name": "Skill name",
                    "description": "What this skill covers",
                    "techniques": ["Technique 1"],
                    "section_refs": [0, 100, 200],
                }
            ],
            "optimization_skills": [
                {
                    "name": "Optimization name",
                    "description": "What it optimizes",
                    "techniques": ["Technique 1"],
                }
            ],
        },
        "steps": ["Step 1: action...", "Step 2: action..."],
        "transferable_concepts": ["Concept applicable beyond this tool"],
    },
    TaskType.ABSTRACT_KNOWLEDGE: {
        "_description": "Extract tool-agnostic principles from the specific skill.",
        "_prompt": (
            "Extract tool-agnostic principles from the specific skills. "
            "Each core_principle should describe a general technique or pattern, NOT a tool-specific operation. "
            "Provide evidence linking each principle to specific sections. "
            "design_patterns should be reusable approaches. "
            "optimization_strategies should include explicit tradeoffs."
        ),
        "core_principles": [
            {
                "name": "Principle name",
                "description": "Tool-agnostic description",
                "evidence": [
                    {"section_index": 0, "technique": "How it appears in the video"}
                ],
                "generalized_applications": ["Application in domain X"],
            }
        ],
        "design_patterns": [
            {
                "name": "Pattern name",
                "description": "When and why to use this pattern",
                "example": "Concrete example from the video",
            }
        ],
        "optimization_strategies": [
            {
                "name": "Strategy name",
                "description": "What it optimizes",
                "tradeoff": "What you trade off",
            }
        ],
    },
    TaskType.EXTRACT_KNOWLEDGE: {
        "_description": "Extract both actionable skills AND tool-agnostic principles in one pass.",
        "_prompt": (
            "Produce BOTH a structured skill tree AND abstracted principles from the compiled summary. "
            "The 'skill' section should contain learnable capabilities with techniques. "
            "The 'abstract' section should contain tool-agnostic principles with evidence. "
            "Do NOT just describe — extract concrete, actionable knowledge."
        ),
        "skill": {
            "skill_name": "Name of the primary skill taught",
            "skill_category": "Category",
            "difficulty": "beginner|intermediate|advanced",
            "software": ["Tool 1"],
            "prerequisites": ["Prerequisite 1"],
            "skill_tree": {
                "core_skills": [
                    {
                        "id": "s1",
                        "name": "Skill name",
                        "description": "What this skill covers",
                        "techniques": ["Technique 1"],
                        "section_refs": [0, 100],
                    }
                ],
                "optimization_skills": [],
            },
            "steps": ["Step 1: action..."],
            "transferable_concepts": ["Concept 1"],
        },
        "abstract": {
            "core_principles": [
                {
                    "name": "Principle name",
                    "description": "Tool-agnostic description",
                    "evidence": [{"section_index": 0, "technique": "How it appears"}],
                    "generalized_applications": ["Application 1"],
                }
            ],
            "design_patterns": [
                {"name": "Pattern", "description": "When to use", "example": "Example"}
            ],
            "optimization_strategies": [
                {"name": "Strategy", "description": "What it optimizes", "tradeoff": "Tradeoff"}
            ],
        },
    },
    TaskType.CONSOLIDATE_TOPICS: {
        "_description": "Consolidate the auto-matched topic index — merge semantically identical topics the heuristics missed.",
        "_prompt": (
            "Review the auto-matched topic index. For each entry, decide if it should be "
            "merged with another topic (semantically identical but different wording). "
            "Assign a category to each: 'node' (specific tool/node name), 'modifier' "
            "(processing step), 'technique' (method/approach), 'workflow' (multi-step process), "
            "'principle' (abstract concept). Return the consolidated index."
        ),
        "auto_matched_index": "dict — the heuristic-matched topic index entries",
        "unmatched_techniques": ["technique strings that created brand-new topics"],
        "all_sections": [
            {
                "section_index": 0,
                "section_title": "Title for context",
                "techniques": ["technique list for context"],
            }
        ],
        "consolidated_index": {
            "<canonical_name>": {
                "category": "node|modifier|technique|workflow|principle",
                "variants": ["variant 1", "variant 2"],
                "sections": [0, 1],
                "merged_from": [],
            }
        },
        "merge_log": [
            {"merged": ["topic_a", "topic_b"], "into": "canonical", "reason": "semantically identical"}
        ],
    },
    TaskType.COMPILE_DOCUMENTS: {
        "_description": (
            "Final compilation stage. The server generates documents from "
            "the task context automatically. Return a simple acknowledgment."
        ),
        "status": "complete",
    },
}


def get_schema(task_type: str) -> dict | None:
    """Return the result schema for a task type, or None if not defined."""
    return RESULT_SCHEMAS.get(task_type)
