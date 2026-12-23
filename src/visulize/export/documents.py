"""Compile COMPILE_DOCUMENTS results into knowledge.md and skill.md.

The export functions are schema-resilient: they try multiple field-name
patterns so that agent results with slightly different structures still
produce useful output.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
from collections import Counter
from pathlib import Path

from visulize.work.schemas import is_shader_graph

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
        "distilled_chunks": context.get("distilled_chunks"),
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
        source_skills = k.get("source_skills", [])
        if isinstance(source_skills, str):
            source_skills = [source_skills]
        principles.append({
            "name": k.get("principle", k.get("name", "Unnamed")),
            "description": k.get("description", ""),
            "evidence": [
                {"section_index": "?", "technique": src}
                for src in source_skills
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
) -> tuple[dict[str, list[str]], dict]:
    """Render annotated frames for each section.

    Creates an ``annotated/`` subdirectory and draws annotations on keyframes
    where available.  Falls back to the original frame path when the source
    image is missing or annotations are empty.

    Supports per-frame filtering via ``frame_index`` key on annotations and
    normalized (0.0-1.0) coordinates converted to pixels at render time.

    Returns a tuple of:
    - A mapping of ``"S{idx}"`` to a list of output frame paths (strings).
    - A stats dict with ``total_annotations``, ``oversized_count``, and
      ``avg_coverage_pct``.
    """
    annotated_dir = output_dir / "annotated"
    annotated_dir.mkdir(parents=True, exist_ok=True)

    result: dict[str, list[str]] = {}
    total_annotations = 0
    oversized_count = 0
    coverage_values: list[float] = []

    for section in sections:
        idx = section.get("section_index", 0)
        key = f"S{idx}"
        keyframe_paths = section.get("keyframe_paths", [])
        all_annotations = _unwrap_analysis(section).get("annotations", [])

        frame_outputs: list[str] = []
        for j, frame_path in enumerate(keyframe_paths):
            resolved = _resolve_frame_path(frame_path, output_dir.parent)
            source = Path(resolved)

            # Filter annotations for this specific frame
            frame_anns = [
                a for a in all_annotations
                if a.get("frame_index") == j
            ]
            # Backward compat: if no annotations have frame_index, apply all
            if not frame_anns and all_annotations and not any(
                "frame_index" in a for a in all_annotations
            ):
                frame_anns = all_annotations

            # Track annotation stats and warn about oversized annotations
            for a in frame_anns:
                a_w = a.get("w", 0)
                a_h = a.get("h", 0)
                if isinstance(a_w, (int, float)) and isinstance(a_h, (int, float)):
                    coverage = a_w * a_h
                    total_annotations += 1
                    coverage_values.append(coverage)
                    if coverage > 0.5:
                        oversized_count += 1
                        a["label"] = a.get("label", "") + " [oversized]"
                        logger.warning(
                            "Oversized annotation on S%d:F%d — %.0f%% coverage (label: %s)",
                            idx, j, coverage * 100, a.get("label", "?"),
                        )

            if not source.exists() or not frame_anns:
                frame_outputs.append(resolved)
                continue

            out_name = f"S{idx}_F{j}{source.suffix}"
            out_path = annotated_dir / out_name
            try:
                from visulize.pipeline.annotate import draw_annotations, normalize_annotations
                import cv2

                img = cv2.imread(str(source))
                if img is not None:
                    h_px, w_px = img.shape[:2]
                    pixel_anns = normalize_annotations(frame_anns, width=w_px, height=h_px)
                    draw_annotations(source, pixel_anns, out_path)
                    frame_outputs.append(str(out_path))
                else:
                    frame_outputs.append(resolved)
            except Exception:
                logger.warning(
                    "Failed to annotate S%d:F%d, using original", idx, j, exc_info=True
                )
                frame_outputs.append(resolved)

        result[key] = frame_outputs

    stats = {
        "total_annotations": total_annotations,
        "oversized_count": oversized_count,
        "avg_coverage_pct": round(
            sum(coverage_values) / len(coverage_values) * 100, 1
        ) if coverage_values else 0.0,
    }
    return result, stats


def _render_variant_evidence(
    sections: list[dict], output_dir: Path, quality_map: dict[int, dict],
) -> dict[str, list[dict]]:
    """Render variant findings tiered by importance.

    Returns a mapping of ``"S{idx}"`` to a list of dicts with keys:
    ``path`` (str or None), ``description`` (str), ``ui_elements`` (list),
    ``importance`` (int), ``render_mode`` ("image" | "text" | "skip").
    """
    annotated_dir = output_dir / "annotated"
    annotated_dir.mkdir(parents=True, exist_ok=True)

    result: dict[str, list[dict]] = {}

    for section in sections:
        idx = section.get("section_index", 0)
        key = f"S{idx}"
        findings = section.get("variant_findings", [])
        quality = quality_map.get(idx, {})
        tier = quality.get("quality_tier", "medium")

        entries: list[dict] = []
        variant_count = 0
        for vf in findings:
            importance = vf.get("importance", 3)
            if isinstance(importance, str):
                try:
                    importance = int(importance)
                except ValueError:
                    importance = 3

            # Determine render mode based on importance + section quality tier
            if importance >= 5:
                render_mode = "image"
            elif importance >= 4 and tier == "high":
                render_mode = "image"
            elif importance >= 3 and tier in ("high", "medium"):
                render_mode = "text"
            else:
                render_mode = "skip"

            if render_mode == "skip":
                continue

            out_path = None
            if render_mode == "image":
                src = Path(vf.get("variant_path", ""))
                if src.exists():
                    out_name = f"S{idx}_V{variant_count}{src.suffix}"
                    dst = annotated_dir / out_name
                    shutil.copy2(src, dst)
                    out_path = str(dst)
                    variant_count += 1
                else:
                    render_mode = "text"  # fallback if image missing

            entries.append({
                "path": out_path,
                "description": vf.get("description", ""),
                "ui_elements": vf.get("ui_elements", []),
                "importance": importance,
                "render_mode": render_mode,
            })

        if entries:
            result[key] = entries

    return result


_GENERIC_VALUES = frozenset({
    "visible", "hidden", "true", "false", "enabled", "disabled",
    "on", "off", "yes", "no", "partially", "collapsed", "expanded",
})

_GENERIC_PARAM_PATTERNS = frozenset({
    "drag_mode", "workspace", "sidebar", "tabs", "other_tabs",
    "panel_visible", "section_visible",
})

# Node-graph metadata param names that are not user-tunable settings.
_NODE_METADATA_PARAMS = frozenset({
    "description", "inputs", "input", "output", "outputs",
    "type", "value", "default value", "connected_input",
    "group", "sort priority", "parameter name",
    "annotation", "purpose", "const a", "const b", "const alpha",
    "phys material", "custom", "texcoords", "b_default",
    "preview", "desc", "priority", "index",
    # Frame annotation metadata that agents mix into ui_element values
    "callout", "content", "visible", "label", "highlighted",
    "partially", "status", "state",
})

# Additional params excluded ONLY from the Quick Reference card.
# These are valid node properties shown in per-section tables, but too
# generic/default-heavy for the aggregated top-settings card.
_QR_EXTRA_EXCLUDE = frozenset({
    "mode", "interpolation", "gradient", "position",
})

# Prefixes in param names that indicate node connections, not user settings.
_QR_CONNECTION_PREFIXES = ("output_", "input_", "connected_", "uvs_")

# Patterns in Quick Reference param names that indicate engine stats, not user settings.
_QR_STAT_PATTERNS = frozenset({
    "texture samplers", "texture_samplers", "texture lookups",
    "texture_lookups", "vertex shader", "pixel shader",
    "instructions", "interpolators", "scene texture",
    "slider min", "slider max",
})


def _is_domain_relevant(param: str, val: str) -> bool:
    """Return True if a parameter/value pair is domain-relevant (not generic UI state)."""
    # Check the first word of the value — catches "false (unchecked)", "enabled (highlighted)", etc.
    val_core = str(val).strip().lower().split()[0].rstrip(".,;:)") if str(val).strip() else ""
    if val_core in _GENERIC_VALUES:
        return False
    param_lower = param.lower()
    for pattern in _GENERIC_PARAM_PATTERNS:
        if pattern in param_lower:
            return False
    return True


_QR_NUMERIC_RE = re.compile(
    r"^-?[\d]+(?:\.[\d]+)?(?:\s*%|\s*px|\s*m|\s*mm|\s*cm|\s*°)?$"
)


def _is_quick_ref_param(param: str, val: str) -> bool:
    """Return True if a param/value pair is suitable for the Quick Reference card.

    Accepts numeric settings (0.048, 106%, 15.0), named tool modes, and
    specific color values. Rejects node metadata, engine stats, and
    generic descriptive text.
    """
    param_lower = param.lower().strip()
    if param_lower in _NODE_METADATA_PARAMS:
        return False
    if param_lower in _QR_EXTRA_EXCLUDE:
        return False
    if any(p in param_lower for p in _QR_STAT_PATTERNS):
        return False
    if any(param_lower.startswith(p) for p in _QR_CONNECTION_PREFIXES):
        return False
    # Reject None/empty values
    if val.lower() in ("none", "n/a", "", "(empty)"):
        return False
    # Accept numeric values (the most common case for real settings),
    # but reject trivial defaults (0, 0.000, 1, 1.000) that appear on every node.
    if _QR_NUMERIC_RE.match(val):
        try:
            num = float(re.match(r"^-?([\d]+(?:\.[\d]+)?)", val).group(1))
            if num in (0.0, 1.0):
                return False
        except (ValueError, AttributeError):
            pass
        return True
    # Accept percentages with extra text like "106% opacity"
    if re.match(r"^[\d]+(?:\.[\d]+)?\s*%", val):
        return True
    # Reject values that are too long (likely descriptions, not settings)
    if len(val) > 40:
        return False
    # Reject values containing common stat/metadata words
    val_lower = val.lower()
    if any(w in val_lower for w in ("instructions", "samplers", "lookups", "interpolators")):
        return False
    # Accept remaining short values (blend modes, tool names, etc.)
    return True


def _render_quick_reference(
    sections: list[dict], context: dict
) -> list[str]:
    """Render a Quick Reference card with software, layer stack, and top parameters."""
    lines: list[str] = []

    # Software
    skill = context.get("skill", {})
    software = skill.get("software", [])
    if software:
        lines.append("## Quick Reference")
        lines.append("")
        lines.append(f"**Software:** {', '.join(software)}")
        lines.append("")

    # Collect all parameter name/value pairs from high-importance variants.
    # Only include values that look like actual settings (numbers, percentages,
    # named modes) — not engine stats, node metadata, or empty values.
    param_freq: dict[str, list[str]] = {}  # normalized_key -> [values]
    param_display: dict[str, Counter] = {}  # normalized_key -> Counter of original casings
    for section in sections:
        for vf in section.get("variant_findings", []):
            importance = vf.get("importance", 0)
            if importance < 4:
                continue
            for ue in vf.get("ui_elements", []):
                # Skip viewport/panel elements — their values are content
                # descriptions, not tunable parameters.
                etype = (ue.get("element_type") or "").lower()
                if etype in ("viewport", "panel", "editor", "window", "view"):
                    continue
                for param, val in ue.get("values", {}).items():
                    val_str = str(val).strip()
                    if not val_str:
                        continue
                    if not _is_quick_ref_param(param, val_str):
                        continue
                    if _is_domain_relevant(param, val_str):
                        key = param.lower().strip().replace("_", " ")
                        param_freq.setdefault(key, []).append(val_str)
                        # Track original casing for display
                        param_display.setdefault(key, Counter())[param] += 1

    if not param_freq and not software:
        return []  # Nothing to show

    # Rank by frequency, take top 10
    ranked = sorted(param_freq.items(), key=lambda x: -len(x[1]))[:10]
    if ranked:
        lines.append("| Setting | Value |")
        lines.append("|---------|-------|")
        for key, values in ranked:
            display_name = param_display[key].most_common(1)[0][0]
            most_common = Counter(values).most_common(1)[0][0]
            lines.append(f"| {display_name} | {most_common} |")
        lines.append("")

    return lines


def _truncate_to_sentence(text: str, max_len: int = 120) -> str:
    """Truncate text to first sentence, capped at max_len characters."""
    if not text:
        return "Visual reference"
    # Find first sentence boundary
    for sep in (". ", ".\n"):
        pos = text.find(sep)
        if 0 < pos < max_len:
            return text[:pos + 1]
    if len(text) <= max_len:
        return text
    return text[:max_len - 1] + "\u2026"


def _append_variant_evidence(
    lines: list[str],
    variant_entries: list[dict],
    output_dir: Path,
) -> None:
    """Append variant evidence markdown to *lines* — shared by single and grouped paths."""
    image_variants = [v for v in variant_entries if v["render_mode"] == "image"]
    text_variants = [v for v in variant_entries if v["render_mode"] == "text"]

    if not image_variants and not text_variants:
        return

    lines.append("**Detail Evidence:**")
    lines.append("")

    for v in image_variants:
        if v["path"]:
            rel = _relative_path(v["path"], output_dir)
            caption = v.get("headline") or _truncate_to_sentence(v["description"], max_len=120)
            lines.append(f"![{caption}]({rel})")
        if v["ui_elements"]:
            filtered_rows = []
            for ue in v["ui_elements"]:
                etype = (ue.get("element_type") or "").lower()
                if etype in ("viewport", "panel", "editor", "window", "view"):
                    continue
                for param, val in ue.get("values", {}).items():
                    if param.lower().strip() in _NODE_METADATA_PARAMS:
                        continue
                    if _is_domain_relevant(param, val):
                        filtered_rows.append(
                            f"| {ue.get('name', param)} — {param} | {val} |"
                        )
            if filtered_rows:
                lines.append("")
                lines.append("| Parameter | Value |")
                lines.append("|-----------|-------|")
                lines.extend(filtered_rows)
                lines.append("")

    if text_variants:
        lines.append("**Observations:**")
        lines.append("")
        for v in text_variants:
            obs = v["description"]
            if v.get("ui_elements"):
                params = ", ".join(
                    f"{ue.get('name','')}: {list(ue.get('values',{}).values())[0]}"
                    for ue in v["ui_elements"]
                    if ue.get("values")
                )
                if params:
                    obs += f" ({params})"
            lines.append(f"- {obs}")
        lines.append("")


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


_TRAILING_TIMESTAMP_RE = re.compile(r'\s*\([0-9:]+\s*[-\u2013]\s*[0-9:]+\)\s*$')


def _strip_trailing_timestamp(title: str) -> str:
    """Strip trailing timestamp like '(40:30-42:50)' from a section title."""
    return _TRAILING_TIMESTAMP_RE.sub('', title)


def _heading_slug(section: dict) -> str:
    """Build a markdown anchor slug for a section heading."""
    title = _strip_trailing_timestamp(_section_title(section))
    ts = _reference_label(section)
    full = f"{title} ({ts})" if ts else title
    return _slugify(full)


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


def _format_timestamp(seconds) -> str:
    """Format seconds as M:SS.

    Accepts int, float, or numeric string.  Returns ``""`` for
    values that cannot be converted.
    """
    try:
        total = int(float(seconds))
    except (TypeError, ValueError):
        return ""
    m, s = divmod(total, 60)
    return f"{m}:{s:02d}"


def _normalize_timestamp_range(raw) -> list[float]:
    """Coerce *raw* into ``[start, end]`` floats.

    Handles:
    - ``[5.3, 66.6]``  → pass-through
    - ``"1:30-3:45"``  → ``[90.0, 225.0]``
    - ``"90-225"``     → ``[90.0, 225.0]``
    - anything else    → ``[]``
    """
    if isinstance(raw, list) and len(raw) >= 2:
        try:
            return [float(raw[0]), float(raw[1])]
        except (TypeError, ValueError):
            pass
    if isinstance(raw, str) and "-" in raw:
        parts = raw.split("-", 1)
        try:
            return [_parse_ts_part(parts[0].strip()), _parse_ts_part(parts[1].strip())]
        except (TypeError, ValueError):
            pass
    return []


def _parse_ts_part(s: str) -> float:
    """Parse ``"M:SS"`` or ``"seconds"`` into float seconds."""
    if ":" in s:
        pieces = s.split(":")
        return float(pieces[0]) * 60 + float(pieces[1])
    return float(s)


def _timestamp_label(section: dict) -> str:
    """Build a timestamp range string like '3:00–5:10'.

    Tries the summary's timestamp_range first, then falls back to the
    section-level timestamp_range (which comes from the task context and
    is always a ``[float, float]`` list).
    """
    sec_summary = _unwrap_summary(section)
    ts = _normalize_timestamp_range(sec_summary.get("timestamp_range"))
    if not ts:
        ts = _normalize_timestamp_range(section.get("timestamp_range"))
    if len(ts) >= 2:
        return f"{_format_timestamp(ts[0])}–{_format_timestamp(ts[1])}"
    return ""


def _reference_label(section: dict) -> str:
    """Build a source-appropriate reference label for a section.

    Dispatches on ``source_ref.source_type``:

    - ``video``  → ``M:SS–M:SS`` (delegates to ``_timestamp_label``)
    - ``web``    → ``lines N-M`` (from ``source_ref.location``)
    - ``text``   → ``lines N-M``
    - ``pdf``    → ``pages A-B``

    Falls back to ``_timestamp_label`` when no ``source_ref`` is attached
    (legacy jobs, unknown source types).
    """
    ref = section.get("source_ref")
    if isinstance(ref, dict):
        stype = (ref.get("source_type") or "").lower()
        if stype == "video":
            label = _timestamp_label(section)
            if label:
                return label
            loc = ref.get("location")
            return str(loc) if loc else ""
        loc = ref.get("location")
        if loc:
            return str(loc)
    return _timestamp_label(section)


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


_NONTECHNICAL_PATTERNS = re.compile(
    r"\b(intro(?:duction)?|outro|social\s*links?|subscribe|creator|end\s*card"
    r"|closing|wrap(?:ping)?\s*up|teaser|preview|channel"
    r"|patreon|patron|upcoming|schedule|announcement|project\s*plans?"
    r"|thanks\s*for\s*watching|like\s*and\s*subscribe|community"
    r"|support(?:ers)?|merchandise|merch|donation|sponsor(?:ed)?)\b"
    r"|\[META\]",
    re.IGNORECASE,
)


def _is_nontechnical_section(section: dict) -> bool:
    """Return True if a section has no technical content (intro/outro/social)."""
    title = _section_title(section)
    if _NONTECHNICAL_PATTERNS.search(title):
        # Also check if there are any real techniques — if so, keep it
        techniques = _merge_techniques(section)
        # Filter out generic non-technical "techniques"
        real_techniques = [
            t for t in techniques
            if not _NONTECHNICAL_PATTERNS.search(t)
        ]
        return len(real_techniques) == 0
    return False


def _compute_section_quality(section: dict, node_graphs: dict) -> dict:
    """Score a section's data richness and assign a quality tier.

    Returns a dict with ``quality_tier`` ("high" / "medium" / "low") and
    supporting metrics.
    """
    techniques = _merge_techniques(section)
    idx = section.get("section_index", 0)
    has_ng = idx in node_graphs
    analysis = _unwrap_analysis(section)
    annotations = analysis.get("annotations", [])
    if not isinstance(annotations, list):
        annotations = []
    summary_text = _get_summary_text(section)

    score = (
        min(len(techniques), 3)
        + (2 if has_ng else 0)
        + (1 if annotations else 0)
        + (1 if len(summary_text) > 50 else 0)
    )
    tier = "high" if score >= 4 else ("medium" if score >= 1 else "low")

    return {
        "techniques_count": len(techniques),
        "has_node_graph": has_ng,
        "annotation_count": len(annotations),
        "quality_tier": tier,
        "quality_score": score,
    }


def _fuzzy_dedup_techniques(techniques: list[str]) -> list[str]:
    """Remove near-duplicate techniques using normalized prefix matching.

    Two techniques are considered duplicates if the shorter one is a prefix
    of the longer one after normalization (lowercase, strip punctuation,
    collapse whitespace).  The longer (more specific) variant is kept.
    """
    if len(techniques) <= 1:
        return techniques

    def _normalize(t: str) -> str:
        return re.sub(r"[^a-z0-9 ]", "", t.lower()).strip()

    # Sort longest first so we keep the most specific variant
    indexed = [(i, t, _normalize(t)) for i, t in enumerate(techniques)]
    indexed.sort(key=lambda x: -len(x[2]))

    kept: list[tuple[int, str]] = []
    kept_norms: list[str] = []

    for orig_idx, text, norm in indexed:
        is_dup = False
        for existing_norm in kept_norms:
            # Check if one is a prefix of the other
            shorter, longer = (norm, existing_norm) if len(norm) <= len(existing_norm) else (existing_norm, norm)
            if longer.startswith(shorter):
                is_dup = True
                break
        if not is_dup:
            kept.append((orig_idx, text))
            kept_norms.append(norm)

    # Restore original order
    kept.sort(key=lambda x: x[0])
    return [t for _, t in kept]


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

    Handles three cases:
    1. Absolute paths from a renamed job directory — extract ``sections/`` portion
    2. Relative paths containing ``/sections/`` (project-root-relative, e.g.
       ``data/job-id/sections/...``) — extract the ``sections/`` portion
    3. Relative paths without ``sections/`` — resolve from CWD (e.g. annotated
       frames already at correct CWD-relative location)
    """
    p = Path(frame_path)
    # Extract sections/ portion from any path that contains the marker
    marker = "/sections/"
    idx = frame_path.find(marker)
    if idx != -1:
        rel_part = frame_path[idx + 1:]  # "sections/000/keyframes/..."
        return str(job_dir / rel_part)
    if not p.is_absolute():
        # Check if starts with "sections/" (job-relative)
        if frame_path.startswith("sections/") or frame_path.startswith("sections\\"):
            return str(job_dir / frame_path)
        # CWD-relative path (e.g. annotated frames) — resolve to absolute
        return str(p.resolve())
    return frame_path


