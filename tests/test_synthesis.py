"""Tests for synthesis storage methods."""

import json

import pytest


@pytest.fixture
def storage(tmp_path):
    from visulize.storage import Storage
    return Storage(data_dir=tmp_path)


def test_synthesis_dir(storage):
    """synthesis_dir property returns and creates data/synthesis/."""
    d = storage.synthesis_dir
    assert d == storage.data_dir / "synthesis"
    assert d.is_dir()


def test_save_load_synthesis_meta(storage):
    """Round-trip save and load of meta.json for a topic slug."""
    meta = {"slug": "grass-rendering", "title": "Grass Rendering", "version": 1}
    storage.save_synthesis_meta("grass-rendering", meta)
    loaded = storage.load_synthesis_meta("grass-rendering")
    assert loaded == meta


def test_load_synthesis_meta_missing(storage):
    """Returns None for nonexistent slug."""
    assert storage.load_synthesis_meta("nonexistent") is None


def test_save_load_synthesis_doc(storage):
    """Round-trip save and load of synthesis.md content string."""
    content = "# Grass Rendering\n\nThis is a synthesis document."
    storage.save_synthesis_doc("grass-rendering", content)
    loaded = storage.load_synthesis_doc("grass-rendering")
    assert loaded == content


def test_load_synthesis_doc_missing(storage):
    """Returns None for nonexistent slug."""
    assert storage.load_synthesis_doc("nonexistent") is None


def test_append_feedback(storage):
    """Append two feedback entries to feedback.jsonl and load them back."""
    fb1 = {"source": "user", "text": "Needs more detail", "processed": False}
    fb2 = {"source": "auto", "text": "Missing section on LOD", "processed": False}
    storage.append_synthesis_feedback("grass-rendering", fb1)
    storage.append_synthesis_feedback("grass-rendering", fb2)
    entries = storage.load_synthesis_feedback("grass-rendering")
    assert len(entries) == 2
    assert entries[0]["text"] == "Needs more detail"
    assert entries[1]["text"] == "Missing section on LOD"


def test_load_feedback_missing(storage):
    """Returns [] for nonexistent slug."""
    assert storage.load_synthesis_feedback("nonexistent") == []


def test_load_unprocessed_feedback(storage):
    """unprocessed_only=True filters out processed entries."""
    fb1 = {"source": "user", "text": "Good", "processed": True}
    fb2 = {"source": "user", "text": "Needs work", "processed": False}
    storage.append_synthesis_feedback("topic-a", fb1)
    storage.append_synthesis_feedback("topic-a", fb2)
    unprocessed = storage.load_synthesis_feedback("topic-a", unprocessed_only=True)
    assert len(unprocessed) == 1
    assert unprocessed[0]["text"] == "Needs work"


def test_mark_feedback_processed(storage):
    """Marks all entries as processed."""
    fb1 = {"source": "user", "text": "Fix this", "processed": False}
    fb2 = {"source": "auto", "text": "Add examples", "processed": False}
    storage.append_synthesis_feedback("topic-b", fb1)
    storage.append_synthesis_feedback("topic-b", fb2)
    storage.mark_synthesis_feedback_processed("topic-b")
    entries = storage.load_synthesis_feedback("topic-b")
    assert all(e["processed"] for e in entries)
    assert len(entries) == 2


def test_list_synthesis_topics(storage):
    """Lists all topic metadata from synthesis dir."""
    storage.save_synthesis_meta("topic-a", {"slug": "topic-a", "title": "Topic A"})
    storage.save_synthesis_meta("topic-b", {"slug": "topic-b", "title": "Topic B"})
    topics = storage.list_synthesis_topics()
    assert len(topics) == 2
    slugs = {t["slug"] for t in topics}
    assert slugs == {"topic-a", "topic-b"}


def test_list_synthesis_topics_empty(storage):
    """Returns [] when no synthesis dir exists."""
    assert storage.list_synthesis_topics() == []


class TestSynthesisFeedbackLoop:
    def test_full_loop_create_feedback_rewrite(self, tmp_path):
        """Full loop: search → feedback creates topic → more feedback → rewrite triggered."""
        from visulize.storage import Storage
        from visulize.search.engine import search_knowledge
        from visulize.search.topic_matcher import slugify
        from visulize.export.search_index import build_search_index
        from datetime import datetime, timezone
        import shutil

        storage = Storage(data_dir=tmp_path)

        # Create a job with exported artifacts
        job_dir = tmp_path / "abc123-test-video"
        output_dir = job_dir / "output"
        output_dir.mkdir(parents=True)
        (output_dir / "knowledge.md").write_text(
            "## Overview\n\nGrass rendering with wind.\n\n## Techniques\n\nUse noise for variation.\n"
        )
        build_search_index(job_dir, "abc123", "Test Video", {})

        # 1. Initial search — no synthesis yet
        result = search_knowledge("grass", job_dirs=[job_dir], synthesis_dir=storage.synthesis_dir)
        assert result["total"] >= 1
        assert not result.get("rewrite_requested")

        # 2. Create a synthesis topic (simulating submit_feedback)
        slug = slugify("grass rendering")
        meta = {
            "topic": "grass rendering", "slug": slug,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "source_jobs": ["abc123"], "source_queries": ["grass"],
            "pending_feedback_count": 0, "rewrite_threshold": 3,
            "total_feedbacks": 0, "total_reads": 0, "rewrite_count": 0,
        }
        storage.save_synthesis_meta(slug, meta)
        storage.save_synthesis_doc(slug, "---\ntopic: grass rendering\n---\n\n## Grass Overview\n\nGrass rendering techniques.\n")

        # Build its search index
        syn_dir = storage.synthesis_dir / slug
        (syn_dir / "output").mkdir(exist_ok=True)
        shutil.copy2(syn_dir / "synthesis.md", syn_dir / "output" / "knowledge.md")
        build_search_index(syn_dir, f"synthesis:{slug}", "Synthesis: grass rendering", {})
        (syn_dir / "output" / "knowledge.md").unlink()
        shutil.move(str(syn_dir / "output" / "search_index.json"), str(syn_dir / "search_index.json"))
        (syn_dir / "output").rmdir()

        # 3. Search again — synthesis doc should appear at Tier 0
        result = search_knowledge("grass", job_dirs=[job_dir], synthesis_dir=storage.synthesis_dir)
        syn_hits = [r for r in result["results"] if r.get("source_type") == "synthesis"]
        assert len(syn_hits) >= 1
        assert syn_hits[0]["score"] == 4.0

        # 4. Add feedback until threshold
        for i in range(3):
            storage.append_synthesis_feedback(slug, {"query": f"q{i}", "processed": False})
        meta["pending_feedback_count"] = 3
        storage.save_synthesis_meta(slug, meta)

        # 5. Search — should trigger rewrite_requested
        result = search_knowledge("grass", job_dirs=[job_dir], synthesis_dir=storage.synthesis_dir)
        assert result.get("rewrite_requested") is True
        assert len(result["pending_feedback"]) == 3
