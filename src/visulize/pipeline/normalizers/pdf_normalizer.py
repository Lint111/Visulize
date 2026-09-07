"""Normalize PDF files into sections with extracted text, images, and references."""

from __future__ import annotations

import io
import logging
import re
from pathlib import Path

import fitz  # PyMuPDF

from visulize.pipeline.normalizers.base import NormalizedSource
from visulize.work.models import Reference, Section, SourceRef

logger = logging.getLogger("visulize.pdf_normalizer")

# Heading patterns: "Chapter N: Title", "N. Title", "N.N Title", "N TITLE", all-caps lines
_HEADING_RE = re.compile(
    r"^(?:"
    r"(?:Chapter|CHAPTER)\s+\d+[.:]\s*.+"  # Chapter 1: Introduction
    r"|(?:\d+\.)+\s+[A-Z].+"  # 1. Introduction / 1.1 Background
    r"|\d{1,2}(?:\.\d+)*[ \t]+[A-Z][A-Za-z].{2,}"  # 1 Introduction / 4.1 The Curved Stem
    r"|[A-Z][A-Z\s]{10,}$"  # ALL CAPS HEADING (min 10 chars)
    r")",
    re.MULTILINE,
)

# Reference patterns: [N] citation text
_REFERENCE_RE = re.compile(r"^\[(\d+)\]\s+(.+)", re.MULTILINE)

# Bibliography section header
_BIBLIO_RE = re.compile(
    r"^(?:References|Bibliography|Works\s+Cited|REFERENCES|BIBLIOGRAPHY)",
    re.MULTILINE,
)

_PAGES_PER_SECTION = 3
_MIN_IMAGE_DIM = 50


def _extract_text(doc: fitz.Document) -> list[tuple[int, str]]:
    """Extract text from each page, returning (page_number, text) pairs."""
    return [(i, page.get_text()) for i, page in enumerate(doc)]


def _correct_image_orientation(
    image_bytes: bytes,
    page: fitz.Page,
    xref: int,
) -> bytes:
    """Apply the PDF page transformation matrix to correct image orientation.

    PDFs store images in their native orientation and use a CTM to display
    them correctly. extract_image() returns raw bytes without applying the
    transform, so images can appear rotated or flipped.
    """
    try:
        from PIL import Image

        rects = page.get_image_rects(xref, transform=True)
        if not rects:
            return image_bytes

        transform = rects[0][1]  # fitz.Matrix for the image placement
        # Detect rotation from the matrix components
        # Matrix: [a, b, c, d, e, f] where (a,b) and (c,d) are axis vectors
        a, b, c, d = transform.a, transform.b, transform.c, transform.d

        rotation = None
        flip_h = False
        flip_v = False

        # Check for rotation (approximate, handles common 90-degree multiples)
        import math
        angle = math.degrees(math.atan2(b, a))
        # Normalize to 0-360
        angle = angle % 360

        if 80 < angle < 100:
            rotation = Image.Transpose.ROTATE_270
        elif 170 < angle < 190:
            rotation = Image.Transpose.ROTATE_180
        elif 260 < angle < 280:
            rotation = Image.Transpose.ROTATE_90

        # Check for flips via determinant sign
        det = a * d - b * c
        if det < 0:
            flip_h = True

        # Also check if d is negative (vertical flip without rotation)
        if abs(b) < 0.1 and abs(c) < 0.1 and d < 0:
            flip_v = True
            flip_h = False

        if rotation is None and not flip_h and not flip_v:
            return image_bytes

        img = Image.open(io.BytesIO(image_bytes))
        if rotation is not None:
            img = img.transpose(rotation)
        if flip_h:
            img = img.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        if flip_v:
            img = img.transpose(Image.Transpose.FLIP_TOP_BOTTOM)

        buf = io.BytesIO()
        fmt = img.format or "PNG"
        img.save(buf, format=fmt)
        return buf.getvalue()

    except Exception as e:
        logger.debug("Could not correct image orientation: %s", e)
        return image_bytes


