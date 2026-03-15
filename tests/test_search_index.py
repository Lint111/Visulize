"""Tests for search index builder."""

import json
from pathlib import Path

from visulize.export.search_index import build_search_index


SAMPLE_KNOWLEDGE = """\
# Video Title

## Overview

This video covers leaf texturing and UV unwrapping techniques.

![Leaf setup](sections/002/keyframes/frame_003.png)

## Leaf Texture Workflow

Detailed steps for creating leaf textures using Substance Painter.

![Texture result](output/annotated/frame_002_003_annotated.png)

## UV Unwrapping Best Practices

How to properly unwrap organic meshes for clean UV islands.
"""

SAMPLE_SKILL = """\
---
name: Stylized Plant Creation
category: 3D Modeling
---

## Summary

Learn to create stylized plants.

### S1: Base Mesh Modeling

Start with a low-poly cylinder in Maya. Extrude edges to form branches.

### S2: Leaf Sculpting

Use ZBrush alpha brushes for leaf detail.
"""

SAMPLE_OPERATIONS = {
    "operations": [
        {"id": "op_001", "name": "Extrude Edges", "category": "modeling", "description": "Select edge loop and extrude along normals", "parameters": {"distance": "float"}, "ui_path": "Mesh > Extrude"},
        {"id": "op_002", "name": "Apply Noise Displacement", "category": "sculpting", "description": "Add procedural noise to break up surface uniformity", "parameters": {"intensity": "float", "scale": "float"}, "ui_path": "Tool > Surface > Noise"},
    ]
}

SAMPLE_TOPIC_INDEX = {
    "entries": {
        "leaf texture": {"canonical": "Leaf Texture", "variants": ["Leaf Texture", "leaf texturing"], "sections": [0, 2], "category": None},
        "uv unwrapping": {"canonical": "UV Unwrapping", "variants": ["UV Unwrapping", "UV unwrap"], "sections": [1], "category": None},
        "noise displacement": {"canonical": "Noise Displacement", "variants": ["Noise Displacement", "procedural noise"], "sections": [1, 2], "category": None},
    },
    "counter": 3,
}


def _write_fixtures(tmp_path: Path) -> Path:
    """Write sample artifacts to tmp_path/output/ and return job_dir (tmp_path)."""
    output = tmp_path / "output"
    output.mkdir()
    (output / "knowledge.md").write_text(SAMPLE_KNOWLEDGE)
    (output / "skill.md").write_text(SAMPLE_SKILL)
    (output / "operations.json").write_text(json.dumps(SAMPLE_OPERATIONS))
    return tmp_path


