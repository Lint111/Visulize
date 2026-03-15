"""Search engine — three-tier search over search_index.json artifacts."""

import json
import logging
import re
from pathlib import Path
from typing import Any

logger = logging.getLogger("visulize.search.engine")

_CORPUS_FILE_MAP: dict[str, str] = {
    "knowledge": "knowledge.md",
    "skill": "skill.md",
    "operations": "operations.json",
}

_DEFAULT_CORPUS = ["knowledge", "skill"]


def _tokenize_query(query: str) -> list[str]:
    """Split on non-word chars, lowercase, filter empty."""
    return [t for t in re.split(r"\W+", query.lower()) if t]


def _load_index(job_dir: Path) -> dict[str, Any] | None:
    """Load search_index.json from job_dir/output/. Returns None if missing or corrupt."""
    index_path = job_dir / "output" / "search_index.json"
    if not index_path.exists():
        return None
    try:
        return json.loads(index_path.read_text())
    except (json.JSONDecodeError, OSError):
        logger.warning("Failed to load search index from %s", index_path)
        return None


def _filter_by_corpus(
    chunks: list[dict[str, Any]], corpus: list[str]
) -> list[dict[str, Any]]:
    """Keep only chunks whose file matches the corpus filter."""
    allowed_files = {_CORPUS_FILE_MAP[c] for c in corpus if c in _CORPUS_FILE_MAP}
    return [ch for ch in chunks if ch["file"] in allowed_files]


def _read_chunk_content(chunk: dict[str, Any], job_dir: Path) -> str:
    """Read full content for a chunk from disk."""
    file_name = chunk["file"]
    file_path = job_dir / "output" / file_name

    if file_name == "operations.json":
        ops_data = json.loads(file_path.read_text())
        op_id = chunk.get("operation_id", "")
        for op in ops_data.get("operations", []):
            if op["id"] == op_id:
                return json.dumps(op, indent=2)
        return ""

    # Markdown file — read lines in range
    start = chunk.get("start_line")
    end = chunk.get("end_line")
    if start is None or end is None:
        return ""
    text = file_path.read_text()
    lines = text.split("\n")
    # start_line and end_line are 1-indexed
    return "\n".join(lines[start - 1 : end])


def search_knowledge(
    query: str,
    *,
    job_dirs: list[Path],
    corpus: list[str] | None = None,
    verbose: bool = False,
    page: int = 1,
    page_size: int = 10,
) -> dict[str, Any]:
    """Search across one or more job indexes with three-tier scoring.

    Returns {total, page, page_size, results}.
    """
    if corpus is None:
        corpus = list(_DEFAULT_CORPUS)

    tokens = _tokenize_query(query)
    query_lower = query.lower().strip()
    all_results: list[dict[str, Any]] = []

    for job_dir in job_dirs:
        index = _load_index(job_dir)
        if index is None:
            continue
        job_id = index.get("job_id", "")
        source = index.get("source", "")
        chunks = _filter_by_corpus(index.get("chunks", []), corpus)
        topics = index.get("topics", {})
        ops_by_cat = index.get("operations_by_category", {})

        scored: dict[str, dict[str, Any]] = {}

        # --- Tier 1: structured (score=3.0) ---
        tier1_ids: set[str] = set()

        # Check topics reverse index
        for topic_key, chunk_ids in topics.items():
            topic_lower = topic_key.lower()
            # Bidirectional containment
            if query_lower in topic_lower or topic_lower in query_lower:
                for cid in chunk_ids:
                    tier1_ids.add(cid)

        # Check operations_by_category
        for cat_key, chunk_ids in ops_by_cat.items():
            cat_lower = cat_key.lower()
            if query_lower in cat_lower or cat_lower in query_lower:
                for cid in chunk_ids:
                    tier1_ids.add(cid)

        for chunk in chunks:
            if chunk["id"] in tier1_ids:
                scored[chunk["id"]] = _make_result(
                    chunk, job_id, source, score=3.0, tier="structured"
                )

        # --- Tier 2: tag_fuzzy (score=2.0) ---
        for chunk in chunks:
            if chunk["id"] in scored:
                continue
            chunk_tags = chunk.get("tags", [])
            matched = False
            for token in tokens:
                for tag in chunk_tags:
                    tag_lower = tag.lower()
                    if token in tag_lower or tag_lower in token:
                        matched = True
                        break
                if matched:
                    break
            if matched:
                scored[chunk["id"]] = _make_result(
                    chunk, job_id, source, score=2.0, tier="tag_fuzzy"
                )

        # --- Tier 3: fulltext (score=1.0 per token hit) ---
        for chunk in chunks:
            if chunk["id"] in scored:
                continue
            content = _read_chunk_content(chunk, job_dir)
            content_lower = content.lower()
            hits = sum(1 for t in tokens if t in content_lower)
            if hits > 0:
                scored[chunk["id"]] = _make_result(
                    chunk, job_id, source, score=1.0 * hits, tier="fulltext"
                )

        # Add verbose content
        if verbose:
            for cid, entry in scored.items():
                chunk = next(c for c in chunks if c["id"] == cid)
                entry["content"] = _read_chunk_content(chunk, job_dir)

        all_results.extend(scored.values())

    # Sort: score desc, file name asc, start_line asc
    all_results.sort(
        key=lambda r: (-r["score"], r["file"], r.get("start_line") or 0)
    )

    total = len(all_results)
    start_idx = (page - 1) * page_size
    end_idx = start_idx + page_size
    page_results = all_results[start_idx:end_idx]

    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "results": page_results,
    }


def _make_result(
    chunk: dict[str, Any],
    job_id: str,
    source: str,
    score: float,
    tier: str,
) -> dict[str, Any]:
    """Build a result entry from a chunk."""
    entry: dict[str, Any] = {
        "job_id": job_id,
        "source": source,
        "id": chunk["id"],
        "file": chunk["file"],
        "heading": chunk["heading"],
        "score": score,
        "tier": tier,
        "tags": chunk.get("tags", []),
        "content_preview": chunk.get("content_preview", ""),
        "images": chunk.get("images", []),
    }
    if "start_line" in chunk:
        entry["start_line"] = chunk["start_line"]
    if "end_line" in chunk:
        entry["end_line"] = chunk["end_line"]
    if "operation_id" in chunk:
        entry["operation_id"] = chunk["operation_id"]
    if "category" in chunk:
        entry["category"] = chunk["category"]
    return entry
