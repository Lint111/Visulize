"""Video normalizer — thin wrapper around the existing progressive pipeline.

Video processing is complex (download, transcribe, segment, extract frames)
and already well-implemented in pipeline/runner.py. This normalizer delegates
to the existing code rather than reimplementing it.

For video sources, the pipeline uses run_progressive_pipeline() directly
rather than going through NormalizedSource, since video processing is
inherently asynchronous (low-res first, high-res chunks later).
"""

from __future__ import annotations

from visulize.pipeline.normalizers import detect_source_type


def is_video_source(source: str) -> bool:
    """Check if a source is a video (URL or file)."""
    return detect_source_type(source) == "video"
