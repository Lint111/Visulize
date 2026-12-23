"""Source normalizer dispatcher.

Detects source type from a URL or path string and routes to the
appropriate normalizer module.
"""

from __future__ import annotations

import os
from urllib.parse import urlparse

from visulize.pipeline.normalizers.base import NormalizedSource

__all__ = ["NormalizedSource", "detect_source_type"]

_VIDEO_EXTENSIONS = {".mp4", ".mkv", ".avi", ".mov", ".webm"}
_TEXT_EXTENSIONS = {".md", ".txt", ".rst"}
_WEB_EXTENSIONS = {".html", ".htm"}
YOUTUBE_HOSTS = frozenset({
    "youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com",
    "youtube-nocookie.com", "www.youtube-nocookie.com", "youtu.be", "www.youtu.be",
})
_VIDEO_HOSTS = YOUTUBE_HOSTS | {"vimeo.com", "www.vimeo.com"}


def detect_source_type(source: str) -> str:
    """Return the source type for *source*: ``"video"``, ``"pdf"``, ``"web"``, ``"text"``, or ``"topic"``."""

    parsed = urlparse(source)
    is_url = parsed.scheme in ("http", "https")

    # Check file extension (works for both URLs and local paths).
    _, ext = os.path.splitext(parsed.path if is_url else source)
    ext = ext.lower()

    if ext in _VIDEO_EXTENSIONS:
        return "video"
    if ext == ".pdf":
        return "pdf"
    if ext in _WEB_EXTENSIONS:
        return "web"
    if ext in _TEXT_EXTENSIONS:
        return "text"

    # URL-based detection (no recognised extension).
    if is_url:
        host = parsed.hostname or ""
        if host in _VIDEO_HOSTS:
            return "video"
        return "web"

    # Local file without known extension → text.
    if os.path.exists(source):
        return "text"

    # Plain string → topic search.
    return "topic"
