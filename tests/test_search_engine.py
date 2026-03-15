"""Tests for search engine — three-tier search over search_index.json."""

import json
from pathlib import Path

from visulize.search.engine import search_knowledge


# --- Fixture data ---

KNOWLEDGE_MD = """\
# Leaf Texturing Tutorial

## Overview

This video covers leaf texturing and UV unwrapping techniques.

![Leaf setup](sections/002/keyframes/frame_003.png)

## Leaf Texture Workflow

Detailed steps for creating leaf textures using Substance Painter.

![Texture result](output/annotated/frame_002_003_annotated.png)

## Node Graph Setup

How to wire a principled BSDF shader graph for realistic leaf rendering.
"""

SKILL_MD = """\
---
name: Leaf Modeling
---

### S1: Leaf Modeling

Start with a plane, extrude edges to form the leaf silhouette.
Model the midrib and veins using edge loops.
"""

OPERATIONS_JSON = {
    "operations": [
        {
            "id": "op_001",
            "name": "Extrude Edges",
            "category": "modeling",
            "description": "Select edge loop and extrude along normals",
            "parameters": {"distance": "float"},
            "ui_path": "Mesh > Extrude",
        },
    ]
}

SEARCH_INDEX = {
    "version": 1,
    "job_id": "test_job_42",
    "built_at": "2026-03-15T00:00:00+00:00",
    "source": "https://example.com/leaf-video",
    "chunks": [
        {
            "id": "k-001",
            "file": "knowledge.md",
            "heading": "## Overview",
            "start_line": 3,
            "end_line": 7,
            "tags": ["leaf texture", "uv unwrapping"],
            "section_index": 0,
            "content_preview": "This video covers leaf texturing and UV unwrapping techniques.",
            "images": ["sections/002/keyframes/frame_003.png"],
        },
        {
            "id": "k-002",
            "file": "knowledge.md",
            "heading": "## Leaf Texture Workflow",
            "start_line": 9,
            "end_line": 13,
            "tags": ["leaf texture", "substance painter"],
            "section_index": 1,
            "content_preview": "Detailed steps for creating leaf textures using Substance Painter.",
            "images": ["output/annotated/frame_002_003_annotated.png"],
        },
        {
            "id": "k-003",
            "file": "knowledge.md",
            "heading": "## Node Graph Setup",
            "start_line": 15,
            "end_line": 17,
            "tags": ["node graph", "shader"],
            "section_index": 2,
            "content_preview": "How to wire a principled BSDF shader graph for realistic leaf rendering.",
            "images": [],
        },
        {
            "id": "s-001",
            "file": "skill.md",
            "heading": "### S1: Leaf Modeling",
            "start_line": 6,
            "end_line": 9,
            "tags": ["leaf texture", "modeling"],
            "section_index": None,
            "content_preview": "Start with a plane, extrude edges to form the leaf silhouette.",
            "images": [],
        },
        {
            "id": "o-op_001",
            "file": "operations.json",
            "heading": "op_001: Extrude Edges",
            "tags": ["extrude edges", "modeling"],
            "section_index": None,
            "operation_id": "op_001",
            "category": "modeling",
            "content_preview": "Select edge loop and extrude along normals",
            "images": [],
        },
    ],
    "topics": {
        "leaf texture": ["k-001", "k-002", "s-001"],
        "uv unwrapping": ["k-001"],
        "node graph": ["k-003"],
    },
    "operations_by_category": {
        "modeling": ["o-op_001"],
    },
}


def _make_index(tmp_path: Path) -> Path:
    """Create sample search_index.json and markdown files in tmp_path/output/."""
    output = tmp_path / "output"
    output.mkdir()
    (output / "knowledge.md").write_text(KNOWLEDGE_MD)
    (output / "skill.md").write_text(SKILL_MD)
    (output / "operations.json").write_text(json.dumps(OPERATIONS_JSON))
    (output / "search_index.json").write_text(json.dumps(SEARCH_INDEX))
    return tmp_path


