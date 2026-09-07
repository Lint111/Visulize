"""Topic matcher — routes search queries to synthesis documents.

Uses Jaccard similarity and bidirectional containment to match queries
against known topics. Simplified from TopicIndex canonicalization patterns
for topic-level matching at search time.
"""

from __future__ import annotations

import re


def slugify(text: str) -> str:
    """Lowercase, strip non-word chars, replace spaces/underscores with hyphens, max 60 chars."""
    s = text.strip().lower()
    s = re.sub(r"[^\w\s-]", "", s)          # strip punctuation
    s = re.sub(r"[\s_]+", "-", s)            # spaces/underscores → hyphens
    s = re.sub(r"-+", "-", s).strip("-")     # collapse multiple hyphens
    return s[:60]


def _tokenize(text: str) -> set[str]:
    """Split on \\W+, lowercase, return set."""
    return {t for t in re.split(r"\W+", text.lower()) if t}


def _jaccard(a: set[str], b: set[str]) -> float:
    """Jaccard similarity between two token sets."""
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def find_matching_topic(
    query: str,
    topics: list[dict],
    *,
    jaccard_threshold: float = 0.5,
) -> dict | None:
    """Match query against topics list.

    Each topic dict should have a ``"topic"`` key (the topic name) and
    optionally a ``"source_queries"`` list of strings.

    Matching order:
    1. Check source_queries for bidirectional containment (immediate return).
    2. Check topic name Jaccard similarity.
    Returns best match or None.
    """
    q_lower = query.strip().lower()
    q_tokens = _tokenize(query)

    # Pass 1: bidirectional containment on source_queries
    for topic in topics:
        for sq in topic.get("source_queries", []):
            sq_lower = sq.strip().lower()
            if q_lower in sq_lower or sq_lower in q_lower:
                return topic

    # Pass 2: Jaccard on topic name
    best: dict | None = None
    best_score = 0.0
    for topic in topics:
        topic_name = topic.get("topic") or topic.get("name", "")
        name_tokens = _tokenize(topic_name)
        score = _jaccard(q_tokens, name_tokens)
        if score >= jaccard_threshold and score > best_score:
            best_score = score
            best = topic

    return best


def should_merge(
    new_topic: str,
    existing: list[dict],
    *,
    merge_threshold: float = 0.6,
) -> dict | None:
    """Check if new topic should merge into an existing one via Jaccard.

    *existing* is a list of topic meta dicts (with ``"topic"`` and ``"slug"`` keys).
    Returns the best matching topic dict, or None if no match exceeds
    *merge_threshold*.
    """
    new_tokens = _tokenize(new_topic)
    best: dict | None = None
    best_score = 0.0

    for topic in existing:
        topic_name = topic.get("topic") or topic.get("name", "")
        score = _jaccard(new_tokens, _tokenize(topic_name))
        if score >= merge_threshold and score > best_score:
            best_score = score
            best = topic

    return best
