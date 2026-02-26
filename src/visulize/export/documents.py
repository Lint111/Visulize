"""Compile COMPILE_DOCUMENTS results into knowledge.md and skill.md."""

from __future__ import annotations

import logging
import re
from pathlib import Path

logger = logging.getLogger("visulize.export.documents")


def _slugify(text: str) -> str:
    """Convert text to a URL-friendly slug."""
    return re.sub(r"[^a-z0-9-]", "", re.sub(r"\s+", "-", text.lower().strip()))[:60]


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
            source = Path(frame_path)
            if not source.exists() or not annotations:
                frame_outputs.append(str(frame_path))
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
                frame_outputs.append(str(frame_path))

        result[key] = frame_outputs

    return result


def compile_knowledge_doc(context: dict, output_dir: Path) -> Path:
    """Produce ``knowledge.md`` -- a human-readable reference guide.

    Parameters
    ----------
    context:
        The COMPILE_DOCUMENTS task context dict.
    output_dir:
        Directory where the document and annotated frames are written.

    Returns
    -------
    Path to the written ``knowledge.md``.
    """
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    video_meta = context.get("video_meta", {})
    summary = context.get("summary", {})
    abstract = context.get("abstract", {})
    sections = context.get("sections", [])

    title = video_meta.get("title", "Knowledge Document")
    compiled_summary = (
        summary.get("compiled_summary", "") if isinstance(summary, dict) else ""
    )
    techniques = (
        abstract.get("techniques", []) if isinstance(abstract, dict) else []
    )

    # Render annotated frames (best-effort).
    frame_map = _render_annotated_frames(sections, output_dir)

    lines: list[str] = []

    # -- Title -----------------------------------------------------------
    lines.append(f"# {title}")
    lines.append("")

    if video_meta.get("url"):
        lines.append(f"**Source:** {video_meta['url']}")
        lines.append("")

    # -- Overview --------------------------------------------------------
    lines.append("## Overview")
    lines.append("")
    lines.append(compiled_summary or "No summary available.")
    lines.append("")

    # -- Techniques ------------------------------------------------------
    if techniques:
        lines.append("## Techniques")
        lines.append("")
        for tech in techniques:
            name = tech.get("name", "Unnamed")
            desc = tech.get("description", "")
            params = tech.get("parameters", {})
            lines.append(f"### {name}")
            lines.append("")
            if desc:
                lines.append(desc)
                lines.append("")
            if params:
                lines.append("**Parameters:**")
                lines.append("")
                for pk, pv in params.items():
                    lines.append(f"- `{pk}`: {pv}")
                lines.append("")

    # -- Sections with evidence ------------------------------------------
    if sections:
        lines.append("## Sections")
        lines.append("")
        for section in sections:
            idx = section.get("section_index", 0)
            analysis = section.get("analysis", {})
            sec_summary = section.get("summary", {})

            lines.append(f"### Section {idx}")
            lines.append("")

            analysis_desc = (
                analysis.get("description", "")
                if isinstance(analysis, dict)
                else ""
            )
            summary_text = (
                sec_summary.get("text", "")
                if isinstance(sec_summary, dict)
                else ""
            )

            if summary_text:
                lines.append(summary_text)
                lines.append("")
            if analysis_desc:
                lines.append(f"**Visual:** {analysis_desc}")
                lines.append("")

            # Frame references
            key = f"S{idx}"
            frames = frame_map.get(key, [])
            for j, fpath in enumerate(frames):
                lines.append(f"![S{idx}:F{j}]({fpath})")
            if frames:
                lines.append("")

    output_path = output_dir / "knowledge.md"
    output_path.write_text("\n".join(lines))
    return output_path


def compile_skill_doc(context: dict, output_dir: Path) -> Path:
    """Produce ``skill.md`` -- an agent-oriented cookbook.

    Parameters
    ----------
    context:
        The COMPILE_DOCUMENTS task context dict.
    output_dir:
        Directory where the document is written.

    Returns
    -------
    Path to the written ``skill.md``.
    """
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    video_meta = context.get("video_meta", {})
    summary = context.get("summary", {})
    abstract = context.get("abstract", {})
    skill = context.get("skill", {})
    sections = context.get("sections", [])

    title = video_meta.get("title", "Extracted Skill")
    compiled_summary = (
        summary.get("compiled_summary", "") if isinstance(summary, dict) else ""
    )
    techniques = (
        abstract.get("techniques", []) if isinstance(abstract, dict) else []
    )
    skill_name = skill.get("skill_name", title) if isinstance(skill, dict) else title
    steps = skill.get("steps", []) if isinstance(skill, dict) else []
    url = video_meta.get("url", "")
    slug = _slugify(skill_name)

    lines: list[str] = []

    # -- YAML frontmatter ------------------------------------------------
    lines.append("---")
    lines.append(f"name: {slug}")
    lines.append(f"description: {skill_name}")
    lines.append("---")
    lines.append("")

    # -- Title -----------------------------------------------------------
    lines.append(f"# {skill_name}")
    lines.append("")

    # -- Summary ---------------------------------------------------------
    lines.append("## Summary")
    lines.append("")
    lines.append(compiled_summary or "No summary available.")
    lines.append("")

    # -- Techniques ------------------------------------------------------
    if techniques:
        lines.append("## Techniques")
        lines.append("")
        for tech in techniques:
            name = tech.get("name", "Unnamed")
            desc = tech.get("description", "")
            lines.append(f"- **{name}**: {desc}")
        lines.append("")

    # -- Workflow steps ---------------------------------------------------
    lines.append("## Steps")
    lines.append("")
    if steps:
        for i, step in enumerate(steps, 1):
            lines.append(f"{i}. {step}")
    else:
        lines.append("No steps extracted.")
    lines.append("")

    # -- Evidence references ----------------------------------------------
    lines.append("## Evidence")
    lines.append("")
    for section in sections:
        idx = section.get("section_index", 0)
        keyframe_paths = section.get("keyframe_paths", [])
        for j, fpath in enumerate(keyframe_paths):
            lines.append(f"- [S{idx}:F{j}]({fpath})")
    if not sections:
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