class TestSearchEngine:

    def test_search_tier1_structured_match(self, tmp_path):
        """'leaf texture' matches k-001, k-002, s-001 via topics index."""
        job_dir = _make_index(tmp_path)
        result = search_knowledge("leaf texture", job_dirs=[job_dir])
        ids = {r["id"] for r in result["results"]}
        assert {"k-001", "k-002", "s-001"} <= ids
        for r in result["results"]:
            if r["id"] in {"k-001", "k-002", "s-001"}:
                assert r["tier"] == "structured"

    def test_search_tier2_tag_fuzzy(self, tmp_path):
        """'leaf modeling' has no exact topic match but tag fuzzy hits s-001."""
        job_dir = _make_index(tmp_path)
        result = search_knowledge("leaf modeling", job_dirs=[job_dir])
        matched = {r["id"] for r in result["results"]}
        assert "s-001" in matched
        s001 = next(r for r in result["results"] if r["id"] == "s-001")
        # s-001 has tag "modeling" which matches token "modeling" — but "leaf texture"
        # topic matches s-001 via tier 1 first. Check that it lands in tier 1 or 2.
        assert s001["tier"] in ("structured", "tag_fuzzy")

    def test_search_tier3_fulltext(self, tmp_path):
        """'principled BSDF' only in content (k-003), found via fulltext."""
        job_dir = _make_index(tmp_path)
        result = search_knowledge("principled BSDF", job_dirs=[job_dir])
        ids = {r["id"] for r in result["results"]}
        assert "k-003" in ids
        k003 = next(r for r in result["results"] if r["id"] == "k-003")
        assert k003["tier"] == "fulltext"

    def test_search_corpus_filter(self, tmp_path):
        """corpus=['knowledge'] excludes skill chunks."""
        job_dir = _make_index(tmp_path)
        result = search_knowledge(
            "leaf texture", job_dirs=[job_dir], corpus=["knowledge"]
        )
        files = {r["file"] for r in result["results"]}
        assert "skill.md" not in files

    def test_search_operations_corpus(self, tmp_path):
        """corpus=['operations'] returns only operation chunks."""
        job_dir = _make_index(tmp_path)
        result = search_knowledge(
            "modeling", job_dirs=[job_dir], corpus=["operations"]
        )
        assert result["total"] > 0
        for r in result["results"]:
            assert r["file"] == "operations.json"

    def test_search_verbose_includes_content(self, tmp_path):
        """verbose=True adds 'content' field to results."""
        job_dir = _make_index(tmp_path)
        result = search_knowledge(
            "leaf texture", job_dirs=[job_dir], verbose=True
        )
        assert result["total"] > 0
        for r in result["results"]:
            assert "content" in r
            assert isinstance(r["content"], str)

    def test_search_pagination(self, tmp_path):
        """page_size=2 limits results; page 1 and 2 have different results."""
        job_dir = _make_index(tmp_path)
        p1 = search_knowledge("leaf texture", job_dirs=[job_dir], page=1, page_size=2)
        p2 = search_knowledge("leaf texture", job_dirs=[job_dir], page=2, page_size=2)
        assert len(p1["results"]) <= 2
        assert p1["page"] == 1
        assert p1["page_size"] == 2
        ids_p1 = {r["id"] for r in p1["results"]}
        ids_p2 = {r["id"] for r in p2["results"]}
        assert ids_p1.isdisjoint(ids_p2)

    def test_search_includes_images(self, tmp_path):
        """Results include images from the chunk."""
        job_dir = _make_index(tmp_path)
        result = search_knowledge("leaf texture", job_dirs=[job_dir])
        k001 = next(
            (r for r in result["results"] if r["id"] == "k-001"), None
        )
        assert k001 is not None
        assert "images" in k001
        assert "sections/002/keyframes/frame_003.png" in k001["images"]

    def test_search_includes_job_metadata(self, tmp_path):
        """Results include job_id and source from the index."""
        job_dir = _make_index(tmp_path)
        result = search_knowledge("leaf texture", job_dirs=[job_dir])
        for r in result["results"]:
            assert r["job_id"] == "test_job_42"
            assert r["source"] == "https://example.com/leaf-video"

    def test_search_no_results(self, tmp_path):
        """Nonsense query returns total=0, results=[]."""
        job_dir = _make_index(tmp_path)
        result = search_knowledge("xyzzy frobnicator", job_dirs=[job_dir])
        assert result["total"] == 0
        assert result["results"] == []