def _file_content_hash(frame_path: str, output_dir: Path) -> str:
    """Compute a content hash for a frame file for deduplication.

    Returns the MD5 hex digest of the file contents, or falls back to the
    resolved path string if the file doesn't exist.
    """
    p = Path(frame_path)
    if not p.is_absolute():
        p = output_dir.parent / frame_path
    if not p.exists():
        # Re-root via _resolve_frame_path for renamed job dirs
        resolved = _resolve_frame_path(frame_path, output_dir.parent)
        p = Path(resolved)
    if p.exists():
        return hashlib.md5(p.read_bytes()).hexdigest()
    return frame_path  # fallback: use path as key


def _relative_path(frame_path: str, output_dir: Path) -> str:
    """Convert a frame path to relative from the output directory.

    Always resolves through the job directory (output_dir's parent) so that
    both absolute and relative input paths produce correct ``../sections/…``
    references.
    """
    job_dir = output_dir.parent
    resolved = _resolve_frame_path(frame_path, job_dir)
    try:
        return os.path.relpath(resolved, output_dir)
    except ValueError:
        return frame_path


# ---------------------------------------------------------------------------
# Cross-section deduplication — group repetitive consecutive sections
# ---------------------------------------------------------------------------


def _group_similar_sections(
    sections: list[dict], threshold: float = 0.7,
) -> list[list[dict]]:
    """Group consecutive sections with technique overlap above threshold.

    Returns a list of groups. Each group is a list of 1+ sections.
    """
    if not sections:
        return []

    groups: list[list[dict]] = [[sections[0]]]

    for section in sections[1:]:
        prev_techniques = set(_merge_techniques(groups[-1][-1]))
        curr_techniques = set(_merge_techniques(section))
        if prev_techniques and curr_techniques:
            union = prev_techniques | curr_techniques
            intersection = prev_techniques & curr_techniques
            overlap = len(intersection) / len(union) if union else 0
        else:
            overlap = 0

        if overlap >= threshold:
            groups[-1].append(section)
        else:
            groups.append([section])

    return groups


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
    frame_map, annotation_stats = _render_annotated_frames(sections, output_dir)

    # Build quality map for variant tiering
    node_graphs = context.get("node_graphs", {})
    quality_map = {
        s.get("section_index", 0): _compute_section_quality(s, node_graphs)
        for s in sections
    }

    # Render variant evidence tiered by importance
    variant_map = _render_variant_evidence(sections, output_dir, quality_map)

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

    # Build section-index → anchor-slug mapping for cross-references
    idx_to_slug: dict[int, str] = {}
    for section in sections:
        si = section.get("section_index", 0)
        idx_to_slug[si] = _heading_slug(section)

    # TOC placeholder — replaced after all content is rendered
    toc_marker = "<!-- TOC -->"
    lines.append(toc_marker)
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

    # -- Quick Reference ---------------------------------------------------
    quick_ref = _render_quick_reference(sections, context)
    if quick_ref:
        lines.extend(quick_ref)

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
                sec_links = []
                for s in sorted(secs):
                    slug = idx_to_slug.get(s)
                    if slug:
                        sec_links.append(f"[{s}](#{slug})")
                    # Skip section indices with no rendered heading — bare
                    # numbers add no navigational value.
                sec_str = ", ".join(sec_links)
                if not sec_links:
                    continue  # skip topic rows with no linkable sections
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
            if isinstance(evidence, str):
                evidence = [evidence]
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
            if params and isinstance(params, dict):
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
    node_graphs = context.get("node_graphs", {})
    if sections:
        # Classify sections by quality tier
        detailed_sections = []
        brief_sections = []
        for section in sections:
            if _is_nontechnical_section(section):
                continue
            quality = _compute_section_quality(section, node_graphs)
            if quality["quality_tier"] == "low":
                brief_sections.append(section)
            else:
                detailed_sections.append(section)

        if detailed_sections:
            lines.append("## Detailed Sections")
            lines.append("")
            section_groups = _group_similar_sections(detailed_sections, threshold=0.7)
            for group in section_groups:
                if len(group) == 1:
                    # Single-section group — render normally
                    section = group[0]
                    idx = section.get("section_index", 0)
                    sec_title = _strip_trailing_timestamp(_section_title(section))
                    ts_label = _reference_label(section)
                    heading = f"### {sec_title}"
                    if ts_label:
                        heading += f" ({ts_label})"
                    lines.append(heading)
                    lines.append("")

                    # Transition from previous section
                    ann = section.get("annotations", {})
                    if isinstance(ann, dict):
                        transition = ann.get("transition_from_previous", "")
                        if transition:
                            lines.append(f"*{transition}*")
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

                    # Merged techniques (exact + fuzzy dedup)
                    techniques = _fuzzy_dedup_techniques(
                        _merge_techniques(section, topic_index=topic_index)
                    )
                    if techniques:
                        lines.append("**Techniques:**")
                        lines.append("")
                        for t in techniques:
                            lines.append(f"- {t}")
                        lines.append("")

                    # Frame references — relative paths, content-hash dedup
                    key = f"S{idx}"
                    frames = frame_map.get(key, [])
                    seen_hashes: set[str] = set()
                    frame_count = 0
                    for j, fpath in enumerate(frames):
                        rel = _relative_path(fpath, output_dir)
                        content_hash = _file_content_hash(fpath, output_dir)
                        if content_hash in seen_hashes:
                            continue  # skip byte-identical frames
                        seen_hashes.add(content_hash)
                        alt = f"{sec_title} - frame {frame_count}"
                        lines.append(f"![{alt}]({rel})")
                        frame_count += 1
                    if frames:
                        lines.append("")

                    # Variant evidence — tiered by importance
                    _append_variant_evidence(
                        lines, variant_map.get(f"S{idx}", []), output_dir,
                    )

                    # Reference node graph diagram if available (full diagram in appendix)
                    ng_data = node_graphs.get(idx)
                    if ng_data:
                        ng = _normalize_node_graph(ng_data)
                        graph_title = ng["graph_title"]
                        if ng["mermaid"]:
                            lines.append(f"*See [Node Graph: {graph_title}](#node-graph-diagrams) below.*")
                            lines.append("")
                else:
                    # Grouped sections — render as progression
                    first = group[0]
                    last = group[-1]
                    first_title = _strip_trailing_timestamp(_section_title(first))
                    first_ts = _reference_label(first)
                    last_ts = _reference_label(last)

                    heading = f"### {first_title}"
                    if first_ts and last_ts:
                        ts_start = first_ts.split("\u2013")[0] if "\u2013" in first_ts else first_ts
                        ts_end = last_ts.split("\u2013")[-1] if "\u2013" in last_ts else last_ts
                        heading += f" ({ts_start}\u2013{ts_end})"
                    lines.append(heading)
                    lines.append("")

                    # Summary from first section
                    summary_text = _strip_step_prefix(_get_summary_text(first))
                    if summary_text:
                        lines.append(_truncate_sentences(summary_text, max_sentences=2))
                        lines.append("")

                    # Shared techniques across group
                    all_techniques = [set(_merge_techniques(s)) for s in group]
                    shared = set.intersection(*all_techniques) if all_techniques else set()

                    # Progression table
                    lines.append("| Section | Variation |")
                    lines.append("|---------|-----------|")
                    for s in group:
                        s_title = _strip_trailing_timestamp(_section_title(s))
                        s_techniques = set(_merge_techniques(s))
                        unique = s_techniques - shared
                        variation = ", ".join(sorted(unique)[:3]) if unique else "Base workflow"
                        lines.append(f"| {s_title} | {variation} |")
                    lines.append("")

                    # Shared techniques list
                    shared_list = _fuzzy_dedup_techniques(sorted(shared))
                    if shared_list:
                        lines.append("**Shared Techniques:**")
                        lines.append("")
                        for t in shared_list:
                            lines.append(f"- {t}")
                        lines.append("")

                    # Frames from first and last sections only
                    seen_hashes: set[str] = set()
                    for s in [first, last]:
                        s_idx = s.get("section_index", 0)
                        skey = f"S{s_idx}"
                        frames = frame_map.get(skey, [])
                        for j, fpath in enumerate(frames):
                            rel = _relative_path(fpath, output_dir)
                            content_hash = _file_content_hash(fpath, output_dir)
                            if content_hash in seen_hashes:
                                continue
                            seen_hashes.add(content_hash)
                            alt = f"{_strip_trailing_timestamp(_section_title(s))} - frame {j}"
                            lines.append(f"![{alt}]({rel})")
                    lines.append("")

                    # Variant evidence for all sections in the group
                    for s in group:
                        s_idx = s.get("section_index", 0)
                        _append_variant_evidence(
                            lines, variant_map.get(f"S{s_idx}", []), output_dir,
                        )

        if brief_sections:
            lines.append("## Brief Sections")
            lines.append("")
            for section in brief_sections:
                sec_title = _strip_trailing_timestamp(_section_title(section))
                ts_label = _reference_label(section)
                heading = f"### {sec_title}"
                if ts_label:
                    heading += f" ({ts_label})"
                lines.append(heading)
                lines.append("")
                summary_text = _strip_step_prefix(_get_summary_text(section))
                if summary_text:
                    lines.append(_truncate_sentences(summary_text, max_sentences=2))
                    lines.append("")

    # -- Collected Node Graph Diagrams -----------------------------------
    node_graphs = context.get("node_graphs", {})
    if node_graphs:
        lines.append("## Node Graph Diagrams")
        lines.append("")
        for si in sorted(node_graphs.keys()):
            ng = _normalize_node_graph(node_graphs[si])
            title = ng["graph_title"]
            mermaid_code = ng["mermaid"]
            flow_desc = ng["data_flow_description"]
            graph_type = ng["graph_type"]
            software = ng["software"]

            sec_title = idx_to_title.get(si, f"Section {si}")
            lines.append(f"### {title}")
            lines.append("")
            meta_parts = []
            if software:
                meta_parts.append(f"**Software:** {software}")
            if graph_type:
                meta_parts.append(f"**Type:** {graph_type}")
            meta_parts.append(f"**Section:** {sec_title}")
            lines.append(" | ".join(meta_parts))
            lines.append("")
            if flow_desc:
                lines.append(flow_desc)
                lines.append("")
            if mermaid_code:
                lines.append(mermaid_code)
                lines.append("")

            nodes = ng.get("nodes", [])
            if nodes:
                lines.append("**Nodes:**")
                lines.append("")
                for node in nodes:
                    label = node.get("label", node.get("id", "?"))
                    ntype = node.get("type", "")
                    params = node.get("parameters", {})
                    if not isinstance(params, dict):
                        params = {}
                    param_str = ", ".join(f"{k}={v}" for k, v in params.items()) if params else ""
                    entry = f"- **{label}** ({ntype})"
                    if param_str:
                        entry += f" -- {param_str}"
                    lines.append(entry)
                lines.append("")

            figures = ng.get("generated_figures", [])
            if figures:
                lines.append("**Visual Reference:**")
                lines.append("")
                for fig in figures:
                    fig_path = fig.get("path", "")
                    caption = fig.get("caption", "Visual reference")
                    lines.append(f"![{caption}]({fig_path})")
                lines.append("")

    # -- Collected Code Examples -------------------------------------------
    code_blocks_ctx = context.get("code_blocks", {})
    if code_blocks_ctx:
        all_blocks = []
        for si in sorted(code_blocks_ctx.keys()):
            cb = _normalize_code_blocks(code_blocks_ctx[si])
            sec_title = idx_to_title.get(si, f"Section {si}")
            for block in cb["code_blocks"]:
                block = dict(block)
                block["_section_title"] = sec_title
                block["_section_index"] = si
                all_blocks.append(block)

        consolidated = _consolidate_code_blocks(all_blocks)

        if consolidated:
            lines.append("## Code Examples")
            lines.append("")
            for block in consolidated:
                lang = block["language"]
                context_desc = block["context"]
                source = block["source"]
                complete = block["complete"]
                sec_title = block.get("_section_title", "")

                meta_parts = [f"**Language:** {lang}"]
                if sec_title:
                    meta_parts.append(f"**Section:** {sec_title}")
                if source != "visual":
                    meta_parts.append(f"**Source:** {source}")
                if not complete:
                    meta_parts.append("**Note:** partially visible")
                lines.append(" | ".join(meta_parts))
                lines.append("")
                lines.append(f"```{lang}")
                lines.append(block["code"])
                lines.append("```")
                lines.append("")
                if context_desc:
                    lines.append(f"> {context_desc}")
                    lines.append("")

    # -- Mathematical Formulas ---------------------------------------------
    equation_entries = _equation_entries(context)
    if equation_entries:
        lines.append("## Mathematical Formulas")
        lines.append("")
        for si in sorted(equation_entries.keys()):
            eq_data = equation_entries[si]
            sec_title = idx_to_title.get(si, f"Section {si}")
            for eq in eq_data["equations"]:
                lines.append(f"### {eq['name']} ({sec_title})")
                lines.append("")
                rendered = _sanitize_latex_for_markdown(eq["latex"])
                # rendered may contain newlines (multi-line $$ or code fence)
                for rl in rendered.split("\n"):
                    lines.append(rl)
                lines.append("")
                if eq["description"]:
                    lines.append(f"> {eq['description']}")
                    lines.append("")
                variables = eq.get("variables", {})
                if variables:
                    var_parts = [f"${_sanitize_inline_latex(k)}$ = {v}" for k, v in variables.items()]
                    lines.append(f"**Variables:** {', '.join(var_parts)}")
                    lines.append("")
                if not eq["complete"]:
                    lines.append("*Note: partially visible in frame*")
                    lines.append("")

    # -- Shader Code (derived from node graphs) ----------------------------
    shader_entries = _shader_math_entries(context)
    if shader_entries:
        lines.append("## Shader Code")
        lines.append("")
        for si in sorted(shader_entries.keys()):
            sm = shader_entries[si]
            title = sm.get("graph_title", f"Section {si}")
            sec_title = idx_to_title.get(si, f"Section {si}")
            flow_desc = sm.get("data_flow_description", "")

            lines.append(f"### {title}")
            lines.append("")
            lines.append(f"**Section:** {sec_title}")
            lines.append("")
            if flow_desc:
                lines.append(f"**Data flow:** {flow_desc}")
                lines.append("")

            # HLSL code block
            hlsl = sm.get("hlsl", "")
            if _has_code(hlsl):
                lines.append("```hlsl")
                lines.append(hlsl)
                lines.append("```")
                lines.append("")

            # Named functions
            functions = sm.get("functions", [])
            if functions:
                for fn in functions:
                    if not isinstance(fn, dict):
                        continue
                    fname = fn.get("name", "unnamed")
                    desc = fn.get("description", "")
                    if desc:
                        lines.append(f"**`{fname}`**: {desc}")
                        lines.append("")

            # LaTeX math
            math_entries = sm.get("math", [])
            if math_entries:
                lines.append("**Math:**")
                lines.append("")
                for m in math_entries:
                    if not isinstance(m, dict):
                        continue
                    concept = m.get("concept", "")
                    latex = m.get("latex", "")
                    variables = m.get("variables", {})
                    if concept:
                        lines.append(f"*{concept}:*")
                        lines.append("")
                    if latex:
                        lines.append(f"$${latex}$$")
                        lines.append("")
                    if variables and isinstance(variables, dict):
                        lines.append("| Variable | Meaning |")
                        lines.append("|----------|---------|")
                        for sym, meaning in variables.items():
                            lines.append(f"| ${sym}$ | {meaning} |")
                        lines.append("")

    # -- Generate TOC from rendered headings and replace placeholder --------
    toc_lines = ["## Table of Contents", ""]
    for line in lines:
        if line.startswith("## ") and line != "## Table of Contents":
            heading_text = line[3:]
            slug = _slugify(heading_text)
            toc_lines.append(f"- [{heading_text}](#{slug})")
        elif line.startswith("### "):
            heading_text = line[4:]
            slug = _slugify(heading_text)
            toc_lines.append(f"  - [{heading_text}](#{slug})")
    toc_lines.append("")

    # Replace the TOC marker
    text = "\n".join(lines)
    text = text.replace(toc_marker, "\n".join(toc_lines))

    output_path = output_dir / "knowledge.md"
    output_path.write_text(text)
    return output_path


