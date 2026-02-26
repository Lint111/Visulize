"""Compile section results into step-by-step instructions."""

from __future__ import annotations
from pathlib import Path


def compile_instructions(sections: list[dict], video_meta: dict, output_path: Path) -> Path:
    """Write instructions.md with numbered recreation steps."""
    lines = [
        f"# How to Recreate: {video_meta.get('title', 'Video Tutorial')}",
        "",
        f"**Source:** {video_meta.get('url', 'Local file')}",
        "",
        "## Steps",
        "",
    ]
    for i, section in enumerate(sections):
        analysis = section.get("analysis", {})
        summary = section.get("summary", {})
        desc = analysis.get("description", "") if isinstance(analysis, dict) else str(analysis)
        text = summary.get("text", "") if isinstance(summary, dict) else str(summary)
        step_text = desc or text or "No description available"
        lines.append(f"**Step {i + 1}.** {step_text}")
        lines.append("")

    output_path.write_text("\n".join(lines))
    return output_path
