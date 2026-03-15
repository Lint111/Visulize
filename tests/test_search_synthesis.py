"""Tests for synthesis integration in the search engine."""

import json
from pathlib import Path

from visulize.search.engine import search_knowledge


def _make_job_index(tmp_path: Path) -> Path:
    """Create a job dir with a search_index.json containing one grass-tagged knowledge chunk."""
    job_dir = tmp_path / "job1"
    output = job_dir / "output"
    output.mkdir(parents=True)
    (output / "knowledge.md").write_text(
        "# Grass Tutorial\n\n## Grass Basics\n\nHow to render grass blades.\n"
    )
    index = {
        "version": 1,
        "job_id": "job_grass_01",
        "built_at": "2026-03-15T00:00:00+00:00",
        "source": "https://example.com/grass-video",
        "chunks": [
            {
                "id": "k-g1",
                "file": "knowledge.md",
                "heading": "## Grass Basics",
                "start_line": 3,
                "end_line": 5,
                "tags": ["grass"],
                "section_index": 0,
                "content_preview": "How to render grass blades.",
                "images": [],
            },
        ],
        "topics": {"grass": ["k-g1"]},
        "operations_by_category": {},
    }
    (output / "search_index.json").write_text(json.dumps(index))
    return job_dir


def _make_synthesis(tmp_path: Path, pending_count: int) -> Path:
    """Create a synthesis directory for 'grass-rendering' topic."""
    syn_dir = tmp_path / "synthesis"
    topic_dir = syn_dir / "grass-rendering"
    topic_dir.mkdir(parents=True)

    (topic_dir / "synthesis.md").write_text(
        "# Grass Rendering\n\n## Overview\n\nConsolidated grass rendering knowledge.\n\n"
        "## Wind Animation\n\nGrass blades sway using a wind field.\n"
    )

    meta = {
        "topic": "Grass Rendering",
        "slug": "grass-rendering",
        "source_queries": ["grass shading", "grass rendering"],
        "pending_feedback_count": pending_count,
        "rewrite_threshold": 3,
    }
    (topic_dir / "meta.json").write_text(json.dumps(meta))

    search_index = {
        "version": 1,
        "job_id": "synthesis",
        "built_at": "2026-03-15T00:00:00+00:00",
        "source": "synthesis:grass-rendering",
        "chunks": [
            {
                "id": "syn-0",
                "file": "synthesis.md",
                "heading": "## Overview",
                "start_line": 3,
                "end_line": 5,
                "tags": ["grass"],
                "section_index": 0,
                "content_preview": "Consolidated grass rendering knowledge.",
                "images": [],
            },
            {
                "id": "syn-1",
                "file": "synthesis.md",
                "heading": "## Wind Animation",
                "start_line": 7,
                "end_line": 9,
                "tags": ["grass", "wind"],
                "section_index": 1,
                "content_preview": "Grass blades sway using a wind field.",
                "images": [],
            },
        ],
        "topics": {},
        "operations_by_category": {},
    }
    (topic_dir / "search_index.json").write_text(json.dumps(search_index))

    if pending_count >= meta["rewrite_threshold"]:
        feedback_lines = [
            json.dumps({"query": "grass LOD", "processed": False}),
            json.dumps({"query": "grass density", "processed": False}),
            json.dumps({"query": "grass color", "processed": False}),
        ]
        (topic_dir / "feedback.jsonl").write_text("\n".join(feedback_lines) + "\n")

    return syn_dir


class TestSearchSynthesis:

    def test_synthesis_results_ranked_above_jobs(self, tmp_path):
        """Synthesis chunks score 4.0, above job chunks at 3.0."""
        job_dir = _make_job_index(tmp_path)
        syn_dir = _make_synthesis(tmp_path, pending_count=0)
        result = search_knowledge(
            "grass rendering", job_dirs=[job_dir], synthesis_dir=syn_dir
        )
        assert result["total"] >= 2
        syn_results = [r for r in result["results"] if r["source_type"] == "synthesis"]
        job_results = [r for r in result["results"] if r["source_type"] == "job"]
        assert len(syn_results) > 0
        assert len(job_results) > 0
        # Synthesis score > job score
        assert all(r["score"] == 4.0 for r in syn_results)
        assert all(r["score"] <= 3.0 for r in job_results)
        # Synthesis results come first
        first_job_idx = next(
            i for i, r in enumerate(result["results"]) if r["source_type"] == "job"
        )
        first_syn_idx = next(
            i for i, r in enumerate(result["results"]) if r["source_type"] == "synthesis"
        )
        assert first_syn_idx < first_job_idx

    def test_synthesis_not_included_when_no_match(self, tmp_path):
        """Query 'water simulation' returns no synthesis results from a grass doc."""
        job_dir = _make_job_index(tmp_path)
        syn_dir = _make_synthesis(tmp_path, pending_count=0)
        result = search_knowledge(
            "water simulation", job_dirs=[job_dir], synthesis_dir=syn_dir
        )
        syn_results = [
            r for r in result["results"] if r.get("source_type") == "synthesis"
        ]
        assert len(syn_results) == 0

    def test_rewrite_requested_when_threshold_exceeded(self, tmp_path):
        """When pending_feedback_count >= rewrite_threshold, returns rewrite_requested."""
        job_dir = _make_job_index(tmp_path)
        syn_dir = _make_synthesis(tmp_path, pending_count=5)
        result = search_knowledge(
            "grass rendering", job_dirs=[job_dir], synthesis_dir=syn_dir
        )
        assert result["rewrite_requested"] is True
        assert result["topic"] == "Grass Rendering"
        assert result["topic_slug"] == "grass-rendering"
        assert "current_doc" in result
        assert "Consolidated grass rendering" in result["current_doc"]
        assert "pending_feedback" in result
        assert len(result["pending_feedback"]) >= 1
        assert "instructions" in result

    def test_no_synthesis_dir_works(self, tmp_path):
        """Omitting synthesis_dir works as before (backward compat)."""
        job_dir = _make_job_index(tmp_path)
        result = search_knowledge("grass", job_dirs=[job_dir])
        assert result["total"] >= 1
        assert "results" in result

    def test_source_type_on_job_results(self, tmp_path):
        """Job-level results have source_type='job'."""
        job_dir = _make_job_index(tmp_path)
        result = search_knowledge("grass", job_dirs=[job_dir])
        for r in result["results"]:
            assert r["source_type"] == "job"
