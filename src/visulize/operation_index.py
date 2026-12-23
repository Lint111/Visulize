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


def _optional(definition: object) -> object:
    return {**definition, "required": False} if isinstance(definition, dict) else definition


def _union_parameters(existing: dict, incoming: dict) -> dict:
    """Both variants' parameters; one missing from either side is no longer required."""
    merged = {name: (d if name in incoming else _optional(d)) for name, d in existing.items()}
    for name, d in incoming.items():
        if name not in merged:
            merged[name] = _optional(d)
    return merged


class OperationIndex:
    def __init__(self):
        self._operations: dict[str, dict] = {}  # keyed by "name:category"
        self._sequences: list[dict] = []
        self._counter: int = 0
        # "section:section_local_id" -> merged id. original_ids keeps one local id per
        # section, so two local ops of one section merged into one entry lose one there.
        self._local_ids: dict[str, str] = {}

    # ------------------------------------------------------------------
    # Accumulation
    # ------------------------------------------------------------------

    def add_section_result(self, section_index: int, result: dict) -> None:
        """Accumulate ops from one EXTRACT_SECTION_OPERATIONS result."""
        for op in result.get("operations", []):
            entry = self._add(op, section_index)
            if op.get("id"):
                self._local_ids[f"{section_index}:{op['id']}"] = entry["id"]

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

    def _add(self, op: dict, section_index: int) -> dict:
        """Add a single operation with tiered dedup matching; return the entry it landed in."""
        name = op.get("name", "")
        category = op.get("category", "")
        exact_key = f"{name}:{category}".lower()

        # 1. Exact match on name:category
        if exact_key in self._operations:
            self._merge_into(self._operations[exact_key], op, section_index)
            return self._operations[exact_key]

        # 2. Name-only match — same name, different category
        name_lower = name.lower()
        for key, existing in self._operations.items():
            if existing["name"].lower() == name_lower:
                self._merge_into(existing, op, section_index)
                # Broaden category if different
                if existing["category"].lower() != category.lower() and category:
                    existing["category"] = category
                return existing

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
            return self._operations[best_key]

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
        return self._operations[exact_key]

    def _merge_into(self, existing: dict, op: dict, section_index: int) -> None:
        """Merge an incoming op into an existing entry."""
        if section_index not in existing["sections"]:
            existing["sections"].append(section_index)
        existing["original_ids"][section_index] = op.get("id", "")
        # Union of parameter names: steps keep their own section's names, so dropping a
        # variant's names here would orphan its bindings. A parameter some variant lacks
        # is optional.
        new_params = op.get("parameters", {})
        if isinstance(new_params, dict):
            existing["parameters"] = _union_parameters(existing.get("parameters") or {}, new_params)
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

    def section_sequences(self) -> list[dict]:
        """Each section's extracted sequence, steps normalized to inline objects."""
        return self._sequences

    def to_consolidation_context(self) -> dict:
        """Prepare context for the CONSOLIDATE_OPERATIONS agent task.

        The section steps themselves stay here: the agent sees each section's
        operation order and names the sections a sequence draws on, and
        fill_sequence_steps copies those steps in afterwards. Re-emitting every
        step through the agent grows with video length (a 85-section video had
        2,600 steps) and outruns the executor's timeout.
        """
        return {
            "pre_merged_operations": [
                {k: v for k, v in op.items() if k != "original_ids"}
                for op in self._operations.values()
            ],
            "section_operations": [
                {
                    "section_index": seq["section_index"],
                    "ops": [mid for step in seq["steps"]
                            if (mid := self.merged_id(seq["section_index"], step.get("op")))],
                }
                for seq in self._sequences
            ],
            "stats": {
                "unique_ops": len(self._operations),
                "total_sequences": len(self._sequences),
                "total_steps": sum(len(seq["steps"]) for seq in self._sequences),
            },
        }

    # ------------------------------------------------------------------
    # Sequence steps
    # ------------------------------------------------------------------

    def merged_id(self, section_index, local_id) -> str | None:
        """The merged id of the operation a section's step refers to by its local id or name."""
        if not local_id:
            return None
        hit = self._local_ids.get(f"{section_index}:{local_id}")
        if hit:
            return hit
        for op in self._operations.values():  # indexes written before _local_ids
            if op.get("original_ids", {}).get(section_index) == local_id:
                return op["id"]
        wanted = str(local_id).strip().lower()
        for op in self._operations.values():
            if op["name"].strip().lower() == wanted:
                return op["id"]
        return None

    def fill_sequence_steps(self, result: dict) -> dict:
        """Give each consolidated sequence without steps the steps of its from_sections.

        Steps keep the section extraction's bindings and notes verbatim. Their op ids go
        section-local -> merged (this index) -> final, through each final operation's
        merged_from (or its name). Steps of operations the consolidation dropped, such
        as meta-operations, are left out. A section usually covers several topics, so
        when a sequence lists its 'operations' (final ids) only steps of those operations
        are kept; the rest belong to other sequences. Sequences that already have steps
        are kept. Binding keys follow each final operation's 'parameter_renames'
        (pre-merged name -> final name). Mutates *result*; returns counts.
        """
        stats = {"filled": 0, "steps": 0, "dropped": 0, "off_sequence": 0, "renamed_bindings": 0,
                 "uncovered_sections": []}
        if not isinstance(result, dict):
            return stats
        merged_by_name = {op["name"].strip().lower(): op["id"] for op in self._operations.values()}
        merged_ids = {op["id"] for op in self._operations.values()}
        final_by_merged: dict[str, str] = {}
        final_ops = [op for op in result.get("operations") or [] if isinstance(op, dict) and op.get("id")]
        for op in final_ops:
            for src in op.get("merged_from") or []:
                src = str(src)
                mid = src if src in merged_ids else merged_by_name.get(src.strip().lower())
                if mid:
                    final_by_merged.setdefault(mid, op["id"])
        renames = {
            op["id"]: {str(k): str(v) for k, v in op["parameter_renames"].items() if v}
            for op in final_ops if isinstance(op.get("parameter_renames"), dict)
        }
        for op in final_ops:
            mid = merged_by_name.get(str(op.get("name", "")).strip().lower())
            if mid:
                final_by_merged.setdefault(mid, op["id"])

        by_section: dict[int, list[dict]] = {}
        for seq in self._sequences:
            by_section.setdefault(seq["section_index"], []).append(seq)
        covered: set[int] = set()
        for seq in result.get("sequences") or []:
            if not isinstance(seq, dict):
                continue
            sections = []
            for s in seq.get("from_sections") or []:
                try:
                    sections.append(int(s))
                except (TypeError, ValueError):
                    continue
            covered.update(sections)
            if seq.get("steps"):
                continue
            wanted = {str(op) for op in seq.get("operations") or []}
            steps = []
            for s in sections:
                for section_seq in by_section.get(s, []):
                    for step in section_seq["steps"]:
                        final = final_by_merged.get(self.merged_id(s, step.get("op")))
                        if final is None:
                            stats["dropped"] += 1
                            continue
                        if wanted and final not in wanted:
                            stats["off_sequence"] += 1
                            continue
                        bindings = step.get("bindings") or {}
                        op_renames = renames.get(final)
                        if op_renames and isinstance(bindings, dict):
                            stats["renamed_bindings"] += sum(1 for k in bindings if k in op_renames)
                            bindings = {op_renames.get(k, k): v for k, v in bindings.items()}
                        steps.append({
                            "op": final,
                            "bindings": bindings,
                            "note": step.get("note", ""),
                            "section": s,
                        })
            seq["steps"] = steps
            stats["filled"] += 1
            stats["steps"] += len(steps)
        stats["uncovered_sections"] = sorted(set(by_section) - covered)
        return stats

    # ------------------------------------------------------------------
    # Serialization
    # ------------------------------------------------------------------

    def to_dict(self) -> dict:
        return {
            "operations": dict(self._operations),
            "sequences": list(self._sequences),
            "counter": self._counter,
            "local_ids": dict(self._local_ids),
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
        idx._local_ids = dict(data.get("local_ids", {}))
        return idx
