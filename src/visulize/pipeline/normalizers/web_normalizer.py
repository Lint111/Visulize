"""Normalize HTML pages and web URLs into sections."""

from __future__ import annotations

import os
import re
from pathlib import Path
from urllib.parse import urlparse

import trafilatura

from visulize.pipeline.normalizers.base import NormalizedSource
from visulize.work.models import Section, SourceRef

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)", re.MULTILINE)
_CHUNK_SIZE = 2000


def _fetch_html(source: str) -> tuple[str, str, bool]:
    """Return ``(html_content, source_identifier, is_url)``.

    For local files, reads directly from disk.
    For URLs, uses trafilatura to fetch the page.
    """
    parsed = urlparse(source)
    is_url = parsed.scheme in ("http", "https")

    if is_url:
        html = trafilatura.fetch_url(source) or ""
        return html, source, True

    # Local file path.
    path = Path(source)
    return path.read_text(encoding="utf-8"), str(path), False


def _extract_text(html: str) -> str:
    """Extract article text from HTML using trafilatura."""
    result = trafilatura.extract(html, output_format="txt", include_comments=False)
    return result or ""


def _line_at(text: str, offset: int) -> int:
    if offset <= 0:
        return 1
    return text.count("\n", 0, offset) + 1


def _split_sections(text: str) -> list[tuple[str, str, int, int]]:
    """Split extracted text into ``(heading, body, start_line, end_line)`` tuples.

    First tries splitting on markdown-style headings (trafilatura can
    produce them). Falls back to paragraph-group chunking.
    Line numbers are 1-indexed and tracked against the full extracted text.
    """
    matches = list(_HEADING_RE.finditer(text))
    if matches:
        sections: list[tuple[str, str, int, int]] = []
        preamble = text[: matches[0].start()].strip()
        if preamble:
            sections.append(
                ("", preamble, 1, max(1, _line_at(text, matches[0].start()) - 1))
            )
        for i, match in enumerate(matches):
            heading = match.group(2).strip()
            body_start = match.end()
            body_end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
            body = text[body_start:body_end].strip()
            start_line = _line_at(text, match.start())
            end_line = _line_at(text, max(body_start, body_end - 1))
            sections.append((heading, body, start_line, end_line))
        return sections

    # Paragraph-group chunking; track line numbers via running offset.
    paragraphs = [p for p in text.split("\n\n")]
    if not any(p.strip() for p in paragraphs):
        stripped = text.strip()
        return [("", stripped, 1, max(1, text.count("\n") + 1))] if stripped else []

    sections = []
    current_chunk: list[str] = []
    current_len = 0
    chunk_start_offset: int | None = None
    cursor = 0  # offset into original text

    for para in paragraphs:
        para_offset = cursor
        cursor += len(para) + 2  # account for the "\n\n" separator
        if not para.strip():
            continue
        if current_len + len(para) > _CHUNK_SIZE and current_chunk:
            body = "\n\n".join(current_chunk).strip()
            start_line = _line_at(text, chunk_start_offset or 0)
            end_line = _line_at(text, max(0, para_offset - 1))
            sections.append(("", body, start_line, end_line))
            current_chunk = []
            current_len = 0
            chunk_start_offset = None
        if chunk_start_offset is None:
            chunk_start_offset = para_offset
        current_chunk.append(para)
        current_len += len(para)

    if current_chunk:
        body = "\n\n".join(current_chunk).strip()
        start_line = _line_at(text, chunk_start_offset or 0)
        end_line = _line_at(text, max(0, len(text) - 1))
        sections.append(("", body, start_line, end_line))

    return sections


def normalize_web(
    source: str, output_dir: Path | None = None
) -> NormalizedSource:
    """Normalize a web page (URL or local HTML file) into a ``NormalizedSource``.

    Parameters
    ----------
    source:
        A URL (``http(s)://...``) or a local path to an ``.html`` file.
    output_dir:
        Optional directory for any output artifacts (currently unused but
        kept for interface consistency with other normalizers).
    """
    html, source_id, is_url = _fetch_html(source)
    text = _extract_text(html)
    raw_sections = _split_sections(text)

    # Derive a title from the first heading, the source URL, or the filename.
    title = next(
        (heading for heading, _body, _s, _e in raw_sections if heading),
        os.path.basename(source_id) if not is_url else source_id,
    )

    # Derive a stable short id.
    if is_url:
        short_id = urlparse(source_id).netloc.replace(".", "_")
    else:
        short_id = Path(source_id).stem

    if output_dir is not None:
        Path(output_dir).mkdir(parents=True, exist_ok=True)

    sections: list[Section] = []
    for i, (heading, body, start_line, end_line) in enumerate(raw_sections):
        transcript = f"{heading}\n\n{body}".strip() if heading else body
        location = (
            f"lines {start_line}-{end_line}" if end_line > start_line else f"line {start_line}"
        )
        sections.append(
            Section(
                index=i,
                start=float(start_line),
                end=float(end_line),
                transcript=transcript,
                source_ref=SourceRef(
                    source_id=short_id,
                    source_type="web",
                    title=title,
                    url=source if is_url else None,
                    location=location,
                ),
            )
        )

    return NormalizedSource(
        sections=sections,
        metadata={
            "source_type": "web",
            "title": title,
            "source": source,
            "is_url": is_url,
        },
    )