# ---------------------------------------------------------------------------
# skill.md — actionable skill guide
# ---------------------------------------------------------------------------


def _sanitize_mermaid_labels(mermaid: str) -> str:
    """Replace ``\\n`` with ``<br/>`` inside square-bracket labels in mermaid diagrams."""
    def _fix_label(match: re.Match) -> str:
        content = match.group(1).replace("\\n", "<br/>")
        return f"[{content}]"
    return re.sub(r'\[([^\]]+)\]', _fix_label, mermaid)


def _normalize_node_graph(ng: dict) -> dict:
    """Normalize analyze_node_graph result into expected shape.

    Handles field name variations, wraps bare mermaid in fences, and
    sanitizes ``\\n`` to ``<br/>`` inside node labels so mermaid renders.
    """
    if not isinstance(ng, dict):
        return {}

    mermaid = ng.get("mermaid", ng.get("mermaid_code", ng.get("diagram", "")))
    if mermaid and not mermaid.strip().startswith("```"):
        mermaid = f"```mermaid\n{mermaid}\n```"
    if mermaid:
        mermaid = _sanitize_mermaid_labels(mermaid)

    return {
        "graph_title": ng.get("graph_title", ng.get("title", "Node Graph")),
        "graph_type": ng.get("graph_type", ng.get("type", "")),
        "software": ng.get("software", ""),
        "mermaid": mermaid,
        "nodes": ng.get("nodes", []),
        "connections": ng.get("connections", []),
        "data_flow_description": ng.get("data_flow_description", ng.get("description", "")),
        "generated_figures": ng.get("generated_figures", ng.get("figures", [])),
    }


