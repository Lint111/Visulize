"""Per-job operation index for per-section operation accumulation.

Collects operations from EXTRACT_SECTION_OPERATIONS results as they
arrive, deduplicates by name+category, and prepares context for the
final CONSOLIDATE_OPERATIONS agent task.
"""

from __future__ import annotations


def _tokenize(name: str) -> list[str]:
    """Split an operation name into lowercase word tokens."""
    return name.strip().lower().replace("_", " ").split()


def _shared_prefix_len(a: list[str], b: list[str]) -> int:
    """Count shared prefix words between two token lists."""
    count = 0
    for wa, wb in zip(a, b):
        if wa == wb:
            count += 1
        else:
            break
    return count


_PREFIX_TOKEN_THRESHOLD = 2  # 2+ shared prefix tokens triggers prefix match


class OperationIndex:
    def __init__(self):
        self._operations: dict[str, dict] = {}  # keyed by "name:category"
        self._sequences: list[dict] = []
        self._counter: int = 0

    # ------------------------------------------------------------------
    # Accumulation
    # ------------------------------------------------------------------

    def add_section_result(self, section_index: int, result: dict) -> None:
        """Accumulate ops from one EXTRACT_SECTION_OPERATIONS result."""
        for op in result.get("operations", []):
            self._add(op, section_index)

        seq = result.get("sequence", {})
        if isinstance(seq, dict) and seq.get("steps"):
            # Handle both formats: inline [{"op": "op_001", ...}] and legacy ["op_001"]
            raw_steps = seq["steps"]
            normalized_steps = []
            for step in raw_steps:
                if isinstance(step, dict):
                    normalized_steps.append(step)  # inline format
                elif isinstance(step, str):
                    # Legacy flat format — wrap it, pulling bindings from flat dict
                    bindings = {}
                    flat_bindings = seq.get("bindings", {})
                    prefix = f"{step}."
                    for bk, bv in flat_bindings.items():
                        if bk.startswith(prefix):
                            bindings[bk[len(prefix):]] = bv
                    normalized_steps.append({"op": step, "bindings": bindings, "note": ""})
            self._sequences.append({
                "section_index": section_index,
                "steps": normalized_steps,
            })

    def _add(self, op: dict, section_index: int) -> None:
        """Add a single operation with tiered dedup matching."""
        name = op.get("name", "")
        category = op.get("category", "")
        exact_key = f"{name}:{category}".lower()

        # 1. Exact match on name:category
        if exact_key in self._operations:
            self._merge_into(self._operations[exact_key], op, section_index)
            return

        # 2. Name-only match — same name, different category
        name_lower = name.lower()
        for key, existing in self._operations.items():
            if existing["name"].lower() == name_lower:
                self._merge_into(existing, op, section_index)
                # Broaden category if different
                if existing["category"].lower() != category.lower() and category:
                    existing["category"] = category
                return

        # 3. Prefix match — 2+ shared prefix tokens in name
        tokens = _tokenize(name)
        best_key = None
        best_prefix_len = 0
        for key, existing in self._operations.items():
            existing_tokens = _tokenize(existing["name"])
            shared = _shared_prefix_len(tokens, existing_tokens)
            if shared >= _PREFIX_TOKEN_THRESHOLD and shared > best_prefix_len:
                best_key = key
                best_prefix_len = shared

        if best_key is not None:
            self._merge_into(self._operations[best_key], op, section_index)
            return

        # 4. No match — create new entry
        self._counter += 1
        self._operations[exact_key] = {
            "id": f"op_{self._counter:03d}",
            "name": name,
            "category": category,
            "parameters": op.get("parameters", {}),
            "description": op.get("description", ""),
            "sections": [section_index],
            "original_ids": {section_index: op.get("id", "")},
        }

    def _merge_into(self, existing: dict, op: dict, section_index: int) -> None:
        """Merge an incoming op into an existing entry."""
        if section_index not in existing["sections"]:
            existing["sections"].append(section_index)
        existing["original_ids"][section_index] = op.get("id", "")
        # Keep richer parameter set
        new_params = op.get("parameters", {})
        if isinstance(new_params, dict) and len(new_params) > len(existing.get("parameters", {})):
            existing["parameters"] = new_params
        # Keep longer description
        new_desc = op.get("description", "")
        if len(new_desc) > len(existing.get("description", "")):
            existing["description"] = new_desc

    # ------------------------------------------------------------------
    # Context distribution
    # ------------------------------------------------------------------

    def to_compact_list(self) -> list[dict]:
        """Compact summary for per-section task context (like TopicIndex.to_compact_list)."""
        return [
            {"name": op["name"], "category": op["category"], "seen_in": len(op["sections"])}
            for op in self._operations.values()
        ]

    def pre_cluster(self, threshold: float = 0.5) -> list[list[str]]:
        """Group operations by word overlap for consolidation hints.

        Returns clusters of 2+ operations that should be reviewed for merging.
        Uses Jaccard word-overlap on operation names, same algorithm as
        TopicIndex.pre_cluster.
        """
        names = [op["name"] for op in self._operations.values()]
        token_sets = [set(_tokenize(n)) for n in names]

        # Union-Find for clustering
        parent = list(range(len(names)))

        def find(x: int) -> int:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(a: int, b: int) -> None:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[rb] = ra

        for i in range(len(names)):
            for j in range(i + 1, len(names)):
                if not token_sets[i] or not token_sets[j]:
                    continue
                intersection = len(token_sets[i] & token_sets[j])
                union_size = len(token_sets[i] | token_sets[j])
                if intersection / union_size >= threshold:
                    union(i, j)

        # Collect clusters
        groups: dict[int, list[str]] = {}
        for i, n in enumerate(names):
            root = find(i)
            groups.setdefault(root, []).append(n)

        return [members for members in groups.values() if len(members) >= 2]

    # ------------------------------------------------------------------
    # Consolidation context
    # ------------------------------------------------------------------

    def to_consolidation_context(self) -> dict:
        """Prepare context for the CONSOLIDATE_OPERATIONS agent task."""
        return {
            "pre_merged_operations": list(self._operations.values()),
            "section_sequences": self._sequences,
            "stats": {
                "unique_ops": len(self._operations),
                "total_sequences": len(self._sequences),
            },
        }

    # ------------------------------------------------------------------
    # Serialization
    # ------------------------------------------------------------------

    def to_dict(self) -> dict:
        return {
            "operations": dict(self._operations),
            "sequences": list(self._sequences),
            "counter": self._counter,
        }

    @classmethod
    def from_dict(cls, data: dict) -> OperationIndex:
        idx = cls()
        ops = dict(data.get("operations", {}))
        # JSON stringifies int keys — restore them
        for op in ops.values():
            if "original_ids" in op and isinstance(op["original_ids"], dict):
                op["original_ids"] = {int(k): v for k, v in op["original_ids"].items()}
        idx._operations = ops
        idx._sequences = list(data.get("sequences", []))
        idx._counter = data.get("counter", 0)
        return idx
