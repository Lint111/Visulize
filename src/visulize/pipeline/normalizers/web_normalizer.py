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


def _split_sections(text: str) -> list[tuple[str, str]]:
    """Split extracted text into ``(heading, body)`` pairs.

    First tries splitting on markdown-style headings (trafilatura can
    produce them).  Falls back to paragraph-group chunking at
    ~``_CHUNK_SIZE`` characters.
    """
    matches = list(_HEADING_RE.finditer(text))
    if matches:
        sections: list[tuple[str, str]] = []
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

    # No headings — split into paragraph groups up to _CHUNK_SIZE chars.
    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
    if not paragraphs:
        return [("", text.strip())] if text.strip() else []

    sections = []
    current_chunk: list[str] = []
    current_len = 0

    for para in paragraphs:
        if current_len + len(para) > _CHUNK_SIZE and current_chunk:
            sections.append(("", "\n\n".join(current_chunk)))
            current_chunk = []
            current_len = 0
        current_chunk.append(para)
        current_len += len(para)

    if current_chunk:
        sections.append(("", "\n\n".join(current_chunk)))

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
        (heading for heading, _ in raw_sections if heading),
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
    for i, (heading, body) in enumerate(raw_sections):
        transcript = f"{heading}\n\n{body}".strip() if heading else body
        sections.append(
            Section(
                index=i,
                start=float(i),
                end=float(i + 1),
                transcript=transcript,
                source_ref=SourceRef(
                    source_id=short_id,
                    source_type="web",
                    title=title,
                    url=source if is_url else None,
                    location=f"section {i}",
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