def _normalize_code_blocks(result: dict) -> dict:
    """Normalize extract_code_blocks result into expected shape.

    Accepts field name variations and normalizes language tags to lowercase.
    """
    if not isinstance(result, dict):
        return {"code_blocks": [], "summary": ""}

    blocks = result.get("code_blocks", result.get("code_examples", result.get("blocks", [])))
    if not isinstance(blocks, list):
        blocks = []

    normalized = []
    for block in blocks:
        if not isinstance(block, dict) or not block.get("code"):
            continue
        normalized.append({
            "code": block["code"].strip(),
            "language": (block.get("language", "text") or "text").lower(),
            "source": block.get("source", "visual"),
            "context": block.get("context", ""),
            "frame_index": block.get("frame_index"),
            "timestamp": block.get("timestamp"),
            "complete": block.get("complete", True),
        })

    return {
        "code_blocks": normalized,
        "summary": result.get("summary", ""),
    }


def _fix_text_underscores(latex: str) -> str:
    r"""Replace underscores inside \text{} blocks to avoid markdown italic.

    \text{left_context} → \text{left context}
    Also handles escaped underscores: \text{left\_context} → \text{left context}
    """
    import re as _re

    def _clean(m: "_re.Match[str]") -> str:
        inner = m.group(1).replace("\\_", " ").replace("_", " ")
        return f"\\text{{{inner}}}"

    return _re.sub(r"\\text\{([^}]*)\}", _clean, latex)


