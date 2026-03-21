"""Context builder for SEARCH_SOURCES and TRIAGE_SOURCES LLM tasks.

ResearchGatherer does NOT perform search/triage itself — those are LLM tasks.
This class builds context dicts for those tasks and processes their results.
"""

from dataclasses import dataclass, field


@dataclass
class ResearchGatherer:
    """Manages context for research source discovery and triage."""

    topic: str
    budget: int
    depth_limit: int = 2
    current_depth: int = 0
    processed_urls: set[str] = field(default_factory=set)

    def build_search_context(
        self,
        existing_topics: list[str] | None = None,
        deferred_sources: list[dict] | None = None,
    ) -> dict:
        """Build context dict for a SEARCH_SOURCES LLM task."""
        return {
            "topic": self.topic,
            "budget": self.budget,
            "depth": self.current_depth,
            "depth_limit": self.depth_limit,
            "existing_topics": existing_topics or [],
            "deferred_sources": deferred_sources or [],
        }

    def build_triage_context(
        self,
        candidates: list[dict],
        existing_topics: list[str] | None = None,
    ) -> dict:
        """Build context dict for a TRIAGE_SOURCES LLM task.

        Filters out already-processed URLs from candidates.
        """
        filtered = [c for c in candidates if c.get("url") not in self.processed_urls]
        return {
            "topic": self.topic,
            "budget": self.budget,
            "candidates": filtered,
            "existing_topics": existing_topics or [],
        }

    def apply_triage_result(self, result: dict) -> tuple[list[dict], list[dict]]:
        """Process triage LLM output into actionable lists.

        Returns (to_process, deferred). Respects budget and skips
        already-processed URLs. Overflow beyond budget goes to deferred.
        """
        prioritized = result.get("prioritized", [])
        deferred = list(result.get("deferred", []))

        # Filter out already-processed URLs
        new_prioritized = [p for p in prioritized if p["url"] not in self.processed_urls]

        # Respect budget: only take up to budget, overflow to deferred
        to_process = new_prioritized[: self.budget]
        overflow = new_prioritized[self.budget :]
        deferred = overflow + deferred

        # Track processed URLs
        for item in to_process:
            self.processed_urls.add(item["url"])

        return to_process, deferred
