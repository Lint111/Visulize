"""Tests for pipeline normalizer base module and dispatcher."""

from visulize.pipeline.normalizers import detect_source_type
from visulize.pipeline.normalizers.base import NormalizedSource
from visulize.work.models import Section, Reference


def test_normalized_source_dataclass():
    """NormalizedSource holds sections, metadata, and references with defaults."""
    section = Section(index=0, start=0.0, end=10.0, transcript="hello")
    ref = Reference(title="Paper", url="https://example.com", doi=None, context="cited", relevance=0.9)

    # Defaults
    ns = NormalizedSource(sections=[section])
    assert ns.sections == [section]
    assert ns.metadata == {}
    assert ns.references == []

    # Explicit values
    ns2 = NormalizedSource(
        sections=[section],
        metadata={"source": "test.pdf", "pages": 5},
        references=[ref],
    )
    assert ns2.metadata["pages"] == 5
    assert len(ns2.references) == 1
    assert ns2.references[0].title == "Paper"


def test_detect_source_type_url():
    """URL and file path detection for video, pdf, web, and text sources."""
    # YouTube URLs → video
    assert detect_source_type("https://www.youtube.com/watch?v=abc123") == "video"
    assert detect_source_type("https://youtu.be/abc123") == "video"
    assert detect_source_type("https://vimeo.com/123456") == "video"

    # Video file extensions → video
    assert detect_source_type("recording.mp4") == "video"
    assert detect_source_type("/path/to/file.mkv") == "video"
    assert detect_source_type("demo.webm") == "video"
    assert detect_source_type("clip.avi") == "video"
    assert detect_source_type("movie.mov") == "video"

    # PDF
    assert detect_source_type("paper.pdf") == "pdf"
    assert detect_source_type("https://arxiv.org/pdf/2301.00001.pdf") == "pdf"

    # Web URLs
    assert detect_source_type("https://example.com/article") == "web"
    assert detect_source_type("http://blog.example.com/post") == "web"
    assert detect_source_type("page.html") == "web"
    assert detect_source_type("index.htm") == "web"

    # Text file extensions
    assert detect_source_type("notes.md") == "text"
    assert detect_source_type("readme.txt") == "text"
    assert detect_source_type("docs.rst") == "text"


def test_detect_source_type_topic_string():
    """Plain strings that are not URLs or files resolve to 'topic'."""
    assert detect_source_type("machine learning fundamentals") == "topic"
    assert detect_source_type("Vulkan synchronization") == "topic"
    assert detect_source_type("how to bake bread") == "topic"


# ---------------------------------------------------------------------------
# Text normalizer tests
# ---------------------------------------------------------------------------


def test_text_normalizer_markdown(tmp_path):
    from visulize.pipeline.normalizers.text_normalizer import normalize_text

    md = tmp_path / "doc.md"
    md.write_text(
        "# Introduction\n\nThis is the intro paragraph.\n\n"
        "## Methods\n\nWe used algorithm X to solve Y.\n\n"
        "## Results\n\nThe results show improvement.\n"
    )
    result = normalize_text(str(md))
    assert len(result.sections) == 3
    assert "intro" in result.sections[0].transcript.lower()
    assert "algorithm" in result.sections[1].transcript.lower()
    assert result.sections[0].source_ref is not None
    assert result.sections[0].source_ref.source_type == "text"
    assert result.metadata["title"] == "Introduction"


def test_text_normalizer_plain(tmp_path):
    from visulize.pipeline.normalizers.text_normalizer import normalize_text

    txt = tmp_path / "notes.txt"
    txt.write_text("A " * 1500)
    result = normalize_text(str(txt))
    assert len(result.sections) >= 1
    assert all(s.source_ref.source_type == "text" for s in result.sections)


def test_text_normalizer_with_images(tmp_path):
    from visulize.pipeline.normalizers.text_normalizer import normalize_text

    img = tmp_path / "diagram.png"
    img.write_bytes(b"\x89PNG\r\n")
    md = tmp_path / "doc.md"
    md.write_text(f"# Topic\n\nSee figure:\n\n![diagram]({img})\n\nMore text.\n")
    result = normalize_text(str(md))
    assert len(result.sections) >= 1
    assert any(len(s.keyframe_paths) > 0 for s in result.sections)
