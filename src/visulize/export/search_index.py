"""Search index builder — creates a sidecar JSON index for semantic search."""

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_IMAGE_RE = re.compile(
    r"!\[[^\]]*\]\(([^)]+\.(?:png|jpg|jpeg|gif|webp))\)", re.IGNORECASE
)


def _parse_markdown_chunks(
    text: str, file_name: str, id_prefix: str
) -> list[dict[str, Any]]:
    """Split markdown by ## and ### headings into chunks."""
    lines = text.split("\n")
    chunks: list[dict[str, Any]] = []
    current_heading: str | None = None
    current_start: int = 0
    current_lines: list[str] = []
    chunk_idx = 0

    def _flush():
        nonlocal chunk_idx
        if current_heading is None:
            return
        body = "\n".join(current_lines).strip()
        images = _IMAGE_RE.findall(body)
        # Also check heading line for images (unlikely but consistent)
        chunks.append(
            {
                "id": f"{id_prefix}-{chunk_idx}",
                "file": file_name,
                "heading": current_heading,
                "start_line": current_start,
                "end_line": current_start + len(current_lines) - 1,
                "tags": [],
                "section_index": None,
                "content_preview": body[:200],
                "images": images,
            }
        )
        chunk_idx += 1

    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("## ") or stripped.startswith("### "):
            _flush()
            # Extract heading text (strip the ## or ### prefix)
            current_heading = stripped.lstrip("#").strip()
            current_start = i + 1  # 1-indexed
            current_lines = []
        else:
            current_lines.append(line)

    _flush()
    return chunks


def _parse_operations_chunks(operations_data: dict[str, Any]) -> list[dict[str, Any]]:
    """Create one chunk per operation."""
    chunks: list[dict[str, Any]] = []
    for op in operations_data.get("operations", []):
        op_id = op["id"]
        name = op.get("name", "")
        category = op.get("category", "")
        description = op.get("description", "")
        chunks.append(
            {
                "id": f"o-{op_id}",
                "file": "operations.json",
                "heading": f"{op_id}: {name}",
                "tags": [name.lower(), category.lower()],
                "section_index": None,
                "operation_id": op_id,
                "category": category,
                "content_preview": description[:200],
                "images": [],
            }
        )
    return chunks


def _build_topic_tags(
    chunks: list[dict[str, Any]], topic_index_data: dict[str, Any]
) -> dict[str, list[str]]:
    """Tag chunks with topics and build reverse index."""
    entries = topic_index_data.get("entries", {})
    reverse: dict[str, list[str]] = {}

    for topic_key, entry in entries.items():
        canonical = entry.get("canonical", "")
        variants = entry.get("variants", [])
        search_terms = [canonical] + variants
        matched_ids: list[str] = []

        for chunk in chunks:
            # Skip operations.json chunks — they have their own category tags
            if chunk["file"] == "operations.json":
                continue
            text = (chunk.get("heading", "") + " " + chunk.get("content_preview", "")).lower()
            for term in search_terms:
                if term.lower() in text:
                    if topic_key not in chunk["tags"]:
                        chunk["tags"].append(topic_key)
                    if chunk["id"] not in matched_ids:
                        matched_ids.append(chunk["id"])
                    break

        if matched_ids:
            reverse[topic_key] = matched_ids

    return reverse


def _build_operations_by_category(
    chunks: list[dict[str, Any]],
) -> dict[str, list[str]]:
    """Group operation chunk IDs by category."""
    by_cat: dict[str, list[str]] = {}
    for chunk in chunks:
        if chunk["file"] != "operations.json":
            continue
        cat = chunk.get("category", "")
        if cat:
            by_cat.setdefault(cat, []).append(chunk["id"])
    return by_cat


def build_search_index(
    job_dir: Path,
    job_id: str,
    source: str,
    topic_index_data: dict[str, Any] | None,
) -> Path:
    """Build search_index.json from exported artifacts.

    Reads knowledge.md, skill.md, operations.json from job_dir/output/.
    Returns Path to the written search_index.json.
    """
    output_dir = Path(job_dir) / "output"
    chunks: list[dict[str, Any]] = []

    # Parse knowledge.md
    knowledge_path = output_dir / "knowledge.md"
    if knowledge_path.exists():
        text = knowledge_path.read_text()
        chunks.extend(_parse_markdown_chunks(text, "knowledge.md", "k"))

    # Parse skill.md
    skill_path = output_dir / "skill.md"
    if skill_path.exists():
        text = skill_path.read_text()
        chunks.extend(_parse_markdown_chunks(text, "skill.md", "s"))

    # Parse operations.json
    ops_path = output_dir / "operations.json"
    if ops_path.exists():
        ops_data = json.loads(ops_path.read_text())
        chunks.extend(_parse_operations_chunks(ops_data))

    # Build topic tags and reverse index
    topics = _build_topic_tags(chunks, topic_index_data or {})
    operations_by_category = _build_operations_by_category(chunks)

    index = {
        "version": 1,
        "job_id": job_id,
        "built_at": datetime.now(timezone.utc).isoformat(),
        "source": source,
        "chunks": chunks,
        "topics": topics,
        "operations_by_category": operations_by_category,
    }

    index_path = output_dir / "search_index.json"
    index_path.write_text(json.dumps(index, indent=2))
    return index_path
