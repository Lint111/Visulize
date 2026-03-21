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


def _split_markdown(text: str) -> list[tuple[str, str]]:
    """Split markdown into ``(heading, body)`` pairs.

    Each pair contains the heading text and the body content that follows
    it up to the next heading (or end of file).
    """
    matches = list(_HEADING_RE.finditer(text))
    if not matches:
        return [("", text.strip())]

    sections: list[tuple[str, str]] = []

    # Content before the first heading (if any).
    preamble = text[: matches[0].start()].strip()
    if preamble:
        sections.append(("", preamble))

    for i, match in enumerate(matches):
        heading = match.group(2).strip()
        start = match.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        body = text[start:end].strip()
        sections.append((heading, body))

    return sections


def _split_plain(text: str) -> list[tuple[str, str]]:
    """Split plain text into fixed-size chunks of ~``_PLAIN_CHUNK_SIZE`` chars."""
    chunks: list[tuple[str, str]] = []
    for offset in range(0, len(text), _PLAIN_CHUNK_SIZE):
        chunk = text[offset : offset + _PLAIN_CHUNK_SIZE].strip()
        if chunk:
            chunks.append(("", chunk))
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
        (heading for heading, _ in raw_sections if heading),
        path.stem,
    )

    sections: list[Section] = []
    for i, (heading, body) in enumerate(raw_sections):
        transcript = f"{heading}\n\n{body}".strip() if heading else body
        images = _extract_images(body)

        sections.append(
            Section(
                index=i,
                start=float(i),
                end=float(i + 1),
                transcript=transcript,
                keyframe_paths=images,
                source_ref=SourceRef(
                    source_id=source_id,
                    source_type="text",
                    title=title,
                    url=None,
                    location=f"section {i}",
                ),
            )
        )

    return NormalizedSource(
        sections=sections,
        metadata={"title": title, "source_path": str(path)},
    )
