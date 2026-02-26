"""Per-job topic index for technique deduplication.

Accumulates canonical topic names during pipeline extraction via
server-side heuristic matching (exact, prefix, containment).
"""

from __future__ import annotations


def _tokenize(text: str) -> list[str]:
    """Split text into lowercase word tokens."""
    return text.strip().lower().split()


def _shared_prefix_len(a: list[str], b: list[str]) -> int:
    """Count shared prefix words between two token lists."""
    count = 0
    for wa, wb in zip(a, b):
        if wa == wb:
            count += 1
        else:
            break
    return count


_PREFIX_THRESHOLD = 4
_CONTAINMENT_MIN_WORDS = 3


class TopicIndex:
    def __init__(self):
        self._entries: dict[str, dict] = {}
        self._counter: int = 0

    def add(self, technique: str, *, task_id: str, section_index: int) -> str | None:
        normalized = technique.strip().lower()
        if not normalized:
            return None

        # 1. Exact match
        if normalized in self._entries:
            entry = self._entries[normalized]
            if technique not in entry["variants"]:
                entry["variants"].append(technique)
            if section_index not in entry["sections"]:
                entry["sections"].append(section_index)
            return entry["canonical"]

        tokens = _tokenize(technique)

        # 2. Prefix match (4+ shared prefix words)
        best_prefix_key = None
        best_prefix_len = 0
        for key, entry in self._entries.items():
            existing_tokens = _tokenize(entry["canonical"])
            shared = _shared_prefix_len(tokens, existing_tokens)
            if shared >= _PREFIX_THRESHOLD and shared > best_prefix_len:
                best_prefix_key = key
                best_prefix_len = shared

        if best_prefix_key is not None:
            entry = self._entries[best_prefix_key]
            orig_words = entry["canonical"].split()
            new_canonical = " ".join(orig_words[:best_prefix_len])

            if technique not in entry["variants"]:
                entry["variants"].append(technique)
            if section_index not in entry["sections"]:
                entry["sections"].append(section_index)

            if len(new_canonical) < len(entry["canonical"]):
                old_key = best_prefix_key
                new_key = new_canonical.strip().lower()
                entry["canonical"] = new_canonical
                if new_key != old_key:
                    self._entries[new_key] = entry
                    del self._entries[old_key]

            return entry["canonical"]

        # 3. Containment match
        for key, entry in list(self._entries.items()):
            canonical_lower = entry["canonical"].strip().lower()
            canonical_words = len(canonical_lower.split())

            if canonical_words >= _CONTAINMENT_MIN_WORDS and canonical_lower in normalized:
                if technique not in entry["variants"]:
                    entry["variants"].append(technique)
                if section_index not in entry["sections"]:
                    entry["sections"].append(section_index)
                return entry["canonical"]

            if len(tokens) >= _CONTAINMENT_MIN_WORDS and normalized in canonical_lower:
                if technique not in entry["variants"]:
                    entry["variants"].append(technique)
                if section_index not in entry["sections"]:
                    entry["sections"].append(section_index)
                entry["canonical"] = technique
                new_key = normalized
                if new_key != key:
                    self._entries[new_key] = entry
                    del self._entries[key]
                return technique

        # 4. No match — create new entry
        self._counter += 1
        self._entries[normalized] = {
            "id": f"t_{self._counter:03d}",
            "canonical": technique,
            "variants": [technique],
            "first_seen": {"task_id": task_id, "section_index": section_index},
            "sections": [section_index],
            "category": None,
        }
        return None

    def extract_and_add(self, result: dict, *, task_id: str, section_index: int) -> None:
        techniques: list[str] = []
        analysis = result.get("analysis", {})
        if isinstance(analysis, dict):
            inner = analysis.get("analysis", analysis)
            if isinstance(inner, dict):
                techniques.extend(inner.get("techniques_observed", []))
        techniques.extend(result.get("key_techniques", []))
        for t in techniques:
            if isinstance(t, str) and t.strip():
                self.add(t.strip(), task_id=task_id, section_index=section_index)

    def to_compact_list(self) -> list[dict]:
        return [
            {"name": entry["canonical"], "seen_in": len(entry["sections"])}
            for entry in self._entries.values()
        ]

    def to_consolidation_dict(self) -> dict:
        """Compact serialization for consolidation — omits id/first_seen."""
        return {
            "entries": {
                k: {
                    "canonical": v["canonical"],
                    "variants": v["variants"],
                    "sections": v["sections"],
                }
                for k, v in self._entries.items()
            },
            "counter": self._counter,
        }

    def pre_cluster(self, threshold: float = 0.5) -> list[list[str]]:
        """Group topic canonicals by word overlap for consolidation hints.

        Returns clusters of 2+ topics whose Jaccard word-overlap exceeds
        *threshold*.  Singletons are omitted — the agent only needs hints
        about potential merges.
        """
        canonicals = [e["canonical"] for e in self._entries.values()]
        token_sets = [set(_tokenize(c)) for c in canonicals]

        # Union-Find for clustering
        parent = list(range(len(canonicals)))

        def find(x: int) -> int:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(a: int, b: int) -> None:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[rb] = ra

        for i in range(len(canonicals)):
            for j in range(i + 1, len(canonicals)):
                if not token_sets[i] or not token_sets[j]:
                    continue
                intersection = len(token_sets[i] & token_sets[j])
                union_size = len(token_sets[i] | token_sets[j])
                if intersection / union_size >= threshold:
                    union(i, j)

        # Collect clusters
        groups: dict[int, list[str]] = {}
        for i, c in enumerate(canonicals):
            root = find(i)
            groups.setdefault(root, []).append(c)

        return [members for members in groups.values() if len(members) >= 2]

    def to_dict(self) -> dict:
        return {"entries": dict(self._entries), "counter": self._counter}

    @classmethod
    def from_dict(cls, data: dict) -> TopicIndex:
        idx = cls()
        idx._entries = dict(data.get("entries", {}))
        idx._counter = data.get("counter", 0)
        return idx
