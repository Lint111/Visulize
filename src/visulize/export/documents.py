"""Compile COMPILE_DOCUMENTS results into knowledge.md and skill.md.

The export functions are schema-resilient: they try multiple field-name
patterns so that agent results with slightly different structures still
produce useful output.
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path

logger = logging.getLogger("visulize.export.documents")


def _slugify(text: str) -> str:
    """Convert text to a URL-friendly slug."""
    return re.sub(r"[^a-z0-9-]", "", re.sub(r"\s+", "-", text.lower().strip()))[:60]


# ---------------------------------------------------------------------------
# Schema normalization — agents return varied structures; normalize them
# ---------------------------------------------------------------------------


def _normalize_compiled_summary(summary: dict) -> str:
    """Extract compiled summary text from various agent result shapes.

    Expected: ``{"compiled_summary": "text"}``
    Also handles: ``{"summary": {"overview": "text"}}``
                  ``{"summary": {"title": ..., "overview": ...}}``
                  ``{"summary": "text"}``
    """
    if not isinstance(summary, dict):
        return str(summary) if summary else ""

    # Direct key
    if summary.get("compiled_summary"):
        return summary["compiled_summary"]

    # Nested under "summary"
    inner = summary.get("summary", {})
    if isinstance(inner, str):
        return inner
    if isinstance(inner, dict):
        # Try overview, then text, then title + overview
        overview = inner.get("overview", "")
        if overview:
            return overview
        text = inner.get("text", "")
        if text:
            return text

    # compile_documents result may store it under documents.tutorial_guide.overview
    docs = summary.get("documents", {})
    if isinstance(docs, dict):
        guide = docs.get("tutorial_guide", {})
        if isinstance(guide, dict) and guide.get("overview"):
            return guide["overview"]

    return ""


def _normalize_skill(skill: dict) -> dict:
    """Normalize extract_skill result into the expected shape.

    Expected: ``{"skill_name": ..., "skill_tree": {"core_skills": [...]}, ...}``
    Also handles: ``{"skills": [{"name": ..., "steps": [...], ...}, ...]}``
    """
    if not isinstance(skill, dict):
        return {}

    # Already in expected format (has skill_tree with core_skills)
    if skill.get("skill_tree"):
        return skill

    # compile_documents skill_reference format — has core_techniques list
    core_techniques = skill.get("core_techniques", [])
    if core_techniques and isinstance(core_techniques, list):
        core_skills = []
        for i, ct in enumerate(core_techniques):
            core_skills.append({
                "id": f"s{i+1}",
                "name": ct.get("name", f"Technique {i+1}"),
                "description": ct.get("description", ""),
                "techniques": ct.get("steps", []),
                "section_refs": [],
            })

        opt_raw = skill.get("optimization_techniques", [])
        opt_skills = []
        for item in opt_raw:
            if isinstance(item, str):
                opt_skills.append({"name": item, "description": "", "techniques": []})
            elif isinstance(item, dict):
                opt_skills.append({
                    "name": item.get("name", "Unnamed"),
                    "description": item.get("description", ""),
                    "techniques": item.get("steps", []),
                })

        skill = dict(skill)  # shallow copy to avoid mutating the original
        skill["skill_tree"] = {
            "core_skills": core_skills,
            "optimization_skills": opt_skills,
        }
        return skill

    # Has skill_name but no core_techniques and no skill_tree — pass through
    if skill.get("skill_name"):
        return skill

    # Flat skills list — convert to expected structure
    skills_list = skill.get("skills", [])
    if not skills_list:
        return skill

    first = skills_list[0] if skills_list else {}
    core_skills = []
    all_steps = []
    all_transferable = []

    for i, s in enumerate(skills_list):
        core_skills.append({
            "id": f"s{i+1}",
            "name": s.get("name", f"Skill {i+1}"),
            "description": s.get("description", ""),
            "techniques": s.get("techniques", []),
            "section_refs": [],
        })
        all_steps.extend(s.get("steps", []))
        all_transferable.extend(s.get("tips", []))

    return {
        "skill_name": first.get("name", "Extracted Skills"),
        "skill_category": first.get("category", ""),
        "difficulty": first.get("difficulty", ""),
        "software": first.get("software", []),
        "prerequisites": first.get("prerequisites", []),
        "skill_tree": {"core_skills": core_skills, "optimization_skills": []},
        "steps": all_steps,
        "transferable_concepts": all_transferable,
    }


def _normalize_compile_documents_result(result: dict, context: dict) -> dict | None:
    """Try to build an export context from the compile_documents result.

    Returns a dict suitable for compile_knowledge_doc/compile_skill_doc,
    or None if the result doesn't contain usable document data.
    """
    if not isinstance(result, dict):
        return None

    docs = result.get("documents", {})
    if not isinstance(docs, dict) or not docs:
        return None

    guide = docs.get("tutorial_guide", {})
    skill_ref = docs.get("skill_reference", {})
    knowledge = docs.get("knowledge_base", {})

    # Need at least one meaningful piece
    if not any([guide, skill_ref, knowledge]):
        return None

    overview = ""
    if isinstance(guide, dict):
        overview = guide.get("overview", "")

    return {
        "video_meta": context.get("video_meta", {}),
        "summary": {"compiled_summary": overview} if overview else context.get("summary", {}),
        "abstract": knowledge if isinstance(knowledge, dict) and knowledge else context.get("abstract", {}),
        "skill": skill_ref if isinstance(skill_ref, dict) and skill_ref else context.get("skill", {}),
        "sections": context.get("sections", []),
    }


def _normalize_abstract(abstract: dict) -> dict:
    """Normalize abstract_knowledge result into the expected shape.

    Expected: ``{"core_principles": [...], "design_patterns": [...], ...}``
    Also handles: ``{"knowledge": [{"principle": ..., "applications": [...]}, ...]}``
    """
    if not isinstance(abstract, dict):
        return {}

    # Already in expected format
    if abstract.get("core_principles") or abstract.get("design_patterns"):
        return abstract

    # Flat knowledge list — convert
    knowledge_list = abstract.get("knowledge", [])
    if not knowledge_list:
        return abstract

    principles = []
    for k in knowledge_list:
        principles.append({
            "name": k.get("principle", k.get("name", "Unnamed")),
            "description": k.get("description", ""),
            "evidence": [
                {"section_index": "?", "technique": src}
                for src in k.get("source_skills", [])
            ],
            "generalized_applications": k.get("applications", []),
        })

    return {
        "core_principles": principles,
        "design_patterns": [],
        "optimization_strategies": [],
    }


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _render_annotated_frames(
    sections: list[dict], output_dir: Path
) -> dict[str, list[str]]:
    """Render annotated frames for each section.

    Creates an ``annotated/`` subdirectory and draws annotations on keyframes
    where available.  Falls back to the original frame path when the source
    image is missing or annotations are empty.

    Returns a mapping of ``"S{idx}"`` to a list of output frame paths (strings).
    """
    annotated_dir = output_dir / "annotated"
    annotated_dir.mkdir(parents=True, exist_ok=True)

    result: dict[str, list[str]] = {}

    for section in sections:
        idx = section.get("section_index", 0)
        key = f"S{idx}"
        keyframe_paths = section.get("keyframe_paths", [])
        analysis = section.get("analysis", {})
        annotations = (
            analysis.get("annotations", []) if isinstance(analysis, dict) else []
        )

        frame_outputs: list[str] = []
        for j, frame_path in enumerate(keyframe_paths):
            resolved = _resolve_frame_path(frame_path, output_dir.parent)
            source = Path(resolved)
            if not source.exists() or not annotations:
                frame_outputs.append(resolved)
                continue

            out_name = f"S{idx}_F{j}{source.suffix}"
            out_path = annotated_dir / out_name
            try:
                from visulize.pipeline.annotate import draw_annotations

                draw_annotations(source, annotations, out_path)
                frame_outputs.append(str(out_path))
            except Exception:
                logger.warning(
                    "Failed to annotate S%d:F%d, using original", idx, j, exc_info=True
                )
                frame_outputs.append(resolved)

        result[key] = frame_outputs

    return result


def _section_title(section: dict) -> str:
    """Extract the best available title for a section."""
    ann = section.get("annotations", {})
    if isinstance(ann, dict) and ann.get("section_title"):
        return ann["section_title"]
    analysis = section.get("analysis", {})
    # Unwrap nested result dict: {"analysis": {"section_topic": ...}}
    if isinstance(analysis, dict) and "analysis" in analysis and isinstance(analysis["analysis"], dict):
        analysis = analysis["analysis"]
    if isinstance(analysis, dict) and analysis.get("section_topic"):
        return analysis["section_topic"]
    return f"Section {section.get('section_index', 0)}"


def _build_index_to_title(sections: list[dict]) -> dict[int, str]:
    """Build a mapping from section_index to section title."""
    return {s.get("section_index", 0): _section_title(s) for s in sections}


def _unwrap_analysis(section: dict) -> dict:
    """Extract analysis dict, unwrapping nested result wrapper if present."""
    analysis = section.get("analysis", {})
    if isinstance(analysis, dict) and "analysis" in analysis and isinstance(analysis["analysis"], dict):
        return analysis["analysis"]
    return analysis if isinstance(analysis, dict) else {}


def _unwrap_summary(section: dict) -> dict:
    """Extract summary dict, unwrapping nested result wrapper if present.

    The summarize_transcript agent sometimes wraps its result as::

        {"summary": {"summary": {"text": "...", "timestamp_range": [...], "key_points": [...]}}}

    When we detect that ``section["summary"]`` is a dict whose ``"summary"``
    value is itself a dict, we return the *inner* dict so that
    ``timestamp_range`` and ``key_points`` are accessible at the top level.
    """
    sec_summary = section.get("summary", {})
    if not isinstance(sec_summary, dict):
        return {}
    # Unwrap double nesting from result wrapper
    inner = sec_summary.get("summary")
    if isinstance(inner, dict):
        return inner
    return sec_summary


def _get_summary_text(section: dict) -> str:
    """Get the summary prose for a section, handling nested dicts.

    After ``_unwrap_summary`` handles double-nesting, the text lives at
    ``"text"`` (or ``"summary"`` when the value is a plain string).
    """
    sec_summary = _unwrap_summary(section)
    text = sec_summary.get("text", sec_summary.get("summary", ""))
    if isinstance(text, dict):
        text = text.get("text", "")
    return text or ""


def _strip_step_prefix(text: str) -> str:
    """Remove leading 'Step N:' or 'Step Na:' prefix from summary text."""
    return re.sub(r"^Step\s+\d+[a-z]?\s*:\s*", "", text)


def _strip_markdown_headers(text: str) -> str:
    """Demote markdown headers in embedded content to bold text."""
    out: list[str] = []
    for line in text.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("#"):
            heading_text = stripped.lstrip("#").strip()
            if heading_text:
                out.append(f"**{heading_text}**")
        else:
            out.append(line)
    return "\n".join(out)


def _extract_first_paragraph(text: str) -> str:
    """Extract the first meaningful paragraph from compiled summary text.

    Skips bold-header lines (from _strip_markdown_headers) and returns the
    first non-empty paragraph of prose.
    """
    lines = text.splitlines()
    para: list[str] = []
    started = False
    for line in lines:
        stripped = line.strip()
        # Skip bold headers and empty lines before content
        if not started:
            if not stripped or stripped.startswith("**") and stripped.endswith("**"):
                continue
            started = True
        if started:
            if not stripped and para:
                break  # end of first paragraph
            if stripped:
                para.append(stripped)
    return " ".join(para) if para else text.strip()


def _truncate_sentences(text: str, max_sentences: int = 2) -> str:
    """Truncate text to at most *max_sentences* sentences.

    Splits on sentence-ending punctuation followed by whitespace and keeps
    only the first *max_sentences* results.  Returns the original text if
    it has fewer sentences than the limit.
    """
    if not text:
        return text
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    if len(parts) <= max_sentences:
        return text.strip()
    truncated = " ".join(parts[:max_sentences])
    # Ensure it ends with punctuation
    if not truncated.endswith((".", "!", "?")):
        truncated += "."
    return truncated


def _format_timestamp(seconds: float) -> str:
    """Format seconds as M:SS."""
    m, s = divmod(int(seconds), 60)
    return f"{m}:{s:02d}"


def _timestamp_label(section: dict) -> str:
    """Build a timestamp range string like '3:00–5:10'."""
    sec_summary = _unwrap_summary(section)
    ts = sec_summary.get("timestamp_range", [])
    if len(ts) >= 2:
        return f"{_format_timestamp(ts[0])}–{_format_timestamp(ts[1])}"
    return ""


def _merge_techniques(section: dict, topic_index=None) -> list[str]:
    """Merge techniques_observed and key_techniques into one deduplicated list.

    When a topic_index is provided, raw technique strings are mapped to their
    canonical names before deduplication.
    """
    seen: set[str] = set()
    merged: list[str] = []

    def _canonicalize(t: str) -> str:
        if topic_index is None:
            return t
        normalized = t.strip().lower()
        for entry in topic_index._entries.values():
            for v in entry["variants"]:
                if v.strip().lower() == normalized:
                    return entry["canonical"]
        return t

    analysis = _unwrap_analysis(section)
    for t in analysis.get("techniques_observed", []):
        canonical = _canonicalize(t)
        key = canonical.strip().lower()
        if key not in seen:
            seen.add(key)
            merged.append(canonical)

    ann = section.get("annotations", {})
    if isinstance(ann, dict):
        for t in ann.get("key_techniques", []):
            canonical = _canonicalize(t)
            key = canonical.strip().lower()
            if key not in seen:
                seen.add(key)
                merged.append(canonical)

    return merged


def _frame_descriptions(section: dict) -> list[dict]:
    """Get frame_descriptions list from analysis, handling nesting."""
    analysis = _unwrap_analysis(section)
    descs = analysis.get("frame_descriptions", [])
    if descs:
        return descs
    # Legacy single-string
    legacy = analysis.get("description", "")
    if legacy:
        return [{"description": legacy}]
    return []


def _resolve_frame_path(frame_path: str, job_dir: Path) -> str:
    """Re-root a keyframe path to the current job directory.

    Handles two cases:
    1. Absolute paths from a renamed job directory (e.g. the slug was added)
    2. Already-relative paths (from updated manifest)
    """
    p = Path(frame_path)
    if not p.is_absolute():
        # Already relative (e.g. "sections/000/keyframes/frame_000.png")
        return str(job_dir / frame_path)
    # Absolute — extract the sections/… portion and re-root
    marker = "/sections/"
    idx = frame_path.find(marker)
    if idx != -1:
        rel_part = frame_path[idx + 1:]  # "sections/000/keyframes/..."
        return str(job_dir / rel_part)
    return frame_path


def _relative_path(frame_path: str, output_dir: Path) -> str:
    """Convert a frame path to relative from the output directory.

    Re-roots absolute paths through the current job directory to handle
    renamed directories.  Relative paths (already resolved by an earlier
    call to ``_resolve_frame_path``) are used as-is.
    """
    p = Path(frame_path)
    if p.is_absolute():
        job_dir = output_dir.parent
        frame_path = _resolve_frame_path(frame_path, job_dir)
    try:
        return os.path.relpath(frame_path, output_dir)
    except ValueError:
        return frame_path


# ---------------------------------------------------------------------------
# knowledge.md — comprehensive reference document
# ---------------------------------------------------------------------------


def compile_knowledge_doc(context: dict, output_dir: Path) -> Path:
    """Produce ``knowledge.md`` -- a comprehensive reference guide.

    Contains: overview, abstracted principles with evidence, design patterns,
    optimization strategies, and per-section detail with frame evidence.
    Intended for deep reading or agent retrieval of specific techniques.
    """
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    video_meta = context.get("video_meta", {})
    summary_raw = context.get("summary", {})
    abstract_raw = context.get("abstract", {})
    sections = context.get("sections", [])

    title = video_meta.get("title", "Knowledge Document")

    # Normalize agent results to expected schemas
    compiled_summary = _normalize_compiled_summary(summary_raw)
    abstract = _normalize_abstract(abstract_raw)

    idx_to_title = _build_index_to_title(sections)

    # Render annotated frames (best-effort).
    frame_map = _render_annotated_frames(sections, output_dir)

    lines: list[str] = []

    # -- Preamble -----------------------------------------------------------
    lines.append(f"# {title}")
    lines.append("")
    lines.append("> **What this is:** A comprehensive reference extracted from a video tutorial.")
    lines.append("> Covers principles, design patterns, optimization strategies, and per-section")
    lines.append("> detail with visual evidence. For the actionable skill guide, see `skill.md`.")
    lines.append("")

    if video_meta.get("url"):
        lines.append(f"**Source:** {video_meta['url']}")
        lines.append("")

    duration = video_meta.get("duration")
    if duration:
        lines.append(f"**Duration:** {_format_timestamp(duration)}")
        lines.append("")

    # -- Overview --------------------------------------------------------
    lines.append("## Overview")
    lines.append("")
    if compiled_summary:
        # Ensure paragraphs are separated by blank lines for readability.
        # Agent summaries sometimes arrive as a single block of text with
        # no paragraph breaks — split on sentence boundaries if too long.
        overview_text = _strip_markdown_headers(compiled_summary)
        paragraphs = [p.strip() for p in overview_text.split("\n\n") if p.strip()]
        if len(paragraphs) == 1 and len(paragraphs[0]) > 500:
            # Single massive paragraph — split into ~3 sentence chunks
            sentences = re.split(r"(?<=[.!?])\s+", paragraphs[0])
            chunk: list[str] = []
            for sent in sentences:
                chunk.append(sent)
                if len(chunk) >= 3:
                    lines.append(" ".join(chunk))
                    lines.append("")
                    chunk = []
            if chunk:
                lines.append(" ".join(chunk))
                lines.append("")
        else:
            for para in paragraphs:
                lines.append(para)
                lines.append("")
    else:
        lines.append("No summary available.")
        lines.append("")

    # -- Key Topics (from consolidated topic index) --------------------------
    topic_index_data = context.get("topic_index", {})
    topic_index = None
    if topic_index_data:
        from visulize.topic_index import TopicIndex
        topic_index = TopicIndex.from_dict(topic_index_data)

        categorized = [
            (entry["canonical"], entry.get("category", ""), entry["sections"])
            for entry in topic_index._entries.values()
        ]
        if categorized:
            lines.append("## Key Topics")
            lines.append("")
            lines.append("| Topic | Category | Sections |")
            lines.append("|-------|----------|----------|")
            for name, cat, secs in sorted(categorized, key=lambda x: x[0].lower()):
                sec_str = ", ".join(str(s) for s in sorted(secs))
                lines.append(f"| {name} | {cat or '-'} | {sec_str} |")
            lines.append("")

    # -- Abstracted Principles -------------------------------------------
    principles = abstract.get("core_principles", [])
    if not principles:
        principles = abstract.get("techniques", [])

    if principles:
        lines.append("## Core Principles")
        lines.append("")
        for p in principles:
            name = p.get("name", p.get("principle", p.get("id", "Unnamed")))
            desc = p.get("description", "")
            lines.append(f"### {name}")
            lines.append("")
            if desc:
                lines.append(desc)
                lines.append("")
            # Evidence links — resolve section index to title
            evidence = p.get("evidence", [])
            if evidence:
                lines.append("**Evidence:**")
                lines.append("")
                for ev in evidence:
                    if isinstance(ev, str):
                        lines.append(f"- {ev}")
                    else:
                        si = ev.get("section_index", "?")
                        tech = ev.get("technique", "")
                        sec_name = idx_to_title.get(si, f"Section {si}")
                        lines.append(f"- {sec_name}: {tech}")
                lines.append("")
            # Generalized applications
            apps = p.get("generalized_applications", [])
            if apps:
                lines.append("**Applies to:**")
                lines.append("")
                for a in apps:
                    lines.append(f"- {a}")
                lines.append("")
            # Legacy: parameters dict
            params = p.get("parameters", {})
            if params:
                lines.append("**Parameters:**")
                lines.append("")
                for pk, pv in params.items():
                    lines.append(f"- `{pk}`: {pv}")
                lines.append("")

    # -- Design Patterns -------------------------------------------------
    patterns = abstract.get("design_patterns", [])
    if patterns:
        lines.append("## Design Patterns")
        lines.append("")
        for pat in patterns:
            name = pat.get("name", pat.get("pattern", "Unnamed"))
            desc = pat.get("description", "")
            example = pat.get("example", pat.get("examples", ""))
            lines.append(f"### {name}")
            lines.append("")
            if desc:
                lines.append(desc)
                lines.append("")
            if example:
                lines.append(f"> *Example:* {example}")
                lines.append("")

    # -- Optimization Strategies -----------------------------------------
    strategies = abstract.get("optimization_strategies", [])
    if strategies:
        lines.append("## Optimization Strategies")
        lines.append("")
        for strat in strategies:
            name = strat.get("name", strat.get("strategy", "Unnamed"))
            desc = strat.get("description", "")
            tradeoff = strat.get("tradeoff", "")
            lines.append(f"**{name}:** {desc}")
            if tradeoff:
                lines.append(f"  - *Tradeoff:* {tradeoff}")
            lines.append("")

    # -- Sections with evidence ------------------------------------------
    if sections:
        lines.append("## Detailed Sections")
        lines.append("")
        for section in sections:
            idx = section.get("section_index", 0)
            sec_title = _section_title(section)
            ts_label = _timestamp_label(section)
            heading = f"### {sec_title}"
            if ts_label:
                heading += f" ({ts_label})"
            lines.append(heading)
            lines.append("")

            # Section summary — truncated to 2 sentences for scannability
            summary_text = _strip_step_prefix(_get_summary_text(section))
            if summary_text:
                lines.append(_truncate_sentences(summary_text, max_sentences=2))
                lines.append("")

            # Key points — compact bullet list
            sec_summary = _unwrap_summary(section)
            key_points = sec_summary.get("key_points", [])
            if key_points:
                for kp in key_points:
                    lines.append(f"- {kp}")
                lines.append("")

            # Merged techniques (deduplicated from both sources)
            techniques = _merge_techniques(section, topic_index=topic_index)
            if techniques:
                lines.append(f"**Techniques:** {', '.join(techniques)}")
                lines.append("")

            # Frame references — relative paths, section title as alt text
            key = f"S{idx}"
            frames = frame_map.get(key, [])
            seen_frames: set[str] = set()
            for j, fpath in enumerate(frames):
                rel = _relative_path(fpath, output_dir)
                if rel in seen_frames:
                    continue  # skip duplicate frame references
                seen_frames.add(rel)
                alt = f"{sec_title} - frame {j}"
                lines.append(f"![{alt}]({rel})")
            if frames:
                lines.append("")

    output_path = output_dir / "knowledge.md"
    output_path.write_text("\n".join(lines))
    return output_path


# ---------------------------------------------------------------------------
# skill.md — actionable skill guide
# ---------------------------------------------------------------------------


def compile_skill_doc(context: dict, output_dir: Path) -> Path:
    """Produce ``skill.md`` -- an actionable skill guide.

    Focused on WHAT to learn and HOW to do it: skill breakdown with techniques,
    learning path, and transferable concepts. Does NOT duplicate the deep
    reference material in knowledge.md (principles, design patterns, sections).
    """
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    video_meta = context.get("video_meta", {})
    summary_raw = context.get("summary", {})
    abstract = context.get("abstract", {})
    skill_raw = context.get("skill", {})
    sections = context.get("sections", [])

    title = video_meta.get("title", "Extracted Skill")

    # Normalize agent results to expected schemas
    compiled_summary = _normalize_compiled_summary(summary_raw)
    skill = _normalize_skill(skill_raw)

    skill_name = skill.get("skill_name", title) if isinstance(skill, dict) else title
    url = video_meta.get("url", "")
    slug = _slugify(skill_name)

    idx_to_title = _build_index_to_title(sections)

    lines: list[str] = []

    # -- YAML frontmatter ------------------------------------------------
    lines.append("---")
    lines.append(f"name: {slug}")
    lines.append(f"description: {skill_name}")
    lines.append("---")
    lines.append("")

    # -- Preamble --------------------------------------------------------
    lines.append(f"# {skill_name}")
    lines.append("")
    lines.append("> **What this is:** An actionable skill guide — what to learn, in what order,")
    lines.append("> and how each technique works. For the full reference with design patterns and")
    lines.append("> per-section visual detail, see `knowledge.md`.")
    lines.append("")

    # Metadata
    if isinstance(skill, dict):
        category = skill.get("skill_category", "")
        difficulty = skill.get("difficulty", "")
        software = skill.get("software", [])
        prereqs = skill.get("prerequisites", [])
        if category:
            lines.append(f"**Category:** {category}")
        if difficulty:
            lines.append(f"**Difficulty:** {difficulty}")
        if software:
            lines.append(f"**Software:** {', '.join(software) if isinstance(software, list) else software}")
        if category or difficulty or software:
            lines.append("")
        if prereqs:
            lines.append("**Prerequisites:**")
            lines.append("")
            for p in prereqs:
                lines.append(f"- {p}")
            lines.append("")

    # -- Summary — concise, not a full copy of the overview ----------------
    lines.append("## Summary")
    lines.append("")
    if compiled_summary:
        concise = _extract_first_paragraph(_strip_markdown_headers(compiled_summary))
        lines.append(concise)
    else:
        lines.append("No summary available.")
    lines.append("")

    # -- Skill Tree (from extract_skill, normalized) ---------------------
    skill_tree = skill.get("skill_tree", {}) if isinstance(skill, dict) else {}
    core_skills = skill_tree.get("core_skills", [])
    opt_skills = skill_tree.get("optimization_skills", [])
    flat_steps = skill.get("steps", []) if isinstance(skill, dict) else []

    if core_skills or opt_skills:
        lines.append("## Skill Breakdown")
        lines.append("")
        for s in core_skills:
            sid = s.get("id", "")
            sname = s.get("name", "Unnamed")
            sdesc = s.get("description", "")
            techniques = s.get("techniques", [])
            sec_refs = s.get("section_refs", [])

            heading = f"### {sid}: {sname}" if sid else f"### {sname}"
            lines.append(heading)
            lines.append("")
            if sdesc:
                lines.append(sdesc)
                lines.append("")
            if techniques:
                lines.append("**Techniques:**")
                lines.append("")
                for t in techniques:
                    lines.append(f"- {t}")
                lines.append("")
            if sec_refs:
                ref_strs = [idx_to_title.get(r, f"Section {r}") for r in sec_refs]
                lines.append(f"*See: {', '.join(ref_strs)}*")
                lines.append("")

        if opt_skills:
            lines.append("### Optimization")
            lines.append("")
            for s in opt_skills:
                sname = s.get("name", "Unnamed")
                sdesc = s.get("description", "")
                techniques = s.get("techniques", [])
                lines.append(f"**{sname}:** {sdesc}")
                lines.append("")
                if techniques:
                    for t in techniques:
                        lines.append(f"- {t}")
                    lines.append("")
    elif flat_steps:
        lines.append("## Steps")
        lines.append("")
        for i, step in enumerate(flat_steps, 1):
            lines.append(f"{i}. {step}")
        lines.append("")
    else:
        lines.append("## Steps")
        lines.append("")
        lines.append("No steps extracted.")
        lines.append("")

    # -- Transferable Concepts -------------------------------------------
    transferable = (
        skill.get("transferable_concepts", [])
        if isinstance(skill, dict)
        else []
    )
    if transferable:
        lines.append("## Transferable Concepts")
        lines.append("")
        for c in transferable:
            lines.append(f"- {c}")
        lines.append("")

    # -- Evidence by Section — relative paths, descriptive labels ----------
    lines.append("## Evidence")
    lines.append("")
    if sections:
        for section in sections:
            idx = section.get("section_index", 0)
            sec_title = _section_title(section)
            ts_label = _timestamp_label(section)
            label = sec_title
            if ts_label:
                label += f" ({ts_label})"
            keyframe_paths = section.get("keyframe_paths", [])
            if keyframe_paths:
                descs = _frame_descriptions(section)
                lines.append(f"**{label}:**")
                lines.append("")
                seen_frames: set[str] = set()
                for j, fpath in enumerate(keyframe_paths):
                    rel = _relative_path(fpath, output_dir)
                    if rel in seen_frames:
                        continue  # skip duplicate frame references
                    seen_frames.add(rel)
                    alt = f"{sec_title} - frame {j}"
                    lines.append(f"- [{alt}]({rel})")
                lines.append("")
    else:
        lines.append("No evidence frames available.")
        lines.append("")

    # -- Source -----------------------------------------------------------
    lines.append("## Source")
    lines.append("")
    lines.append(f"- Video: {url or 'Local file'}")
    lines.append("")

    output_path = output_dir / "skill.md"
    output_path.write_text("\n".join(lines))
    return output_path