def _sanitize_inline_latex(latex: str) -> str:
    """Sanitize a LaTeX fragment for use inside $...$ inline math.

    Replaces characters that clash with markdown parsing.
    """
    latex = _fix_text_underscores(latex)
    # Pipe chars → \vert (markdown table clash)
    latex = latex.replace("\\|", "\\lVert ").replace("|", "\\vert ")
    return latex


def _algorithmic_to_pseudocode(latex: str) -> str:
    """Convert LaTeX algorithmic environment to readable plain-text pseudocode."""
    import re as _re

    text = latex
    # Strip environment wrappers
    text = text.replace("\\begin{algorithmic}", "")
    text = text.replace("\\end{algorithmic}", "")

    # Convert LaTeX commands to readable pseudocode
    text = text.replace("\\State", "")
    text = text.replace("\\textbf{Input:}", "INPUT:")
    text = text.replace("\\textbf{Output:}", "OUTPUT:")
    text = text.replace("\\textbf{input:}", "INPUT:")
    text = text.replace("\\textbf{output:}", "OUTPUT:")
    text = text.replace("\\textbf{return}", "return")
    text = text.replace("\\textbf{break}", "break")
    text = text.replace("\\textbf{and}", "and")
    text = text.replace("\\textbf{or}", "or")
    text = text.replace("\\textbf{not}", "not")
    text = text.replace("\\textbf{true}", "true")
    text = text.replace("\\textbf{false}", "false")
    text = text.replace("\\textbf{nil}", "nil")
    text = text.replace("\\textbf{null}", "null")

    # Control flow
    text = _re.sub(r"\\While\{(.*?)\}", r"WHILE \1:", text)
    text = text.replace("\\EndWhile", "END WHILE")
    text = _re.sub(r"\\If\{(.*?)\}", r"IF \1:", text)
    text = text.replace("\\EndIf", "END IF")
    text = _re.sub(r"\\ElsIf\{(.*?)\}", r"ELSE IF \1:", text)
    text = text.replace("\\Else", "ELSE:")
    text = _re.sub(r"\\ForAll\{(.*?)\}", r"FOR ALL \1:", text)
    text = _re.sub(r"\\For\{(.*?)\}", r"FOR \1:", text)
    text = text.replace("\\EndFor", "END FOR")
    text = _re.sub(r"\\Return\{?(.*?)\}?$", r"RETURN \1", text)
    text = _re.sub(r"\\Comment\{([^}]*)\}", r"  // \1", text)

    # Strip remaining LaTeX formatting
    text = _re.sub(r"\\text\{([^}]*)\}", r"\1", text)
    text = _re.sub(r"\\texttt\{([^}]*)\}", r"\1", text)
    text = _re.sub(r"\\textbf\{([^}]*)\}", r"\1", text)
    text = _re.sub(r"\\textit\{([^}]*)\}", r"\1", text)
    text = _re.sub(r"\\mathbf\{([^}]*)\}", r"\1", text)
    text = _re.sub(r"\\mathcal\{([^}]*)\}", r"\1", text)
    text = _re.sub(r"\\mathrm\{([^}]*)\}", r"\1", text)

    # Math symbols to unicode/ascii
    text = text.replace("\\gets", "←")
    text = text.replace("\\leftarrow", "←")
    text = text.replace("\\rightarrow", "→")
    text = text.replace("\\Rightarrow", "⇒")
    text = text.replace("\\leq", "≤")
    text = text.replace("\\geq", "≥")
    text = text.replace("\\neq", "≠")
    text = text.replace("\\times", "×")
    text = text.replace("\\cdot", "·")
    text = text.replace("\\infty", "∞")
    text = text.replace("\\emptyset", "∅")
    text = text.replace("\\in", "∈")
    text = text.replace("\\notin", "∉")
    text = text.replace("\\subset", "⊂")
    text = text.replace("\\forall", "∀")
    text = text.replace("\\exists", "∃")
    text = text.replace("\\mid", "|")
    text = text.replace("\\lVert ", "||")
    text = text.replace("\\vert ", "|")
    text = text.replace("\\quad", "  ")
    text = text.replace("\\;", " ")
    text = text.replace("\\,", " ")
    text = text.replace("\\!", "")

    # Math notation to readable text
    text = _re.sub(r"\\frac\{([^}]*)\}\{([^}]*)\}", r"(\1)/(\2)", text)
    text = _re.sub(r"\\sqrt\{([^}]*)\}", r"sqrt(\1)", text)
    text = _re.sub(r"\\hat\{([^}]*)\}", r"\1̂", text)
    text = _re.sub(r"\\bar\{([^}]*)\}", r"\1̄", text)
    text = _re.sub(r"\\tilde\{([^}]*)\}", r"\1̃", text)
    text = _re.sub(r"\\vec\{([^}]*)\}", r"\1⃗", text)
    text = _re.sub(r"\\dot\{([^}]*)\}", r"\1̇", text)
    text = _re.sub(r"\\sum_\{([^}]*)\}", r"Σ_{\1}", text)
    text = text.replace("\\sum", "Σ")
    text = text.replace("\\prod", "Π")
    text = text.replace("\\ldots", "...")
    text = text.replace("\\cdots", "...")
    text = text.replace("\\dots", "...")
    text = text.replace("\\alpha", "α")
    text = text.replace("\\beta", "β")
    text = text.replace("\\gamma", "γ")
    text = text.replace("\\delta", "δ")
    text = text.replace("\\epsilon", "ε")
    text = text.replace("\\varepsilon", "ε")
    text = text.replace("\\theta", "θ")
    text = text.replace("\\lambda", "λ")
    text = text.replace("\\mu", "μ")
    text = text.replace("\\nu", "ν")
    text = text.replace("\\pi", "π")
    text = text.replace("\\rho", "ρ")
    text = text.replace("\\sigma", "σ")
    text = text.replace("\\tau", "τ")
    text = text.replace("\\phi", "φ")
    text = text.replace("\\varphi", "φ")
    text = text.replace("\\psi", "ψ")
    text = text.replace("\\omega", "ω")
    text = text.replace("\\Omega", "Ω")
    text = text.replace("\\Delta", "Δ")
    text = text.replace("\\Sigma", "Σ")
    text = text.replace("\\ell", "ℓ")

    # Clean up remaining LaTeX artifacts
    text = _re.sub(r"\$([^$]*)\$", r"\1", text)  # strip inline $...$
    text = text.replace("\\\\", "")  # line breaks
    text = text.replace("\\{", "{")
    text = text.replace("\\}", "}")
    text = _re.sub(r"_\{([^}]*)\}", r"_\1", text)  # _{sub} → _sub
    text = _re.sub(r"\^\{([^}]*)\}", r"^\1", text)  # ^{sup} → ^sup
    text = text.replace("\\", "")  # any remaining backslashes

    # Clean up whitespace
    result_lines = []
    for line in text.split("\n"):
        stripped = line.strip()
        if stripped:
            result_lines.append(stripped)
    return "\n".join(result_lines)


