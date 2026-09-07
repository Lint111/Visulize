"""Normalize markdown and plain-text files into sections."""

from __future__ import annotations

import os
import re
from pathlib import Path

from visulize.pipeline.normalizers.base import NormalizedSource
from visulize.work.models import Section, SourceRef

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)", re.MULTILINE)
_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)")

_PLAIN_CHUNK_SIZE = 2000


def _extract_images(text: str) -> list[str]:
    """Return image paths found in markdown ``![alt](path)`` syntax."""
    return [m.group(2) for m in _IMAGE_RE.finditer(text)]


def _line_at(text: str, offset: int) -> int:
    """Return the 1-indexed line number containing ``offset``."""
    if offset <= 0:
        return 1
    return text.count("\n", 0, offset) + 1


def _split_markdown(text: str) -> list[tuple[str, str, int, int]]:
    """Split markdown into ``(heading, body, start_line, end_line)`` tuples.

    Line numbers are 1-indexed and span the full heading+body extent.
    """
    matches = list(_HEADING_RE.finditer(text))
    if not matches:
        return [("", text.strip(), 1, max(1, text.count("\n") + 1))]

    sections: list[tuple[str, str, int, int]] = []

    preamble = text[: matches[0].start()].strip()
    if preamble:
        sections.append(("", preamble, 1, _line_at(text, matches[0].start()) - 1 or 1))

    for i, match in enumerate(matches):
        heading = match.group(2).strip()
        body_start = match.end()
        body_end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        body = text[body_start:body_end].strip()
        start_line = _line_at(text, match.start())
        end_line = _line_at(text, max(body_start, body_end - 1))
        sections.append((heading, body, start_line, end_line))

    return sections


def _split_plain(text: str) -> list[tuple[str, str, int, int]]:
    """Split plain text into fixed-size chunks, tracking line ranges."""
    chunks: list[tuple[str, str, int, int]] = []
    for offset in range(0, len(text), _PLAIN_CHUNK_SIZE):
        end_offset = min(offset + _PLAIN_CHUNK_SIZE, len(text))
        chunk = text[offset:end_offset].strip()
        if chunk:
            chunks.append(
                ("", chunk, _line_at(text, offset), _line_at(text, max(offset, end_offset - 1)))
            )
    return chunks


def _is_markdown(path: str) -> bool:
    return Path(path).suffix.lower() in (".md", ".markdown", ".mdx")


def normalize_text(source: str) -> NormalizedSource:
    """Normalize a text/markdown file at *source* into a ``NormalizedSource``.

    For markdown files the document is split on headings; for plain text
    it is split into fixed-size chunks (~2000 characters).  Markdown
    image references (``![alt](path)``) are extracted as keyframe paths.
    """
    path = Path(source)
    text = path.read_text(encoding="utf-8")
    source_id = path.stem

    if _is_markdown(source):
        raw_sections = _split_markdown(text)
    else:
        raw_sections = _split_plain(text)

    # Derive title from the first heading, or fall back to the filename.
    title = next(
        (heading for heading, _body, _s, _e in raw_sections if heading),
        path.stem,
    )

    sections: list[Section] = []
    for i, (heading, body, start_line, end_line) in enumerate(raw_sections):
        transcript = f"{heading}\n\n{body}".strip() if heading else body
        images = _extract_images(body)
        location = (
            f"lines {start_line}-{end_line}" if end_line > start_line else f"line {start_line}"
        )

        sections.append(
            Section(
                index=i,
                start=float(start_line),
                end=float(end_line),
                transcript=transcript,
                keyframe_paths=images,
                source_ref=SourceRef(
                    source_id=source_id,
                    source_type="text",
                    title=title,
                    url=None,
                    location=location,
                ),
            )
        )

    return NormalizedSource(
        sections=sections,
        metadata={"title": title, "source_path": str(path)},
    )