def _extract_images(
    doc: fitz.Document,
    output_dir: Path,
) -> dict[int, list[str]]:
    """Extract embedded images from each page, saving as PNGs.

    Returns a mapping of page_index -> list of saved image paths.
    Skips images smaller than _MIN_IMAGE_DIM in either dimension.
    Applies PDF transformation matrix to correct orientation.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    images_by_page: dict[int, list[str]] = {}

    for page_idx in range(len(doc)):
        page = doc[page_idx]
        image_list = page.get_images(full=True)
        page_images: list[str] = []

        for img_idx, img_info in enumerate(image_list):
            xref = img_info[0]
            base_image = doc.extract_image(xref)
            if not base_image:
                continue

            width = base_image.get("width", 0)
            height = base_image.get("height", 0)
            if width < _MIN_IMAGE_DIM or height < _MIN_IMAGE_DIM:
                continue

            image_bytes = base_image["image"]
            image_bytes = _correct_image_orientation(image_bytes, page, xref)

            ext = base_image.get("ext", "png")
            filename = f"page{page_idx + 1}_img{img_idx + 1}.{ext}"
            image_path = output_dir / filename
            image_path.write_bytes(image_bytes)
            page_images.append(str(image_path))

        if page_images:
            images_by_page[page_idx] = page_images

    return images_by_page


def _split_by_headings(
    page_texts: list[tuple[int, str]],
) -> list[tuple[str, str, list[int]]]:
    """Split concatenated text into sections by heading patterns.

    Returns list of (heading, body, page_indices) tuples.
    """
    full_text = ""
    # Track character offset -> page index mapping
    char_to_page: list[int] = []
    for page_idx, text in page_texts:
        start = len(full_text)
        full_text += text + "\n"
        char_to_page.extend([page_idx] * (len(full_text) - start))

    matches = list(_HEADING_RE.finditer(full_text))
    if not matches:
        return []

    sections: list[tuple[str, str, list[int]]] = []

    # Content before first heading
    preamble = full_text[: matches[0].start()].strip()
    if preamble:
        pages = _pages_in_range(char_to_page, 0, matches[0].start())
        sections.append(("", preamble, pages))

    for i, match in enumerate(matches):
        heading = match.group(0).strip()
        body_start = match.end()
        body_end = matches[i + 1].start() if i + 1 < len(matches) else len(full_text)
        body = full_text[body_start:body_end].strip()
        pages = _pages_in_range(char_to_page, match.start(), body_end)
        sections.append((heading, body, pages))

    return sections


def _pages_in_range(char_to_page: list[int], start: int, end: int) -> list[int]:
    """Return sorted unique page indices for a character range."""
    if not char_to_page:
        return []
    start = max(0, min(start, len(char_to_page) - 1))
    end = max(0, min(end, len(char_to_page)))
    pages = sorted(set(char_to_page[start:end]))
    return pages


def _split_by_page_groups(
    page_texts: list[tuple[int, str]],
) -> list[tuple[str, str, list[int]]]:
    """Fall back to grouping pages in chunks of _PAGES_PER_SECTION."""
    sections: list[tuple[str, str, list[int]]] = []
    for i in range(0, len(page_texts), _PAGES_PER_SECTION):
        group = page_texts[i : i + _PAGES_PER_SECTION]
        body = "\n".join(text for _, text in group).strip()
        pages = [idx for idx, _ in group]
        if body:
            sections.append(("", body, pages))
    return sections


def _extract_references(full_text: str) -> list[Reference]:
    """Extract references from bibliography section."""
    bib_match = _BIBLIO_RE.search(full_text)
    if not bib_match:
        return []

    bib_text = full_text[bib_match.start() :]
    refs: list[Reference] = []
    for match in _REFERENCE_RE.finditer(bib_text):
        citation = match.group(2).strip()
        refs.append(
            Reference(
                title=citation,
                url=None,
                doi=None,
                context=f"[{match.group(1)}]",
                relevance=0.5,
            )
        )
    return refs


def _format_page_location(pages: list[int]) -> str:
    """Format page indices as a human-readable location string."""
    if not pages:
        return "unknown"
    # Convert 0-indexed to 1-indexed
    display = [p + 1 for p in pages]
    if len(display) == 1:
        return f"page {display[0]}"
    return f"pages {display[0]}-{display[-1]}"


def normalize_pdf(
    source: str,
    output_dir: Path | None = None,
) -> NormalizedSource:
    """Normalize a PDF file into a ``NormalizedSource``.

    Opens the PDF with PyMuPDF, extracts text, splits into sections
    (by headings or page groups), extracts images, and parses references.
    """
    path = Path(source)
    source_id = path.stem

    if output_dir is None:
        output_dir = path.parent / f"{source_id}_images"

    doc = fitz.open(str(path))

    # Extract all page texts
    page_texts = _extract_text(doc)
    full_text = "\n".join(text for _, text in page_texts)

    # Try heading-based splitting first, fall back to page groups
    raw_sections = _split_by_headings(page_texts)
    if not raw_sections:
        raw_sections = _split_by_page_groups(page_texts)

    # Extract images per page
    images_by_page = _extract_images(doc, output_dir)

    # Get title from PDF metadata or filename
    metadata = doc.metadata or {}
    title = metadata.get("title") or source_id
    if not title.strip():
        title = source_id

    # Extract references
    references = _extract_references(full_text)

    doc.close()

    # Build Section objects
    sections: list[Section] = []
    for i, (heading, body, pages) in enumerate(raw_sections):
        transcript = f"{heading}\n\n{body}".strip() if heading else body

        # Collect images from all pages in this section
        keyframe_paths: list[str] = []
        for page_idx in pages:
            keyframe_paths.extend(images_by_page.get(page_idx, []))

        sections.append(
            Section(
                index=i,
                start=float(i),
                end=float(i + 1),
                transcript=transcript,
                keyframe_paths=keyframe_paths,
                source_ref=SourceRef(
                    source_id=source_id,
                    source_type="pdf",
                    title=title,
                    url=None,
                    location=_format_page_location(pages),
                ),
            )
        )

    return NormalizedSource(
        sections=sections,
        metadata={
            "title": title,
            "source_type": "pdf",
            "source_path": str(path),
            "page_count": len(page_texts),
        },
        references=references,
    )