def _sanitize_latex_for_markdown(latex: str) -> str:
    """Sanitize LaTeX and wrap for markdown rendering.

    Returns one or more lines ready to append. Strategy:
    - \\begin{algorithmic} → code fence (KaTeX doesn't support it)
    - \\begin{aligned/cases/pmatrix} → display $$ with $$ on own lines
    - Pipes → \\lvert/\\rvert (markdown table clash)
    - Underscores in \\text{} → spaces
    - Everything else → single-line $$
    """
    import re as _re

    # Algorithmic environments: KaTeX can't render → convert to readable pseudocode
    if "\\State" in latex or "\\While" in latex or "\\For" in latex:
        return "```\n" + _algorithmic_to_pseudocode(latex) + "\n```"

    # Fix underscores in \text{} blocks
    latex = _fix_text_underscores(latex)

    # Replace bare pipes used for norms: ||x|| → \lVert x \rVert, |x| → \lvert x \rvert
    # But preserve \mid (set-builder notation)
    latex = latex.replace("\\|", "\\lVert ")
    # Replace remaining bare | with \vert (avoid markdown table parsing)
    latex = _re.sub(r'(?<!\\)(?<!\|)\|(?!\|)', r'\\vert ', latex)

    # Multi-line: if contains \n, use $$ on separate lines
    if "\n" in latex:
        return f"$$\n{latex}\n$$"

    # Display block for environments KaTeX supports
    if "\\begin{" in latex:
        return f"$$\n{latex}\n$$"

    # Single-line display math
    return f"$${latex}$$"


