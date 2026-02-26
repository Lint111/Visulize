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
        "compiled_summary": "Multi-paragraph overview of the entire video content...",
    },
    TaskType.EXTRACT_SKILL: {
        "_description": "Extract actionable skills from the compiled summary.",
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
