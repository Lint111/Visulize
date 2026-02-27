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
        "_prompt": (
            "Write concisely. frame_descriptions: 1 sentence each, max 20 words. "
            "section_topic: 5-8 words, name the TECHNIQUE not the activity. "
            "techniques_observed: short canonical names only (e.g., 'Voronoi Texture', not "
            "'Using Voronoi Texture node to create organic patterns'). "
            "NODE GRAPH DETECTION: For each frame, set contains_node_graph=true if "
            "it shows a visual node graph (Blender Geometry Nodes, Shader Editor, "
            "UE Blueprints, Houdini VOPs, Substance Designer, etc.). Set node_graph_type "
            "and node_graph_software accordingly. If no node graph, set contains_node_graph=false "
            "and leave type/software as null. "
            "FRAME SELECTION: You receive up to 10 candidate frames. Evaluate each for: "
            "(a) visual uniqueness — does it show something different from other frames? "
            "(b) transcript alignment — does it illustrate what is being discussed? "
            "(c) information density — does it contain readable text, parameters, or UI details? "
            "Select 3-5 best frames. Mark the rest for dropping with a reason."
        ),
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
                {
                    "description": "What this specific frame shows",
                    "contains_node_graph": False,
                    "node_graph_type": "geometry_nodes|shader_editor|blueprint|material_graph|other|null",
                    "node_graph_software": "Blender|Unreal|Houdini|Substance|null",
                }
            ],
            "techniques_observed": ["Technique name 1", "Technique name 2"],
            "selected_frames": [
                {
                    "frame_index": 0,
                    "keep": True,
                    "reason": "Shows unique node graph not in other frames",
                },
                {
                    "frame_index": 1,
                    "keep": False,
                    "reason": "Near-identical to frame 0, same viewport angle",
                },
            ],
        },
    },
    TaskType.ANALYZE_NODE_GRAPH: {
        "_description": "Analyze a node graph frame in detail and produce a mermaid diagram.",
        "_prompt": (
            "You are analyzing a high-resolution video frame showing a node graph. "
            "Produce an accurate mermaid flowchart diagram. "
            "STEPS: "
            "1. Identify all visible nodes by their title/label. "
            "2. Trace connections (noodles/wires) between node outputs and inputs. "
            "3. Identify the data flow direction (typically left-to-right). "
            "4. Note any grouped/framed nodes. "
            "5. For each node, identify key parameter values if readable. "
            "MERMAID SYNTAX (strict — diagrams WILL NOT RENDER if violated): "
            "- Use 'graph LR' for left-to-right flow. "
            "- Use descriptive node IDs: noise[Noise Texture] not A[Node]. "
            "- Label edges with socket names: A -->|Color| B "
            "- For multi-line node labels use <br/> NOT backslash-n: "
            "  noise[Noise Texture<br/>Scale: 5.0] "
            "- NEVER use backslash-n inside square brackets — it breaks the mermaid parser. "
            "- Use subgraph blocks for node groups/frames. "
            "- Avoid parentheses () inside square bracket labels — use <br/> instead. "
            "- Keep node IDs short alphanumeric with underscores: mix_rgb, noise_tex. "
            "- Be accurate to what is VISIBLE — do not invent nodes or connections. "
            "FIGURES: If you used crop_frame or composite_frame to create visual figures, "
            "list them in generated_figures with captions explaining what each shows."
        ),
        "graph_title": "Descriptive title for the node graph",
        "graph_type": "geometry_nodes|shader_editor|blueprint|material_graph|other",
        "software": "Software name",
        "mermaid": "```mermaid\ngraph LR\n  A[Node A] -->|output| B[Node B]\n```",
        "nodes": [
            {
                "id": "node_id",
                "label": "Node Label",
                "type": "input|output|transform|math|texture|group|other",
                "parameters": {"param": "value"},
            }
        ],
        "connections": [
            {
                "from_node": "node_id",
                "from_socket": "output socket name",
                "to_node": "node_id",
                "to_socket": "input socket name",
            }
        ],
        "data_flow_description": "1-2 sentence description of what this graph does",
        "generated_figures": [
            {
                "path": "path to generated figure",
                "caption": "What this figure shows",
                "purpose": "overview|detail|callout|comparison",
            }
        ],
    },
    TaskType.SUMMARIZE_TRANSCRIPT: {
        "_description": "Summarize the transcript section concisely.",
        "_prompt": (
            "Be extremely concise. The 'text' field must be 2-3 SHORT sentences (max 50 words total). "
            "key_points: 3-5 bullet points, each under 15 words. No filler phrases like "
            "'The instructor explains that' or 'This section covers'. "
            "Lead with the technique or concept, not the speaker's actions."
        ),
        "summary": {
            "text": "2-3 sentence summary of this section (max 50 words)",
            "key_points": ["Key point 1 (under 15 words)", "Key point 2"],
            "timestamp_range": [0.0, 30.0],
        },
    },
    TaskType.ANNOTATE_SECTION: {
        "_description": "Combine analysis + summary into annotated section data.",
        "_prompt": (
            "Combine the visual analysis and transcript summary into a structured annotation. "
            "Extract CONCRETE key_techniques — specific tool operations, settings, or methods taught. "
            "Provide an analytical section_title (5-8 words) that captures WHAT is taught, not 'The speaker discusses...' "
            "Do NOT just describe what happens — extract the actionable knowledge. "
            "key_techniques: use short canonical names (3-6 words each). No verbose descriptions. "
            "ANNOTATIONS: For each keyframe, identify 1-3 regions of interest and produce "
            "annotation entries. Highlight: UI panels being discussed, node graphs, parameter "
            "values, viewport features, or any region the transcript references. Use: "
            "- type='box' for UI panels, property editors, parameter groups "
            "- type='highlight' for specific values, node labels, important text "
            "- type='arrow' for data flow direction or sequence indicators "
            "Coordinates are pixel-relative to the frame (estimate from visual context). "
            "Every section should have at least 1 annotation per keyframe."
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
            "Synthesize ALL section annotations into a coherent overview. "
            "WRITING RULES (strict): "
            "- Total length: 150-250 words MAX. "
            "- Use 2-3 SHORT paragraphs (3-4 sentences each). "
            "- First paragraph: what the video teaches and why it matters. "
            "- Second paragraph: the key techniques and progression. "
            "- Optional third paragraph: notable workflow tips or production advice. "
            "- No filler. No 'The instructor demonstrates'. Lead with the technique. "
            "- Be analytical — explain WHY techniques are used, not just THAT they are used."
        ),
        "compiled_summary": "2-3 short paragraphs, 150-250 words total",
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
            "Do NOT just describe — extract concrete, actionable knowledge. "
            "WRITING RULES: "
            "- Skill descriptions: 1 sentence, max 20 words. "
            "- Technique bullets: short canonical form (e.g., 'Voronoi Texture (Scale 1, Detail 0.5)'). "
            "- Principle descriptions: 1-2 sentences, tool-agnostic. "
            "- No filler words or verbose explanations."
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
    TaskType.EXTRACT_OPERATIONS: {
        "_description": "Extract atomic operations needed to reproduce the tutorial workflow.",
        "_prompt": (
            "From the skill tree and section evidence, extract every ATOMIC OPERATION "
            "the viewer would need to perform to reproduce what was taught. "
            "Operations are domain-specific actions (UI interactions, tool operations, "
            "parameter adjustments, mode switches). Group by category. "
            "For each operation, specify required parameters with types. "
            "Then define 'sequences' — ordered lists of operations that implement "
            "each core skill from the skill tree, with concrete parameter bindings. "
            "For each operation, ALSO provide an 'abstract' sub-object with a domain-agnostic "
            "name, description, generic category, and generic parameter descriptions. The abstract "
            "should describe what this operation does in terms applicable to ANY tool in the same "
            "class (e.g., 'add_shader_node' in Blender → 'add_node_to_graph' applicable to "
            "Houdini/Unreal/Substance). Similarly, each sequence gets an 'abstract' describing "
            "the workflow pattern independent of the specific tool. Provide 'abstract_categories' "
            "mapping each domain category to its generic equivalent with a rationale."
        ),
        "domain": "Software name and version",
        "abstract_categories": [
            {
                "domain": "material_shader",
                "abstract": "graph_editing",
                "rationale": "Shader node graphs are a specific case of visual dataflow programming",
            }
        ],
        "operation_categories": [
            "scene_interaction", "object_manipulation", "ui_navigation",
            "property_edit", "mode_switch", "topology_operation",
            "material_shader", "timeline_animation", "file_operation",
        ],
        "operations": [
            {
                "id": "op_001",
                "name": "operation_name",
                "category": "category_from_list_above",
                "parameters": {
                    "param_name": {
                        "type": "string|number|boolean|enum|object_reference",
                        "required": True,
                        "values": ["for enum type only"],
                        "default": "optional default",
                    }
                },
                "description": "What this operation does",
                "ui_path": "Menu > Submenu > Action (if applicable)",
                "abstract": {
                    "name": "domain_agnostic_operation_name",
                    "description": "What this does in any tool of this class",
                    "category": "generic_category",
                    "parameters": {
                        "param_name": "generic description of what this parameter controls",
                    },
                },
            }
        ],
        "sequences": [
            {
                "name": "Sequence name matching a skill tree entry",
                "skill_ref": "s1",
                "from_sections": [0, 1],
                "steps": ["op_001", "op_002"],
                "bindings": {
                    "op_001.param_name": "concrete_value",
                },
                "abstract": {
                    "name": "Domain-agnostic workflow name",
                    "description": "What this workflow achieves in any similar tool",
                    "workflow_pattern": "graph_construction|mesh_modeling|animation_setup|scene_layout|...",
                },
            }
        ],
    },
    TaskType.CONSOLIDATE_TOPICS: {
        "_description": "Consolidate the auto-matched topic index — merge semantically identical topics the heuristics missed.",
        "_prompt": (
            "Review the auto-matched topic index. The 'topic_clusters' field groups topics "
            "with high word overlap — use these as merge hints. For each cluster, confirm "
            "or reject the merge and pick the best canonical name. Then review remaining "
            "unclustered topics for any semantic duplicates the heuristic missed. "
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


def validate_result(task_type, result: dict) -> list[str]:
    """Validate a result dict against its schema. Returns list of error/warning strings."""
    schema = RESULT_SCHEMAS.get(task_type)
    if schema is None:
        return []

    errors = []
    required_keys = [k for k in schema if not k.startswith("_")]

    if not result:
        errors.append(f"Result is empty — expected keys: {required_keys}")
        return errors

    for key in required_keys:
        if key not in result:
            errors.append(f"Missing required field '{key}'")
        elif isinstance(schema[key], list) and isinstance(result[key], list) and len(result[key]) == 0:
            errors.append(f"Field '{key}' is an empty list — expected content")

    return errors