def _normalize_equations(result: dict) -> dict:
    """Normalize extract_equations result."""
    if not isinstance(result, dict):
        return {"equations": [], "summary": ""}

    equations = result.get("equations", result.get("formulas", []))
    if not isinstance(equations, list):
        equations = []

    normalized = []
    for eq in equations:
        if not isinstance(eq, dict) or not eq.get("latex"):
            continue
        normalized.append({
            "latex": eq["latex"].strip(),
            "name": eq.get("name", "Equation"),
            "description": eq.get("description", ""),
            "variables": eq.get("variables", {}),
            "frame_index": eq.get("frame_index"),
            "complete": eq.get("complete", True),
        })

    return {
        "equations": normalized,
        "summary": result.get("summary", ""),
    }


def _equation_entries(context: dict) -> dict:
    """Normalized extract_equations results that hold at least one equation, by section index."""
    entries = {}
    for si, raw in (context.get("equations") or {}).items():
        eq_data = _normalize_equations(raw)
        if eq_data["equations"]:
            entries[si] = eq_data
    return entries


def _has_code(text) -> bool:
    """Whether *text* holds anything besides whitespace and // or /* */ comments."""
    if not isinstance(text, str):
        return False
    stripped = re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)
    return any(line.split("//", 1)[0].strip() for line in stripped.splitlines())


def _shader_math_entries(context: dict) -> dict:
    """derive_shader_math results with code or math to show, by section index.

    Left out: a result derived from a graph that is not a shader (a flowchart, gameplay
    logic, a Houdini network), which older jobs translated anyway, and a result whose hlsl
    is only a comment explaining there is no shader.
    """
    node_graphs = context.get("node_graphs") or {}
    entries = {}
    for si, sm in (context.get("shader_math") or {}).items():
        if not isinstance(sm, dict):
            continue
        if si in node_graphs and not is_shader_graph(node_graphs[si]):
            continue
        has_functions = any(
            isinstance(fn, dict) and _has_code(fn.get("body")) for fn in sm.get("functions") or []
        )
        has_math = any(
            isinstance(m, dict) and str(m.get("latex") or "").strip() for m in sm.get("math") or []
        )
        if _has_code(sm.get("hlsl")) or has_functions or has_math:
            entries[si] = sm
    return entries


def _extract_function_name(code: str) -> str | None:
    """Extract the primary function name from a code block."""
    m = re.search(
        r'(?:public\s+|private\s+|protected\s+|internal\s+|static\s+)*'
        r'(?:void|float|int|bool|string|Vector[234]|double|var|\w+)\s+'
        r'(\w+)\s*\(',
        code,
    )
    return m.group(1) if m else None


def _consolidate_code_blocks(blocks: list[dict]) -> list[dict]:
    """Deduplicate code blocks by function name, keeping the most complete version."""
    if not blocks:
        return []

    by_name: dict[str, list[dict]] = {}
    for block in blocks:
        name = _extract_function_name(block["code"])
        key = name if name else block["code"][:60]
        by_name.setdefault(key, []).append(block)

    consolidated = []
    for name, versions in by_name.items():
        if len(versions) == 1:
            consolidated.append(versions[0])
        else:
            best = max(versions, key=lambda b: len(b["code"]))
            best = dict(best)
            ctx = best.get("context", "")
            best["context"] = f"{ctx} (final version; evolved across {len(versions)} sections)".strip()
            consolidated.append(best)
    return consolidated


def _extract_skill_parameters(context: dict) -> dict[str, list[str]]:
    """Extract concrete parameter values from operations sequences per skill_ref.

    Returns a dict mapping skill_ref (e.g. "s1") to a list of
    "param_name: value" strings.
    """
    ops_data = context.get("operations", {})
    if not isinstance(ops_data, dict):
        return {}

    operations = {op["id"]: op for op in ops_data.get("operations", []) if isinstance(op, dict)}
    sequences = ops_data.get("sequences", [])
    if not sequences:
        return {}

    result: dict[str, list[str]] = {}
    for seq in sequences:
        skill_ref = seq.get("skill_ref", "")
        if not skill_ref:
            continue
        bindings = seq.get("bindings", {})
        if not isinstance(bindings, dict):
            bindings = {}
        params: list[str] = []
        for binding_key, value in bindings.items():
            # binding_key format: "op_001.param_name"
            parts = binding_key.split(".", 1)
            if len(parts) == 2:
                op_id, param_name = parts
                op = operations.get(op_id, {})
                op_name = op.get("name", op_id)
                params.append(f"{param_name}={value} ({op_name})")
        if params:
            result[skill_ref] = params
    return result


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
    idx_to_slug: dict[int, str] = {}
    for section in sections:
        si = section.get("section_index", 0)
        idx_to_slug[si] = _heading_slug(section)
    skill_params = _extract_skill_parameters(context)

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
        emitted_params: set[str] = set()  # track params already shown
        first_skill_with_params: str | None = None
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
            how_to = s.get("how_to", "")
            if how_to:
                lines.append(how_to)
                lines.append("")
            if techniques:
                lines.append("**Techniques:**")
                lines.append("")
                for t in techniques:
                    lines.append(f"- {t}")
                lines.append("")
            # Inject concrete parameter values, deduplicating across skills
            params = skill_params.get(sid, [])
            if params:
                novel = [p for p in params if p not in emitted_params]
                if novel:
                    lines.append("**Parameters:**")
                    lines.append("")
                    for p in novel:
                        lines.append(f"- `{p}`")
                        emitted_params.add(p)
                    if first_skill_with_params is None:
                        first_skill_with_params = sid
                    lines.append("")
                elif first_skill_with_params:
                    lines.append(f"*Parameters: same as {first_skill_with_params}*")
                    lines.append("")
            if sec_refs:
                ref_strs = []
                for r in sec_refs:
                    title_text = idx_to_title.get(r, f"Section {r}")
                    slug = idx_to_slug.get(r)
                    if slug:
                        ref_strs.append(f"[{title_text}](knowledge.md#{slug})")
                    else:
                        ref_strs.append(title_text)
                        logging.getLogger(__name__).warning(
                            "Section ref %s not found in sections", r
                        )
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
        equation_entries = _equation_entries(context)
        shader_entries = _shader_math_entries(context)
        for section in sections:
            idx = section.get("section_index", 0)
            sec_title = _strip_trailing_timestamp(_section_title(section))
            ts_label = _reference_label(section)
            label = sec_title
            if ts_label:
                label += f" ({ts_label})"
            keyframe_paths = section.get("keyframe_paths", [])
            if keyframe_paths:
                descs = _frame_descriptions(section)
                lines.append(f"**{label}:**")
                lines.append("")
                seen_hashes: set[str] = set()
                frame_count = 0
                for j, fpath in enumerate(keyframe_paths):
                    rel = _relative_path(fpath, output_dir)
                    content_hash = _file_content_hash(fpath, output_dir)
                    if content_hash in seen_hashes:
                        continue  # skip byte-identical frames
                    seen_hashes.add(content_hash)
                    # Limit to 1 representative frame per section
                    if frame_count >= 1:
                        continue
                    alt = f"{sec_title} - frame {frame_count}"
                    lines.append(f"- [{alt}]({rel})")
                    frame_count += 1
                # Reference node graph diagram if available
                node_graphs = context.get("node_graphs", {})
                if idx in node_graphs:
                    ng_title = _normalize_node_graph(node_graphs[idx])["graph_title"]
                    lines.append(f"  - *See `knowledge.md` for {ng_title} diagram*")
                # Reference code examples if available
                code_blocks_ctx = context.get("code_blocks", {})
                if idx in code_blocks_ctx:
                    lines.append(f"  - *See `knowledge.md` for code examples*")
                if idx in equation_entries:
                    lines.append(f"  - *See `knowledge.md` for mathematical formulas*")
                if idx in shader_entries:
                    sm_title = shader_entries[idx].get("graph_title", "shader code")
                    lines.append(f"  - *See `knowledge.md` for {sm_title} shader code*")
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


