"""Compile results into a Claude Code skill file."""

from __future__ import annotations

import re
from pathlib import Path


def _slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9-]", "", re.sub(r"\s+", "-", text.lower().strip()))[:60]


def compile_skill(
    sections: list[dict],
    video_meta: dict,
    summary_text: str,
    output_path: Path,
) -> Path:
    """Write skill.md in Claude Code skill format."""
    title = video_meta.get("title", "Extracted Skill")
    slug = _slugify(title)

    steps = []
    for i, section in enumerate(sections):
        analysis = section.get("analysis", {})
        desc = analysis.get("description", "") if isinstance(analysis, dict) else str(analysis)
        if desc:
            steps.append(f"{i + 1}. {desc}")

    lines = [
        "---",
        f"name: {slug}",
        f"description: {title} — extracted from video",
        "---",
        "",
        f"# {title}",
        "",
        "## Summary",
        "",
        summary_text or "No summary available.",
        "",
        "## Steps",
        "",
        "\n".join(steps) if steps else "No steps extracted.",
        "",
        "## Source",
        "",
        f"- Video: {video_meta.get('url', 'Local file')}",
        "",
    ]

    output_path.write_text("\n".join(lines))
    return output_path