class TestBuildSearchIndex:

    def test_build_search_index_creates_file(self, tmp_path):
        job_dir = _write_fixtures(tmp_path)
        result = build_search_index(job_dir, "job123", "https://example.com/video", SAMPLE_TOPIC_INDEX)
        assert result.exists()
        data = json.loads(result.read_text())
        assert data["version"] == 1
        assert data["job_id"] == "job123"
        assert data["source"] == "https://example.com/video"
        assert "built_at" in data

    def test_build_search_index_chunks_knowledge(self, tmp_path):
        job_dir = _write_fixtures(tmp_path)
        result = build_search_index(job_dir, "job123", "https://example.com/video", SAMPLE_TOPIC_INDEX)
        data = json.loads(result.read_text())
        knowledge_chunks = [c for c in data["chunks"] if c["file"] == "knowledge.md"]
        headings = [c["heading"] for c in knowledge_chunks]
        assert "Overview" in headings
        assert "Leaf Texture Workflow" in headings
        assert "UV Unwrapping Best Practices" in headings

    def test_build_search_index_chunks_skill(self, tmp_path):
        job_dir = _write_fixtures(tmp_path)
        result = build_search_index(job_dir, "job123", "https://example.com/video", SAMPLE_TOPIC_INDEX)
        data = json.loads(result.read_text())
        skill_chunks = [c for c in data["chunks"] if c["file"] == "skill.md"]
        headings = [c["heading"] for c in skill_chunks]
        assert "S1: Base Mesh Modeling" in headings
        assert "S2: Leaf Sculpting" in headings

    def test_build_search_index_chunks_operations(self, tmp_path):
        job_dir = _write_fixtures(tmp_path)
        result = build_search_index(job_dir, "job123", "https://example.com/video", SAMPLE_TOPIC_INDEX)
        data = json.loads(result.read_text())
        op_chunks = [c for c in data["chunks"] if c["file"] == "operations.json"]
        assert len(op_chunks) == 2
        ids = {c["id"] for c in op_chunks}
        assert "o-op_001" in ids
        assert "o-op_002" in ids
        op1 = next(c for c in op_chunks if c["id"] == "o-op_001")
        assert op1["operation_id"] == "op_001"
        assert op1["category"] == "modeling"

    def test_build_search_index_extracts_images(self, tmp_path):
        job_dir = _write_fixtures(tmp_path)
        result = build_search_index(job_dir, "job123", "https://example.com/video", SAMPLE_TOPIC_INDEX)
        data = json.loads(result.read_text())
        knowledge_chunks = [c for c in data["chunks"] if c["file"] == "knowledge.md"]
        overview = next(c for c in knowledge_chunks if c["heading"] == "Overview")
        assert "sections/002/keyframes/frame_003.png" in overview["images"]
        leaf_tex = next(c for c in knowledge_chunks if c["heading"] == "Leaf Texture Workflow")
        assert "output/annotated/frame_002_003_annotated.png" in leaf_tex["images"]

    def test_build_search_index_topics_reverse_index(self, tmp_path):
        job_dir = _write_fixtures(tmp_path)
        result = build_search_index(job_dir, "job123", "https://example.com/video", SAMPLE_TOPIC_INDEX)
        data = json.loads(result.read_text())
        topics = data["topics"]
        assert "leaf texture" in topics
        assert isinstance(topics["leaf texture"], list)
        assert len(topics["leaf texture"]) > 0
        assert "operations_by_category" in data
        assert "modeling" in data["operations_by_category"]
        assert "sculpting" in data["operations_by_category"]

    def test_build_search_index_no_artifacts_graceful(self, tmp_path):
        # Empty output dir — no knowledge.md, skill.md, or operations.json
        (tmp_path / "output").mkdir()
        result = build_search_index(tmp_path, "job_empty", "https://example.com/none", {})
        data = json.loads(result.read_text())
        assert data["chunks"] == []
        assert data["topics"] == {}
        assert data["operations_by_category"] == {}


def test_search_end_to_end(tmp_path):
    """Full flow: build index → search → verify results."""
    from visulize.export.search_index import build_search_index
    from visulize.search.engine import search_knowledge

    job_dir = _write_fixtures(tmp_path)
    build_search_index(job_dir, "abc123", "Test Video", SAMPLE_TOPIC_INDEX)

    # Structured match
    result = search_knowledge("leaf texture", job_dirs=[job_dir])
    assert result["total"] > 0
    assert any(r["tier"] == "structured" for r in result["results"])

    # Verbose mode
    result_v = search_knowledge("leaf texture", job_dirs=[job_dir], verbose=True)
    assert all("content" in r for r in result_v["results"])

    # Operations corpus
    result_ops = search_knowledge("sculpting", job_dirs=[job_dir], corpus=["operations"])
    assert result_ops["total"] > 0

    # Pagination
    result_p1 = search_knowledge("leaf", job_dirs=[job_dir], page=1, page_size=1)
    assert len(result_p1["results"]) == 1
    assert result_p1["total"] >= 2

    # Cross-job (passing same dir twice)
    result_cross = search_knowledge("leaf", job_dirs=[job_dir, job_dir])
    assert result_cross["total"] >= 2
