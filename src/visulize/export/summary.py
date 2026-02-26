"""Compile section results into a readable summary document."""

from __future__ import annotations
from pathlib import Path


def compile_summary(sections: list[dict], video_meta: dict, output_path: Path) -> Path:
    """Write summary.md from completed section results."""
    lines = [
        f"# {video_meta.get('title', 'Video Summary')}",
        "",
        f"**Source:** {video_meta.get('url', 'Local file')}",
        "",
        "## Overview",
        "",
    ]
    for section in sections:
        idx = section.get("section_index", "?")
        summary = section.get("summary", {})
        analysis = section.get("analysis", {})
        summary_text = summary.get("text", "") if isinstance(summary, dict) else str(summary)
        analysis_text = analysis.get("description", "") if isinstance(analysis, dict) else str(analysis)

        lines.append(f"### Section {idx}")
        if summary_text:
            lines.append(f"\n{summary_text}")
        if analysis_text:
            lines.append(f"\n**Visual:** {analysis_text}")
        lines.append("")

    output_path.write_text("\n".join(lines))
    return output_path