# ---------------------------------------------------------------------------
# Compact and JSON export formats
# ---------------------------------------------------------------------------


def compile_compact_doc(result: dict) -> str:
    """Generate a compact version of knowledge.md.

    Includes section titles and key techniques only.  Skips variant analysis,
    frame descriptions, and detailed annotations.  Keeps the core knowledge
    structure (principles, patterns, optimization strategies).
    """
    video_meta = result.get("video_meta", {})
    summary_raw = result.get("summary", {})
    abstract_raw = result.get("abstract", {})
    sections = result.get("sections", [])

    title = video_meta.get("title", "Knowledge Document (Compact)")
    compiled_summary = _normalize_compiled_summary(summary_raw)
    abstract = _normalize_abstract(abstract_raw)

    lines: list[str] = []

    lines.append(f"# {title}")
    lines.append("")

    if compiled_summary:
        lines.append(compiled_summary)
        lines.append("")

    # Core principles
    principles = abstract.get("core_principles", [])
    if principles:
        lines.append("## Core Principles")
        lines.append("")
        for p in principles:
            name = p.get("name", "Unnamed")
            desc = p.get("description", "")
            lines.append(f"- **{name}**: {desc}")
        lines.append("")

    # Design patterns
    patterns = abstract.get("design_patterns", [])
    if patterns:
        lines.append("## Design Patterns")
        lines.append("")
        for dp in patterns:
            name = dp.get("name", "Unnamed")
            desc = dp.get("description", "")
            lines.append(f"- **{name}**: {desc}")
        lines.append("")

    # Optimization strategies
    opt_strategies = abstract.get("optimization_strategies", [])
    if opt_strategies:
        lines.append("## Optimization Strategies")
        lines.append("")
        for opt in opt_strategies:
            name = opt.get("name", "Unnamed")
            desc = opt.get("description", "")
            lines.append(f"- **{name}**: {desc}")
        lines.append("")

    # Sections — title and key techniques only
    if sections:
        lines.append("## Sections")
        lines.append("")
        for section in sections:
            sec_title = _section_title(section)
            ts = _reference_label(section)
            heading = sec_title
            if ts:
                heading += f" ({ts})"
            techniques = _merge_techniques(section)
            lines.append(f"### {heading}")
            lines.append("")
            if techniques:
                for t in techniques:
                    lines.append(f"- {t}")
                lines.append("")

    return "\n".join(lines)


def compile_json_export(result: dict) -> dict:
    """Return a structured JSON-serializable dict from the COMPILE_DOCUMENTS result.

    Extracts all sections, techniques, and operations into a clean dict
    suitable for programmatic consumption.
    """
    video_meta = result.get("video_meta", {})
    summary_raw = result.get("summary", {})
    abstract_raw = result.get("abstract", {})
    skill_raw = result.get("skill", {})
    sections = result.get("sections", [])

    compiled_summary = _normalize_compiled_summary(summary_raw)
    abstract = _normalize_abstract(abstract_raw)
    skill = _normalize_skill(skill_raw)

    section_entries = []
    for section in sections:
        sec_title = _section_title(section)
        techniques = _merge_techniques(section)
        summary_text = _get_summary_text(section)
        ts = _normalize_timestamp_range(
            _unwrap_summary(section).get("timestamp_range")
        )
        if not ts:
            ts = _normalize_timestamp_range(section.get("timestamp_range"))
        entry: dict = {
            "section_index": section.get("section_index", 0),
            "title": sec_title,
            "techniques": techniques,
            "summary": summary_text,
        }
        if ts:
            entry["timestamp_range"] = ts
        section_entries.append(entry)

    export: dict = {
        "title": video_meta.get("title", ""),
        "url": video_meta.get("url", ""),
        "duration": video_meta.get("duration"),
        "summary": compiled_summary,
        "core_principles": abstract.get("core_principles", []),
        "design_patterns": abstract.get("design_patterns", []),
        "optimization_strategies": abstract.get("optimization_strategies", []),
        "skill": {
            "name": skill.get("skill_name", ""),
            "category": skill.get("skill_category", ""),
            "difficulty": skill.get("difficulty", ""),
        } if skill else {},
        "sections": section_entries,
    }

    # Include operations if present
    operations = result.get("operations")
    if operations:
        export["operations"] = operations

    return export


def build_references_section(sources: list[dict]) -> str:
    """Build an IEEE-formatted References section from source metadata."""
    if not sources:
        return ""
    lines = ["\n## References\n"]
    for i, src in enumerate(sources, 1):
        title = src.get("title", "Unknown")
        url = src.get("url")
        source_type = src.get("source_type", "")
        if source_type in ("video", "web") and url:
            lines.append(f"[{i}] {title}. [Online]. Available: {url}\n")
        else:
            lines.append(f"[{i}] {title}\n")
    return "\n".join(lines)


def build_further_exploration_section(
    deferred: list[dict],
    discovered_refs: list[dict] | None = None,
) -> str:
    """Build the Further Exploration section for knowledge.md."""
    if not deferred and not discovered_refs:
        return ""
    lines = [
        "\n## Further Exploration\n",
        "Sources identified as relevant but not processed in this pass.",
        "Re-submit this topic to incorporate existing results and prioritize these.\n",
    ]
    if deferred:
        lines.append("### High Priority\n")
        lines.append("| Source | Type | Score | Rationale |")
        lines.append("|--------|------|-------|-----------|")
        for d in sorted(deferred, key=lambda x: x.get("score", 0), reverse=True):
            lines.append(
                f"| {d.get('title', 'Unknown')} | {d.get('source_type', '')} "
                f"| {d.get('score', 0):.2f} "
                f"| {d.get('defer_reason', d.get('rationale', ''))} |"
            )
        lines.append("")
    if discovered_refs:
        lines.append("### References Discovered During Processing\n")
        lines.append("| Source | Cited By | Context |")
        lines.append("|--------|----------|---------|")
        for r in discovered_refs:
            lines.append(
                f"| {r.get('title', 'Unknown')} "
                f"| {r.get('cited_by', '')} "
                f"| {r.get('context', '')} |"
            )
        lines.append("")
    return "\n".join(lines)


def compile_documents(result: dict, export_format: str = "full") -> dict:
    """Compile export documents in the requested format.

    Args:
        result: The COMPILE_DOCUMENTS task result (context dict with
                video_meta, summary, abstract, skill, sections, etc.)
        export_format: ``"full"`` (default), ``"compact"``, or ``"json"``

    Returns:
        dict with keys like ``"knowledge_md"``, ``"skill_md"``, ``"structured_data"``
        depending on the format.
    """
    if export_format == "compact":
        return {"knowledge_md": compile_compact_doc(result)}
    elif export_format == "json":
        return {"structured_data": compile_json_export(result)}
    else:  # "full"
        return {
            "knowledge_md": compile_knowledge_doc(result, Path(".")),
            "skill_md": compile_skill_doc(result, Path(".")),
        }
