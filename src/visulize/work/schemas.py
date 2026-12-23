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
            "CODE BLOCK DETECTION: For each frame, set contains_code_block=true if "
            "it shows source code, terminal commands, or code snippets (IDE, text editor, "
            "terminal, slides, code overlays). Set code_language to the detected programming "
            "language and code_context to a brief description of what the code does. "
            "If no code visible, set contains_code_block=false and leave language/context as null. "
            "EQUATION DETECTION: For each frame, set contains_equation=true if it shows "
            "a mathematical formula, equation, or derivation (handwritten, typeset, or "
            "slide content). Diagrams, charts and numbers in a UI are not equations. "
            "Set equation_topic to describe what the equation represents. "
            "If no equation visible, set contains_equation=false and leave topic as null. "
            "FRAME SELECTION: You receive up to 10 candidate frames. Evaluate each for: "
            "(a) visual uniqueness — does it show something different from other frames? "
            "(b) transcript alignment — does it illustrate what is being discussed? "
            "(c) information density — does it contain readable text, parameters, or UI details? "
            "Select 3-5 best frames. Mark the rest for dropping with a reason. "
            "ANNOTATIONS: For each KEPT frame, produce 1-3 region annotations highlighting "
            "the most important area (UI panel, node graph, parameter values, viewport feature). "
            "Each annotation MUST have a frame_index matching its frame's position in the list. "
            "Use NORMALIZED coordinates (0.0-1.0 range, where 0.0 is top/left and 1.0 is bottom/right). "
            "Think in fractions: 'the node editor takes up the left 60% of the frame' → x=0.0, w=0.6. "
            "Skip annotations for frames showing only talking heads or generic landscapes."
        ),
        "analysis": {
            "description": "1-2 sentence description of what the frames show",
            "section_topic": "Short title for this section (5-8 words)",
            "annotations": [
                {
                    "frame_index": 0,
                    "type": "box|arrow|highlight",
                    "x": 0.05, "y": 0.1, "w": 0.55, "h": 0.8,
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
                    "contains_code_block": False,
                    "code_language": "python|javascript|glsl|hlsl|bash|cpp|csharp|other|null",
                    "code_context": "Brief description of what the code does|null",
                    "contains_equation": False,
                    "equation_topic": "What the equation represents|null",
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
            "GRAPH TYPE: use shader_editor or material_graph ONLY for graphs that compute "
            "surface/pixel/vertex values (Blender shader editor, UE material editor, Substance "
            "Designer). Use flowchart for process, pipeline, approval, state or hierarchy diagrams "
            "(boxes and arrows that describe steps or structure rather than computation). "
            "FIGURES: If you used crop_frame or composite_frame to create visual figures, "
            "list them in generated_figures with captions explaining what each shows."
        ),
        "graph_title": "Descriptive title for the node graph",
        "graph_type": "geometry_nodes|shader_editor|blueprint|material_graph|flowchart|other",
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
    TaskType.DERIVE_SHADER_MATH: {
        "_description": "Derive engine-agnostic HLSL shader code and LaTeX math from a node graph structure.",
        "_prompt": (
            "You are translating a visual node graph into engine-agnostic HLSL shader code and LaTeX math formulas. "
            "You receive structured data: a list of nodes (with types and parameters) and connections between them. "
            "STEPS: "
            "1. Trace the data flow from inputs to outputs using the connections list. "
            "2. Translate each node into its HLSL equivalent operation (e.g., Lerp node → lerp(), "
            "   Multiply node → a * b, Component Mask R,G → .rg, SceneTexture → texture.Sample()). "
            "3. Compose a complete HLSL code block implementing the full graph. Use standard HLSL types "
            "   (float, float2, float3, float4, Texture2D, SamplerState). "
            "4. Break the code into named functions when the graph has logical sub-operations. "
            "5. For each core mathematical concept, write a LaTeX formula with variable definitions. "
            "HLSL GUIDELINES: "
            "- Write portable HLSL that works in any engine (Unity, UE, custom). "
            "- Use Texture2D.Sample(SamplerState, float2 uv) for texture reads. "
            "- Use standard intrinsics: lerp, saturate, clamp, ceil, dot, normalize, mul. "
            "- Name parameters descriptively (intensity, fadeAmount, not param1). "
            "- Do NOT use engine-specific APIs (no UE material functions, no Unity macros). "
            "LATEX GUIDELINES: "
            "- Express the core math concept, not every line of code. "
            "- Use \\mathbf{} for vectors, plain italic for scalars. "
            "- Include a variables table mapping symbols to meanings. "
            "- Focus on the key insight (e.g., UV distortion is uv' = uv + N_rg * k). "
            "NOTHING TO DERIVE: if the nodes do not compute values a shader could evaluate "
            "(a process flowchart, a hierarchy, gameplay logic), return hlsl as an empty string "
            "and functions and math as empty lists. Never write placeholder code, and never put "
            "an explanation of why there is no code inside the hlsl field."
        ),
        "graph_title": "Title carried from source node graph",
        "hlsl": "// Complete HLSL implementation of the node graph\nfloat2 offset = normalMap.Sample(s, worldUV).rg * intensity;",
        "functions": [
            {
                "name": "FunctionName",
                "signature": "float3 FunctionName(Texture2D tex, SamplerState s, float2 uv, float param)",
                "body": "// Function body\nreturn tex.Sample(s, uv) * param;",
                "description": "What this function does",
            }
        ],
        "math": [
            {
                "concept": "Name of the mathematical concept",
                "latex": "\\mathbf{uv'} = \\mathbf{uv} + \\mathbf{N}_{rg} \\cdot k",
                "variables": {
                    "symbol": "meaning",
                },
            }
        ],
        "section_index": 0,
    },
    TaskType.EXTRACT_CODE_BLOCKS: {
        "_description": "Extract code blocks from flagged video frames using OCR and transcript cross-referencing.",
        "_prompt": (
            "You are extracting code shown in video tutorial frames. "
            "For each flagged frame: "
            "1. Read the code visible in the frame (use OCR / visual analysis). "
            "2. Cross-reference with the transcript to fill in partially visible code. "
            "3. Identify the programming language from syntax and context. "
            "4. Determine if the code block is complete or cut off at edges. "
            "5. Add context about what the code does and when it's used. "
            "If the transcript mentions code not visible in frames, include it with source='transcript'. "
            "Prefer accuracy over completeness — mark incomplete code as complete=false rather than guessing. "
            "Format code with proper indentation. Remove line numbers if present in the frame."
        ),
        "code_blocks": [
            {
                "code": "The actual code text, properly formatted with indentation",
                "language": "python|javascript|glsl|hlsl|bash|cpp|csharp|other",
                "source": "visual|transcript|both",
                "context": "What this code does / when it's used",
                "frame_index": 0,
                "timestamp": 125.5,
                "complete": True,
            }
        ],
        "summary": "Brief description of code patterns in this section",
    },
    TaskType.EXTRACT_EQUATIONS: {
        "_description": "Extract mathematical formulas from frames or text and render as LaTeX.",
        "_prompt": (
            "You are extracting mathematical equations, formulas, algorithms, and "
            "mathematical derivations. Sources may be video frames OR text transcripts. "
            "For each equation found: "
            "1. If from a frame: read the equation/formula visible in the image. "
            "   If from text: parse the mathematical notation from the transcript. "
            "2. Render in standard LaTeX notation (\\frac, \\sum, \\nabla, etc.). "
            "3. Name the equation and describe what it represents. "
            "4. List all variables with their meanings. "
            "5. Mark incomplete equations as complete=false. "
            "6. For algorithms/pseudocode, render using \\begin{algorithm} or "
            "   \\begin{algorithmic} environments with \\State, \\If, \\For, etc. "
            "For handwritten equations, transcribe carefully. "
            "Use display math style (suitable for $$ delimiters). "
            "TEXT SOURCE: When 'transcript' is provided and 'flagged_frames' is empty, "
            "extract the mathematics the speaker actually states — equations, inequalities, "
            "recurrences, complexity bounds, algorithm pseudocode, and formal definitions. "
            "ONLY REAL MATH: record an equation only when the frame or speaker gives one. "
            "Do not turn prose into notation: schedules, durations, counts, lists of options, "
            "workflows and qualitative relationships are not equations, even if they mention "
            "numbers. An empty equations list is a correct answer when the section has no math."
        ),
        "equations": [
            {
                "latex": "A(\\mathbf{x}) = \\sum_i A_i \\frac{m}{\\rho_i} W(\\|\\mathbf{x} - \\mathbf{x}_i\\|, h)",
                "name": "Equation name or title",
                "description": "What this equation represents",
                "variables": {"A_i": "property at particle i", "m": "mass"},
                "frame_index": 0,
                "complete": True,
            }
        ],
        "summary": "Brief description of mathematical content in this section",
    },
    TaskType.SUMMARIZE_TRANSCRIPT: {
        "_description": "Summarize the transcript section concisely.",
        "_prompt": (
            "Be extremely concise. The 'text' field must be 2-3 SHORT sentences (max 50 words total). "
            "key_points: 3-5 bullet points, each under 15 words. No filler phrases like "
            "'The instructor explains that' or 'This section covers'. "
            "Lead with the technique or concept, not the speaker's actions. "
            "MATH & ALGORITHM DETECTION: Scan the transcript text for mathematical "
            "equations, formulas, algorithms, or pseudocode. Set contains_equations=true "
            "if ANY of the following appear: inline/display math notation, variable "
            "definitions with formulas, algorithm steps, complexity analysis, or "
            "mathematical derivations. Step-by-step workflows, production schedules, "
            "and numbers quoted as facts (sizes, durations, counts) are not math. Set equation_topics to a short list of what "
            "the math covers (e.g. ['L-system growth function', 'branch angle distribution']). "
            "If no math content, set contains_equations=false and equation_topics=[]."
        ),
        "summary": {
            "text": "2-3 sentence summary of this section (max 50 words)",
            "key_points": ["Key point 1 (under 15 words)", "Key point 2"],
            "timestamp_range": [0.0, 30.0],
        },
        "contains_equations": False,
        "equation_topics": ["Topic of equation or algorithm found in text"],
    },
    TaskType.ANNOTATE_SECTION: {
        "_description": "Combine analysis + summary into annotated section data.",
        "_prompt": (
            "Combine the visual analysis and transcript summary into a structured annotation. "
            "Extract CONCRETE key_techniques — specific tool operations, settings, or methods taught. "
            "SECTION TITLE: Must be 5-8 words that capture WHAT is taught. "
            "MUST include the timestamp range in parentheses, e.g. 'Noise Displacement Setup (0:30-1:48)'. "
            "Do NOT use 'The speaker discusses...' — name the technique directly. "
            "key_techniques: use short CANONICAL names only (3-6 words each, Title Case). "
            "Do NOT list synonyms or ad-hoc descriptive variations of the same concept. "
            "Each technique name should appear ONCE. If the same concept has multiple names, "
            "pick the most precise canonical form and discard the rest. "
            "Non-technical content (credits, community promotions, subscribe prompts) should NOT "
            "be listed as techniques. "
            "NON-TECHNICAL SECTIONS: If this section contains NO actionable technique "
            "(only announcements, schedule, community content, patron updates), prefix "
            "the section_title with '[META] '. "
            "ANNOTATION PRECISION: Each bounding box must target a SPECIFIC UI element "
            "(tool panel, parameter field, mesh region, menu item) — never 'the viewport'. "
            "Maximum box area: 40% of frame (w * h <= 0.4 in normalized coords). "
            "If the relevant region is larger, use MULTIPLE smaller boxes. "
            "COLOR CODING: cyan = tool/action being used, yellow = parameter/value being set, "
            "green = result/output of the operation. "
            "TRANSITION: Write one sentence explaining how this section builds on or "
            "transitions from the previous section. For the first section (section 0), "
            "leave transition_from_previous as an empty string. "
        ),
        "section_title": "Short descriptive title for this section",
        "key_techniques": ["Technique 1", "Technique 2"],
        "transition_from_previous": "One sentence: how this section builds on or transitions from the previous section's work. Empty string for section 0.",
    },
    TaskType.COMPILE_SUMMARY: {
        "_description": "Synthesize all sections into a coherent overview.",
        "_prompt": (
            "Synthesize ALL section annotations into a coherent overview. "
            "If your context contains 'distilled_chunks' instead of raw 'sections', "
            "use the distilled chunks as your primary input — they are pre-condensed "
            "summaries of section groups with key techniques and parameters preserved. "
            "WRITING RULES (strict): "
            "- Total length: 150-250 words MAX. "
            "- Use 2-3 SHORT paragraphs (3-4 sentences each). "
            "- First paragraph: what the video teaches and why it matters. "
            "- Second paragraph: the key techniques and progression. "
            "- Optional third paragraph: notable workflow tips or production advice. "
            "- No filler. No 'The instructor demonstrates'. Lead with the technique. "
            "- Be analytical — explain WHY techniques are used, not just THAT they are used. "
            "CRITICAL: You MUST write an actual substantive summary. NEVER return placeholder "
            "text like 'No summary available' or empty strings. If the section data is sparse, "
            "synthesize from whatever techniques and topics are present."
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
            "If your context contains 'distilled_chunks' instead of raw 'sections', "
            "use the distilled chunks as your primary input — they are pre-condensed "
            "summaries of section groups with key techniques and parameters preserved. "
            "The 'skill' section should contain learnable capabilities with techniques. "
            "The 'abstract' section should contain tool-agnostic principles with evidence. "
            "Do NOT just describe — extract concrete, actionable knowledge. "
            "WRITING RULES: "
            "- Skill descriptions: 1 sentence, max 20 words. "
            "- Technique bullets: short canonical form (e.g., 'Voronoi Texture (Scale 1, Detail 0.5)'). "
            "- Principle descriptions: 1-2 sentences, tool-agnostic. "
            "- No filler words or verbose explanations. "
            "For each skill, write a 'how_to' field: 2-3 sentences explaining concrete "
            "implementation steps. Include specific function signatures, data structures, "
            "or parameter values from the video. Do NOT repeat the description — how_to "
            "should answer 'how do I build this?' while description answers 'what is this?'. "
            "GROUNDING: Everything must come from the video. Never invent example projects, "
            "names, numbers, or settings. When the video is a talk or discussion rather than a "
            "tool walkthrough, write how_to as the method in words, with no made-up values. "
            "NAMED EXAMPLES: Keep the video's own named examples (real objects, works, products, "
            "people, case studies) in principle evidence and in design-pattern 'example' fields, "
            "stated with the specific detail that makes the point, e.g. 'Strv 103: low-profile "
            "requirement plus weak gun stabilisation led to a turretless hull'. Prefer the "
            "video's example over a generic one. "
            "APPLICATIONS: 'generalized_applications' are uses within the video's subject area "
            "and the crafts a practitioner of it would apply the principle to. Do not list "
            "unrelated industries or business processes."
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
                        "how_to": "2-3 sentences: concrete implementation steps with function signatures, data structures, or parameter values",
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
            "CATEGORY RULES: Choose categories that match the ACTUAL nature of the operation: "
            "- 'topology_operation': ONLY for operations that change mesh topology (add/remove vertices, edges, faces). "
            "  Noise evaluation, simulation logic, scalar field operations are NOT topology operations. "
            "- 'material_shader': ONLY for material/shader creation and editing. "
            "  In node-graph tools (Blender Geometry Nodes, Houdini VOPs), use 'node_graph' instead. "
            "- 'simulation_operation': for particle simulation, physics, procedural generation logic. "
            "- 'field_operation': for scalar/vector field operations (noise sampling, gradient computation). "
            "- 'node_graph': for visual dataflow graph operations (add node, connect, set parameter). "
            "BINDING RULES: When a sequence uses the SAME operation ID multiple times, "
            "you MUST disambiguate bindings with array indexing. Example: if op_006 appears "
            "3 times in steps, use 'op_006[0].param', 'op_006[1].param', 'op_006[2].param'. "
            "Each invocation MUST have its own complete set of bindings. "
            "GROUNDING (overrides every other rule here): Extract only operations the video "
            "demonstrates on screen or instructs the viewer to perform. Never invent entities, "
            "example projects, names, dimensions, or settings. A talk, lecture, or discussion "
            "that teaches ideas without tool actions has NO operations: return empty "
            "'operations' and 'sequences' lists and describe the subject in 'domain'. "
            "Principles and advice are not operations. "
            "COMPLETENESS: Every defined operation MUST appear in at least one sequence. "
            "If an operation is not used by any sequence, either add it to a sequence or remove it. "
            "Every binding value MUST match the parameter's declared type (number for number "
            "params, string for string params) and MUST be a value stated or shown in the video. "
            "When the video gives no value for a parameter, leave that binding out. NEVER use "
            "descriptive phrases like 'arbitrary angle' and never fill in a made-up value. "
            "For each operation, ALSO provide an 'abstract' sub-object with a domain-agnostic "
            "name, description, generic category, and generic parameter descriptions. The abstract "
            "should describe what this operation does in terms applicable to ANY tool in the same "
            "class (e.g., 'add_shader_node' in Blender → 'add_node_to_graph' applicable to "
            "Houdini/Unreal/Substance). Similarly, each sequence gets an 'abstract' describing "
            "the workflow pattern independent of the specific tool. Provide 'abstract_categories' "
            "mapping each domain category to its generic equivalent with a rationale. "
            "Use CONSISTENT abstract category names across all domains: "
            "'entity_management' (not 'entity_manipulation'), 'parameter_configuration' (not "
            "'parameter_adjustment'), 'mesh_construction' (not 'mesh_topology_editing'). "
            "ATOMICITY: Split compound actions into atomic operations, but do not pad the list: "
            "the count reflects what the video shows, and zero is correct for a talk."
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
            "simulation_operation", "field_operation", "node_graph",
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
    TaskType.EXTRACT_SECTION_OPERATIONS: {
        "_description": "Extract atomic operations from a single section.",
        "_prompt": (
            "Focus ONLY on concrete actions taken in this section. Ignore descriptions, "
            "knowledge, principles, and narrative. For each action the viewer performs: "
            "identify the operation name, category, parameters, and order. "
            "An operation is a discrete UI interaction or tool action. "
            "Return ONLY operations actually demonstrated — not implied or mentioned. "
            "Use consistent operation naming: lowercase_with_underscores. "
            "Each operation needs: id (op_NNN), name, category, parameters with types, "
            "and a 1-sentence description. Also define the local sequence of operations "
            "for this section with concrete parameter bindings. "
            "CONTEXT AWARENESS: Check 'known_operations' in your context — these operations were already "
            "identified in prior sections. REUSE existing operation names when the action matches. "
            "Only define truly new operations not covered by existing ones. This ensures consistent "
            "naming across all sections. "
            "FILTERING: Do NOT extract meta-operations: undo, redo, viewport navigation (pan/zoom/orbit), "
            "reference browsing, visual inspection, file save. Only extract domain-specific tool actions."
        ),
        "section_index": 0,
        "operations": [
            {
                "id": "op_001",
                "name": "operation_name",
                "category": "category",
                "parameters": {"param": {"type": "string|number|boolean|enum", "required": True}},
                "description": "What this operation does",
            }
        ],
        "sequence": {
            "steps": [
                {"op": "op_001", "bindings": {"param": "value"}, "note": "What this step does"},
                {"op": "op_002", "bindings": {"param": "value"}, "note": "What this step does"},
            ],
        },
        "domain_hint": "Software or tool used in this section",
    },
    TaskType.CONSOLIDATE_OPERATIONS: {
        "_description": "Merge per-section operations into a unified operations manifest.",
        "_prompt": (
            "Merge the per-section operation extractions into a single unified manifest. "
            "DEDUPLICATION: Many sections will define the same operation (e.g., 'add_node') — "
            "merge duplicates by matching on name+category, keeping the most complete parameter set. "
            "Assign final sequential IDs (op_001, op_002, ...). In each operation's 'merged_from', "
            "list the 'pre_merged_operations' ids it replaces. Keep the pre-merged parameter "
            "names where you can: steps keep their original bindings. When merged operations "
            "name the same parameter differently, or you rename one, map every old name to its "
            "final name in 'parameter_renames'. Mark a parameter required only when every merged "
            "operation has it. "
            "SEQUENCES: Build cross-section sequences that implement each skill from the skill tree. "
            "'section_operations' gives each section's operation order (pre-merged ids). For each "
            "sequence, list in 'from_sections' the sections whose steps make it up, in order, and "
            "in 'operations' the final operation ids that belong to this sequence's technique. "
            "Do NOT write steps: the server copies the listed sections' steps of those operations "
            "into the sequence with their original bindings, mapped to your operation ids through "
            "'merged_from'. A section often covers several techniques, so list only the operations "
            "that implement this sequence's skill; a section's other operations go in the "
            "sequences for their own skills. "
            "Put every section that has operations into at least one sequence. "
            "ABSTRACTS: For each operation and sequence, add domain-agnostic abstractions. "
            "Use consistent abstract categories: 'entity_management', 'parameter_configuration', "
            "'mesh_construction', 'graph_editing', etc. "
            "FILTERING: Remove meta-operations that are not domain-specific: undo, redo, viewport "
            "navigation, reference browsing, visual inspection, file save/open. These are UI mechanics, "
            "not reproducible operations. "
            "Filtered operations are simply left out of 'operations'; their steps are dropped. "
            "MERGE HINTS: The 'operation_clusters' field groups operations with similar names — use these "
            "as merge hints. Confirm or reject each cluster. "
            "COMPLETENESS: Preserve ALL domain-specific operations, even from low-frequency sections. "
            "Operations appearing in only 1-2 sections are still valid if they represent real tool actions."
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
            "simulation_operation", "field_operation", "node_graph",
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
                "merged_from": ["op_003", "op_017"],
                "parameter_renames": {"old_param_name": "param_name"},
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
                "operations": ["op_001", "op_004"],
                "abstract": {
                    "name": "Domain-agnostic workflow name",
                    "description": "What this workflow achieves in any similar tool",
                    "workflow_pattern": "graph_construction|mesh_modeling|animation_setup|scene_layout|...",
                },
            }
        ],
    },
    TaskType.GENERATE_VARIANTS: {
        "_description": "Generate focused frame variants using visual tools for deeper analysis.",
        "_prompt": (
            "Create focused visual variants of the keyframes for this section using the available "
            "visual tools. The goal is to isolate regions of interest for more detailed analysis. "
            "TOOLS AVAILABLE: "
            "- crop_frame(frame_path, x, y, w, h): Crop to a specific region "
            "- grid_split_frame(frame_path, rows, cols): Split into grid tiles "
            "- annotate_frame(frame_path, annotations): Draw boxes/arrows/highlights on frame "
            "- composite_frame(frame_path, operations): Chain multiple operations "
            "STRATEGY: "
            "1. Review each keyframe and its annotations from the annotate_section result. "
            "2. For frames with node graphs or dense UI: use grid_split_frame(2,2) to create "
            "   4 quadrant tiles for detailed inspection. "
            "3. For frames with specific annotated regions: use crop_frame to isolate each "
            "   region of interest (parameter panels, node clusters, viewport details). "
            "4. For frames showing important values: use annotate_frame to add numbered "
            "   callouts highlighting key parameters, settings, or UI elements. "
            "5. Create at least 1 variant per keyframe, up to 4 variants per keyframe. "
            "Return the list of all generated variant paths with descriptions of what each shows. "
            "PRIORITY RULES: "
            "6. For frames showing important parameter values or settings: MUST generate a "
            "   crop_frame isolating the parameter panel (Channel Box, Properties, Node Editor). "
            "7. For frames with dense UI or important techniques: MUST generate an annotate_frame "
            "   variant with numbered callouts pointing to specific elements. "
            "8. For node graph frames: MUST generate a crop_frame isolating the graph panel. "
        ),
        "variants": [
            {
                "source_frame": "path to original keyframe",
                "variant_path": "path to generated variant",
                "variant_type": "crop|grid_tile|annotated|composite",
                "description": "What this variant shows / focuses on",
                "region": {
                    "x": 0, "y": 0, "w": 100, "h": 100,
                    "_note": "Only for crop variants — the region extracted",
                },
            }
        ],
    },
    TaskType.ANALYZE_VARIANT: {
        "_description": "Perform focused analysis on a single frame variant.",
        "_prompt": (
            "Analyze this single frame variant in detail. This is a cropped, zoomed, or "
            "annotated view of a larger frame — focus on the SPECIFIC content visible. "
            "Extract: "
            "1. All readable text, parameter values, labels, and numbers visible. "
            "2. UI element identification: what panel/editor/node/tool is shown. "
            "3. Specific settings and their values (e.g., 'Scale: 0.2', 'Density: 15000'). "
            "4. Node connections if visible (source → target with socket names). "
            "5. Any workflow step or technique being demonstrated. "
            "Be PRECISE — this focused view exists specifically to extract details that "
            "were too small or dense to read in the full frame. Report exact values. "
            "IMPORTANCE SCORING: Rate this variant's value on a 1-5 scale: "
            "5 = Reveals specific parameter values, exact node connections, or technique not visible in full frame. "
            "4 = Shows important UI panel state or tool configuration. "
            "3 = Provides useful context (mesh topology detail, scene organization). "
            "2 = Confirms what is already visible in the full keyframe. "
            "1 = Generic viewport angle or redundant crop. "
            "Be honest — most grid tiles of generic viewport are 1-2. "
            "Crops of parameter panels with readable values are 4-5. "
            "HEADLINE: Write a short headline (max 15 words) summarizing the single most "
            "important finding in this variant. This will be used as image caption text."
        ),
        "headline": "Max 15-word caption summarizing the key finding in this variant",
        "importance": 3,  # a real number: the executor derives the JSON type from it
        "importance_rationale": "One sentence explaining the rating",
        "findings": {
            "readable_text": ["Exact text/values visible in the variant"],
            "ui_elements": [
                {
                    "element_type": "panel|node|parameter|menu|viewport|toolbar",
                    "name": "Name of the UI element",
                    "values": {"setting_name": "setting_value"},
                }
            ],
            "techniques_observed": ["Technique visible in this variant"],
            "detail_notes": "Free-form notes on what this variant reveals",
        },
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
        "auto_matched_index": {"_note": "the heuristic-matched topic index entries"},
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
        "_prompt": (
            "If your context contains 'distilled_chunks' instead of raw 'sections', "
            "use the distilled chunks as your primary input — they are pre-condensed "
            "summaries of section groups. "
            "CITATION FORMAT: If the context includes source_refs from multiple sources, "
            "you MUST use IEEE citation formatting. Assign [N] citation numbers to each "
            "unique source. Insert inline [N] references at every claim derived from a "
            "specific source. At the end, include a References section in IEEE format. "
            "For academic sources: Author(s), 'Title,' in *Venue*, Year, pp. X-Y. "
            "For online sources (videos, blogs): 'Title,' Platform, Year. [Online]. "
            "Available: URL. "
            "If the context includes deferred_sources, include a 'Further Exploration' "
            "section listing sources not processed in this pass."
        ),
        "status": "complete",
    },
    TaskType.DISTILL_CHUNK: {
        "_description": "Condense a group of ~10 sections into a compact digest preserving key details.",
        "_prompt": (
            "You receive a group of consecutive sections from a longer video. "
            "Your goal is to MERGE and CONDENSE them into a single compact digest "
            "that preserves all concrete values (node names, parameter settings, "
            "blend modes, numerical values) while reducing volume by ~80%. "
            "RULES: "
            "- Merge overlapping techniques across sections. "
            "- Preserve exact parameter values and node names. "
            "- Keep section_range accurate (first and last section_index). "
            "- topics: list unique topics taught in this chunk. "
            "- key_techniques: concrete technique names with parameters. "
            "- node_graphs: summarize any node graph analyses (mermaid diagrams, connections). "
            "- operation_sequences: summarize the operational workflow steps. "
            "- condensed_narrative: 3-5 sentence narrative covering the chunk's progression."
        ),
        "chunk_index": 0,
        "section_range": [0, 9],
        "topics": ["Topic 1", "Topic 2"],
        "key_techniques": [
            {
                "name": "Technique name",
                "parameters": {"param": "value"},
                "section_refs": [0, 1],
            }
        ],
        "node_graphs": [
            {
                "section_index": 0,
                "graph_title": "Graph title",
                "graph_type": "geometry_nodes|shader_editor|other",
                "key_nodes": ["Node A", "Node B"],
                "data_flow_summary": "Brief description of data flow",
            }
        ],
        "operation_sequences": [
            {
                "section_index": 0,
                "sequence_name": "Sequence name",
                "step_count": 5,
                "key_operations": ["op_name_1", "op_name_2"],
            }
        ],
        "condensed_narrative": "3-5 sentences covering what this chunk teaches and the progression.",
    },
    TaskType.SEARCH_SOURCES: {
        "_description": "Search for relevant sources on a research topic.",
        "_prompt": (
            "Search the web, academic databases (Google Scholar, Semantic Scholar, arXiv), "
            "and the existing knowledge base for sources relevant to the research topic. "
            "Prefer long-form video content (tutorials, lectures, conference talks) and "
            "peer-reviewed papers over blog posts or short articles. "
            "For each candidate, assess relevance to the research topic and provide a "
            "relevance score (0.0-1.0). Note any overlap with sources already in the "
            "knowledge base. Return 15-30 candidates ranked by relevance."
        ),
        "candidates": [
            {
                "url": "https://example.com/source",
                "title": "Source title",
                "source_type": "video|paper|article|documentation|talk|course",
                "abstract": "Brief summary of the source content",
                "relevance_score": 0.85,
                "relevance_reason": "Why this source is relevant to the topic",
                "citations": 0,
            }
        ],
        "search_queries_used": ["query 1", "query 2"],
        "knowledge_base_overlap": [
            "Existing source that overlaps with a candidate"
        ],
    },
    TaskType.TRIAGE_SOURCES: {
        "_description": "Prioritize discovered sources for processing within a budget.",
        "_prompt": (
            "Score each candidate source 0-1 based on four factors: "
            "(1) relevance — how closely the source addresses the research topic, "
            "(2) authority — author credentials, publication venue, institutional backing, "
            "(3) citation count — higher citations indicate established importance, "
            "(4) novelty — how much new knowledge this adds vs what is already in the knowledge base. "
            "Primary sources (original research, official documentation) rank above secondary "
            "sources (tutorials, summaries). Foundational works rank above derivative content. "
            "Split candidates into prioritized (to process now) and deferred (to revisit later) "
            "lists based on the available budget. Include a budget allocation summary."
        ),
        "prioritized": [
            {
                "url": "https://example.com/source",
                "title": "Source title",
                "priority": 1,
                "score": 0.92,
                "rationale": "Why this source was prioritized",
                "estimated_sections": 5,
                "overlaps_existing": False,
            }
        ],
        "deferred": [
            {
                "url": "https://example.com/other",
                "title": "Deferred source title",
                "score": 0.45,
                "rationale": "Brief assessment of the source",
                "defer_reason": "Why this source was deferred (e.g., low novelty, redundant)",
            }
        ],
        "budget_allocation": {
            "total_budget": 10,
            "allocated": 6,
            "deferred": 4,
        },
    },
}


# analyze_node_graph graph types whose nodes compute values a shader can evaluate. Every
# other type (geometry nodes, Houdini SOPs, PCG/blueprint logic, flowcharts, hierarchies)
# has no HLSL to derive.
SHADER_GRAPH_TYPES = frozenset({"shader_editor", "material_graph"})


def is_shader_graph(node_graph: dict) -> bool:
    """Whether an analyze_node_graph result is something derive_shader_math can translate.

    A result without graph_type predates the field being reliable and is treated as a shader
    graph, as it always was; a graph with no nodes has nothing to translate.
    """
    if not isinstance(node_graph, dict) or not node_graph.get("nodes"):
        return False
    graph_type = str(node_graph.get("graph_type") or "").strip().lower()
    return not graph_type or graph_type in SHADER_GRAPH_TYPES


def get_schema(task_type: str) -> dict | None:
    """Return the result schema for a task type, or None if not defined."""
    return RESULT_SCHEMAS.get(task_type)


def validate_result_strict(task_type, result: dict) -> tuple[list[str], list[str]]:
    """Validate a result dict against its schema with strict separation.

    Returns (warnings, errors) where errors are missing required top-level
    keys and warnings are other issues (empty lists, missing optional fields).
    """
    schema = RESULT_SCHEMAS.get(task_type)
    if schema is None:
        return [], []

    warnings: list[str] = []
    errors: list[str] = []
    required_keys = [k for k in schema if not k.startswith("_")]

    if not result:
        errors.append(f"Result is empty — expected keys: {required_keys}")
        return warnings, errors

    for key in required_keys:
        if key not in result:
            errors.append(f"Missing required field '{key}'")
        elif isinstance(schema[key], list) and isinstance(result[key], list) and len(result[key]) == 0:
            warnings.append(f"Field '{key}' is an empty list — expected content")

    return warnings, errors


def validate_result(task_type, result: dict) -> list[str]:
    """Validate a result dict against its schema. Returns list of error/warning strings.

    For strict validation with separate warnings/errors, use validate_result_strict().
    """
    warnings, errors = validate_result_strict(task_type, result)
    return errors + warnings


def _coerce_timestamp_range(raw):
    """Coerce a timestamp_range to ``[float, float]``.

    Handles ``"M:SS-M:SS"`` strings that agents sometimes return.
    Returns the original value if already a valid list.
    """
    if isinstance(raw, list) and len(raw) >= 2:
        try:
            return [float(raw[0]), float(raw[1])]
        except (TypeError, ValueError):
            pass
    if isinstance(raw, str) and "-" in raw:
        parts = raw.split("-", 1)
        try:
            vals = []
            for p in parts:
                p = p.strip()
                if ":" in p:
                    pieces = p.split(":")
                    vals.append(float(pieces[0]) * 60 + float(pieces[1]))
                else:
                    vals.append(float(p))
            if len(vals) >= 2:
                return vals[:2]
        except (TypeError, ValueError):
            pass
    return raw


def normalize_result(result: dict) -> dict:
    """Best-effort normalization of agent result values.

    Fixes common agent mistakes like returning ``"M:SS-M:SS"`` strings
    for ``timestamp_range`` fields.  Mutates and returns *result*.
    """
    if not isinstance(result, dict):
        return result

    if "timestamp_range" in result:
        result["timestamp_range"] = _coerce_timestamp_range(result["timestamp_range"])

    summary = result.get("summary")
    if isinstance(summary, dict) and "timestamp_range" in summary:
        summary["timestamp_range"] = _coerce_timestamp_range(summary["timestamp_range"])

    return result
