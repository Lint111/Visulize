# Topic Reference Index Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Add a per-job topic index that accumulates during extraction via server-side heuristics and is consolidated by a dedicated agent task, eliminating duplicate techniques in the final output.

**Architecture:** A `TopicIndex` class in `src/visulize/topic_index.py` provides heuristic matching (prefix, containment, exact). The scheduler updates it on every `submit_result`, injects `known_topics` into downstream task contexts, and spawns a `CONSOLIDATE_TOPICS` task after all annotate_section tasks complete (before compile_summary). The export layer uses the consolidated index to map raw techniques to canonical names.

**Tech Stack:** Python 3.11+, pytest, existing Visulize pipeline (storage, scheduler, queue, export)

---

### Task 1: TopicIndex data model and heuristic matching

**Files:**
- Create: `src/visulize/topic_index.py`
- Test: `tests/test_topic_index.py`

**Step 1: Write the failing tests**

Create `tests/test_topic_index.py`:

```python
"""Tests for TopicIndex data model and heuristic matching."""

import json

from visulize.topic_index import TopicIndex


class TestTopicIndexAdd:
    def test_add_new_topic(self):
        idx = TopicIndex()
        idx.add("Color Ramp", task_id="t1", section_index=0)
        assert "color ramp" in idx._entries
        entry = idx._entries["color ramp"]
        assert entry["canonical"] == "Color Ramp"
        assert entry["variants"] == ["Color Ramp"]
        assert entry["sections"] == [0]

    def test_add_exact_duplicate_case_insensitive(self):
        idx = TopicIndex()
        idx.add("Color Ramp", task_id="t1", section_index=0)
        idx.add("color ramp", task_id="t2", section_index=1)
        assert len(idx._entries) == 1
        assert idx._entries["color ramp"]["sections"] == [0, 1]

    def test_add_does_not_duplicate_sections(self):
        idx = TopicIndex()
        idx.add("Color Ramp", task_id="t1", section_index=0)
        idx.add("Color Ramp", task_id="t2", section_index=0)
        assert idx._entries["color ramp"]["sections"] == [0]

    def test_add_stores_variant(self):
        idx = TopicIndex()
        idx.add("Color Ramp", task_id="t1", section_index=0)
        idx.add("color ramp for shading", task_id="t2", section_index=1)
        # Different text → stored as variant (if no heuristic match)
        # But "color ramp for shading" won't prefix-match "Color Ramp" (only 2 shared words)
        # So it creates a new entry
        assert len(idx._entries) == 2


class TestTopicIndexPrefixMatch:
    def test_prefix_match_merges_topics(self):
        idx = TopicIndex()
        idx.add("Distribute Points on Faces for object scattering", task_id="t1", section_index=0)
        idx.add("Distribute Points on Faces for surface scattering", task_id="t2", section_index=2)
        # 5 shared words → merge under shorter canonical
        assert len(idx._entries) == 1
        key = list(idx._entries.keys())[0]
        entry = idx._entries[key]
        assert entry["canonical"] == "Distribute Points on Faces"
        assert len(entry["variants"]) == 2
        assert set(entry["sections"]) == {0, 2}

    def test_short_prefix_does_not_merge(self):
        """Fewer than 4 shared prefix words should NOT merge."""
        idx = TopicIndex()
        idx.add("Mix Color for blending", task_id="t1", section_index=0)
        idx.add("Mix Color for shading", task_id="t2", section_index=1)
        # "Mix Color for" = 3 shared words < threshold of 4
        assert len(idx._entries) == 2


class TestTopicIndexContainment:
    def test_containment_merges_shorter_canonical(self):
        idx = TopicIndex()
        idx.add("Data Transfer modifier", task_id="t1", section_index=0)
        idx.add("Data Transfer modifier for vertex normal baking", task_id="t2", section_index=1)
        # "Data Transfer modifier" is a substring → merge under shorter
        assert len(idx._entries) == 1
        entry = list(idx._entries.values())[0]
        assert entry["canonical"] == "Data Transfer modifier"
        assert len(entry["variants"]) == 2

    def test_containment_min_length(self):
        """Very short substrings (< 3 words) should not trigger containment."""
        idx = TopicIndex()
        idx.add("Set Position", task_id="t1", section_index=0)
        idx.add("Set Position node limited to Z-axis via Combine XYZ", task_id="t2", section_index=1)
        # "Set Position" = 2 words, below containment threshold of 3
        assert len(idx._entries) == 2


class TestTopicIndexSerialization:
    def test_round_trip(self):
        idx = TopicIndex()
        idx.add("Color Ramp", task_id="t1", section_index=0)
        idx.add("Distribute Points on Faces for scattering", task_id="t2", section_index=1)

        data = idx.to_dict()
        restored = TopicIndex.from_dict(data)
        assert len(restored._entries) == len(idx._entries)
        assert restored.to_dict() == data

    def test_to_compact_list(self):
        idx = TopicIndex()
        idx.add("Color Ramp", task_id="t1", section_index=0)
        idx.add("Color Ramp", task_id="t2", section_index=2)
        compact = idx.to_compact_list()
        assert len(compact) == 1
        assert compact[0]["name"] == "Color Ramp"
        assert compact[0]["seen_in"] == 2


class TestTopicIndexExtractFromResult:
    def test_extract_analyze_frames(self):
        idx = TopicIndex()
        result = {
            "analysis": {
                "techniques_observed": ["Color Ramp", "Noise Texture"]
            }
        }
        idx.extract_and_add(result, task_id="t1", section_index=0)
        assert len(idx._entries) == 2

    def test_extract_annotate_section(self):
        idx = TopicIndex()
        result = {
            "key_techniques": ["Distribute Points on Faces", "Instance on Points"]
        }
        idx.extract_and_add(result, task_id="t1", section_index=0)
        assert len(idx._entries) == 2

    def test_extract_handles_empty(self):
        idx = TopicIndex()
        idx.extract_and_add({}, task_id="t1", section_index=0)
        assert len(idx._entries) == 0
```

**Step 2: Run tests to verify they fail**

Run: `cd /home/liory/Github/Visulize && uv run pytest tests/test_topic_index.py -v`
Expected: FAIL (ImportError — module doesn't exist yet)

**Step 3: Write minimal implementation**

Create `src/visulize/topic_index.py`:

```python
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


# Minimum shared prefix words to trigger a merge
_PREFIX_THRESHOLD = 4
# Minimum word count for a canonical name to trigger containment matching
_CONTAINMENT_MIN_WORDS = 3


class TopicIndex:
    """Per-job topic dictionary mapping normalized keys to canonical entries.

    Each entry tracks:
    - canonical: shortest/cleanest form of the topic name
    - variants: all raw technique strings that matched
    - sections: section indices that reference this topic
    - first_seen: {task_id, section_index} of first occurrence
    - category: set by consolidation agent (initially null)
    """

    def __init__(self):
        self._entries: dict[str, dict] = {}
        self._counter: int = 0

    def add(self, technique: str, *, task_id: str, section_index: int) -> str | None:
        """Add a technique string. Returns the canonical name it was merged into, or None."""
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
            # Shorten canonical to just the shared prefix
            existing_tokens = _tokenize(entry["canonical"])
            prefix_words = existing_tokens[:best_prefix_len]
            new_canonical = " ".join(w.title() if w[0].isupper() else w for w in prefix_words)
            # Reconstruct canonical preserving original casing from the existing canonical
            orig_words = entry["canonical"].split()
            new_canonical = " ".join(orig_words[:best_prefix_len])

            if technique not in entry["variants"]:
                entry["variants"].append(technique)
            if section_index not in entry["sections"]:
                entry["sections"].append(section_index)

            # Update canonical if it got shorter
            if len(new_canonical) < len(entry["canonical"]):
                old_key = best_prefix_key
                new_key = new_canonical.strip().lower()
                entry["canonical"] = new_canonical
                if new_key != old_key:
                    self._entries[new_key] = entry
                    del self._entries[old_key]

            return entry["canonical"]

        # 3. Containment match (existing canonical is substring or vice versa)
        for key, entry in list(self._entries.items()):
            canonical_lower = entry["canonical"].strip().lower()
            canonical_words = len(canonical_lower.split())

            # Check if existing canonical is contained in new technique
            if canonical_words >= _CONTAINMENT_MIN_WORDS and canonical_lower in normalized:
                if technique not in entry["variants"]:
                    entry["variants"].append(technique)
                if section_index not in entry["sections"]:
                    entry["sections"].append(section_index)
                return entry["canonical"]

            # Check if new technique is contained in existing canonical
            if len(tokens) >= _CONTAINMENT_MIN_WORDS and normalized in canonical_lower:
                # New technique is shorter — promote it as canonical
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
        """Extract technique strings from a task result and add them to the index.

        Handles both analyze_frames results (techniques_observed inside analysis)
        and annotate_section results (key_techniques at top level).
        """
        techniques: list[str] = []

        # analyze_frames: {"analysis": {"techniques_observed": [...]}}
        analysis = result.get("analysis", {})
        if isinstance(analysis, dict):
            inner = analysis.get("analysis", analysis)  # unwrap double nesting
            if isinstance(inner, dict):
                techniques.extend(inner.get("techniques_observed", []))

        # annotate_section: {"key_techniques": [...]}
        techniques.extend(result.get("key_techniques", []))

        # summarize_transcript: no techniques
        # compile_summary: no techniques

        for t in techniques:
            if isinstance(t, str) and t.strip():
                self.add(t.strip(), task_id=task_id, section_index=section_index)

    def to_compact_list(self) -> list[dict]:
        """Return a compact list for injection into task context."""
        return [
            {"name": entry["canonical"], "seen_in": len(entry["sections"])}
            for entry in self._entries.values()
        ]

    def to_dict(self) -> dict:
        """Serialize the full index for storage."""
        return {
            "entries": dict(self._entries),
            "counter": self._counter,
        }

    @classmethod
    def from_dict(cls, data: dict) -> TopicIndex:
        """Deserialize from stored dict."""
        idx = cls()
        idx._entries = dict(data.get("entries", {}))
        idx._counter = data.get("counter", 0)
        return idx
```

**Step 4: Run tests to verify they pass**

Run: `cd /home/liory/Github/Visulize && uv run pytest tests/test_topic_index.py -v`
Expected: All 14 tests PASS

**Step 5: Commit**

```bash
cd /home/liory/Github/Visulize
git add src/visulize/topic_index.py tests/test_topic_index.py
git commit -m "feat: add TopicIndex data model with heuristic matching"
```

---

### Task 2: Storage layer — save/load topic index

**Files:**
- Modify: `src/visulize/storage.py:160-175` (add save_topic_index/load_topic_index methods)
- Test: `tests/test_storage.py` (add topic index tests — create if doesn't exist)

**Step 1: Write the failing test**

Add to existing test file or create `tests/test_storage.py`:

```python
"""Tests for topic index storage."""

from visulize.storage import Storage
from visulize.work.models import Job
from visulize.topic_index import TopicIndex


class TestTopicIndexStorage:
    def test_save_and_load(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)

        idx = TopicIndex()
        idx.add("Color Ramp", task_id="t1", section_index=0)
        idx.add("Noise Texture", task_id="t2", section_index=1)
        store.save_topic_index(job.id, idx)

        loaded = store.load_topic_index(job.id)
        assert loaded is not None
        assert len(loaded._entries) == 2
        assert loaded.to_dict() == idx.to_dict()

    def test_load_returns_none_when_missing(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        assert store.load_topic_index(job.id) is None

    def test_load_returns_empty_on_new_job(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        result = store.load_topic_index("nonexistent")
        assert result is None
```

**Step 2: Run test to verify it fails**

Run: `cd /home/liory/Github/Visulize && uv run pytest tests/test_storage.py -v`
Expected: FAIL (AttributeError — save_topic_index not defined)

**Step 3: Write minimal implementation**

Add to `src/visulize/storage.py` after the `load_transcript` method (around line 175):

```python
    # --- Topic Index ---

    def save_topic_index(self, job_id: str, index: "TopicIndex") -> None:
        from visulize.topic_index import TopicIndex
        job_dir = self.get_job_dir(job_id)
        (job_dir / "topic_index.json").write_text(
            json.dumps(index.to_dict(), indent=2)
        )

    def load_topic_index(self, job_id: str) -> "TopicIndex | None":
        from visulize.topic_index import TopicIndex
        resolved = self._resolve_job_dir(job_id)
        if resolved is None:
            return None
        path = resolved / "topic_index.json"
        if not path.exists():
            return None
        return TopicIndex.from_dict(json.loads(path.read_text()))
```

**Step 4: Run tests to verify they pass**

Run: `cd /home/liory/Github/Visulize && uv run pytest tests/test_storage.py -v`
Expected: All 3 tests PASS

**Step 5: Run full suite**

Run: `cd /home/liory/Github/Visulize && uv run pytest tests/ -q`
Expected: All 172+ tests PASS (no regressions)

**Step 6: Commit**

```bash
cd /home/liory/Github/Visulize
git add src/visulize/storage.py tests/test_storage.py
git commit -m "feat(storage): add save/load for per-job topic index"
```

---

### Task 3: Add CONSOLIDATE_TOPICS task type and schema

**Files:**
- Modify: `src/visulize/work/models.py:30` (add CONSOLIDATE_TOPICS to TaskType enum)
- Modify: `src/visulize/work/schemas.py:196-210` (add CONSOLIDATE_TOPICS schema)
- Test: `tests/test_scheduler.py` (add schema test)

**Step 1: Write the failing test**

Add to `tests/test_scheduler.py` inside `TestScheduler`:

```python
    def test_consolidate_topics_schema_exists(self, tmp_path):
        from visulize.work.schemas import get_schema
        schema = get_schema("consolidate_topics")
        assert schema is not None
        assert "_prompt" in schema
        assert "auto_matched_index" in schema
```

**Step 2: Run test to verify it fails**

Run: `cd /home/liory/Github/Visulize && uv run pytest tests/test_scheduler.py::TestScheduler::test_consolidate_topics_schema_exists -v`
Expected: FAIL (schema returns None)

**Step 3: Write minimal implementation**

In `src/visulize/work/models.py`, add after line 29 (before `COMPILE_DOCUMENTS`):

```python
    CONSOLIDATE_TOPICS = "consolidate_topics"
```

In `src/visulize/work/schemas.py`, add before the `COMPILE_DOCUMENTS` entry (before line 197):

```python
    TaskType.CONSOLIDATE_TOPICS: {
        "_description": "Consolidate the auto-matched topic index — merge semantically identical topics the heuristics missed.",
        "_prompt": (
            "Review the auto-matched topic index. For each entry, decide if it should be "
            "merged with another topic (semantically identical but different wording). "
            "Assign a category to each: 'node' (specific tool/node name), 'modifier' "
            "(processing step), 'technique' (method/approach), 'workflow' (multi-step process), "
            "'principle' (abstract concept). Return the consolidated index."
        ),
        "auto_matched_index": "dict — the heuristic-matched topic index entries",
        "unmatched_techniques": ["technique strings that created brand-new topics"],
        "all_sections": [
            {
                "section_index": 0,
                "section_title": "Title for context",
                "techniques": ["technique list for context"],
            }
        ],
        "consolidated_index": {
            "<canonical_name>": {
                "category": "node|modifier|technique|workflow|principle",
                "variants": ["variant 1", "variant 2"],
                "sections": [0, 1],
                "merged_from": [],
            }
        },
        "merge_log": [
            {"merged": ["topic_a", "topic_b"], "into": "canonical", "reason": "semantically identical"}
        ],
    },
```

**Step 4: Run tests to verify they pass**

Run: `cd /home/liory/Github/Visulize && uv run pytest tests/test_scheduler.py::TestScheduler::test_consolidate_topics_schema_exists -v`
Expected: PASS

**Step 5: Run full suite**

Run: `cd /home/liory/Github/Visulize && uv run pytest tests/ -q`
Expected: All tests PASS

**Step 6: Commit**

```bash
cd /home/liory/Github/Visulize
git add src/visulize/work/models.py src/visulize/work/schemas.py
git commit -m "feat: add CONSOLIDATE_TOPICS task type and result schema"
```

---

### Task 4: Scheduler — update topic index on submit_result

**Files:**
- Modify: `src/visulize/work/scheduler.py:133-156` (add `_update_topic_index` call in `evaluate`)
- Test: `tests/test_scheduler.py` (add index update test)

**Step 1: Write the failing test**

Add to `tests/test_scheduler.py`:

```python
class TestTopicIndexIntegration:
    def _setup(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        scheduler = Scheduler(queue, store)
        return store, job, queue, scheduler

    def test_submit_analyze_updates_topic_index(self, tmp_path):
        """Submitting an analyze_frames result should update the topic index."""
        store, job, queue, scheduler = self._setup(tmp_path)
        t = queue.create_task(
            job.id, TaskType.ANALYZE_FRAMES,
            section_index=0,
            context={"frame_paths": [], "transcript": "hi", "section_index": 0, "timestamp_range": [0, 5]},
        )
        queue.claim(t.id, job.id)
        queue.submit_result(t.id, job.id, result={
            "analysis": {"techniques_observed": ["Color Ramp", "Noise Texture"]}
        })
        scheduler.evaluate(job.id, t)

        idx = store.load_topic_index(job.id)
        assert idx is not None
        assert len(idx._entries) == 2

    def test_submit_annotate_updates_topic_index(self, tmp_path):
        """Submitting an annotate_section result should update the topic index."""
        store, job, queue, scheduler = self._setup(tmp_path)
        # Need analyze + summarize completed first
        t_a = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, section_index=0, context={
            "frame_paths": [], "transcript": "hi", "section_index": 0, "timestamp_range": [0, 5],
        })
        t_s = queue.create_task(job.id, TaskType.SUMMARIZE_TRANSCRIPT, section_index=0, context={
            "transcript": "hi", "section_index": 0, "timestamp_range": [0, 5],
        })
        queue.claim(t_a.id, job.id)
        queue.submit_result(t_a.id, job.id, result={"analysis": {"techniques_observed": ["Color Ramp"]}})
        scheduler.evaluate(job.id, t_a)
        queue.claim(t_s.id, job.id)
        queue.submit_result(t_s.id, job.id, result={"summary": "things"})
        scheduler.evaluate(job.id, t_s)

        # Now complete the annotate_section
        tasks = store.load_tasks(job.id)
        annotate = next(t for t in tasks if t.type == TaskType.ANNOTATE_SECTION)
        queue.claim(annotate.id, job.id)
        queue.submit_result(annotate.id, job.id, result={
            "key_techniques": ["Color Ramp for shading", "Data Transfer modifier"]
        })
        scheduler.evaluate(job.id, annotate)

        idx = store.load_topic_index(job.id)
        assert idx is not None
        # "Color Ramp" from analyze + "Color Ramp for shading" + "Data Transfer modifier" from annotate
        # "Color Ramp" and "Color Ramp for shading" share only 2 prefix words, so they stay separate
        assert len(idx._entries) == 3

    def test_topic_index_accumulates_across_sections(self, tmp_path):
        """Topic index should accumulate techniques from multiple sections."""
        store, job, queue, scheduler = self._setup(tmp_path)

        for si in [0, 1]:
            t = queue.create_task(
                job.id, TaskType.ANALYZE_FRAMES, section_index=si,
                context={"frame_paths": [], "transcript": "hi", "section_index": si, "timestamp_range": [si*5, (si+1)*5]},
            )
            queue.claim(t.id, job.id)
            queue.submit_result(t.id, job.id, result={
                "analysis": {"techniques_observed": ["Distribute Points on Faces for scattering"]}
            })
            scheduler.evaluate(job.id, t)

        idx = store.load_topic_index(job.id)
        # Same technique from both sections → 1 entry with 2 sections
        assert len(idx._entries) == 1
        entry = list(idx._entries.values())[0]
        assert set(entry["sections"]) == {0, 1}
```

**Step 2: Run tests to verify they fail**

Run: `cd /home/liory/Github/Visulize && uv run pytest tests/test_scheduler.py::TestTopicIndexIntegration -v`
Expected: FAIL (no topic index saved)

**Step 3: Write minimal implementation**

In `src/visulize/work/scheduler.py`, add import at top:

```python
from visulize.topic_index import TopicIndex
```

Add a new method to the `Scheduler` class (after `__init__`):

```python
    def _update_topic_index(self, job_id: str, completed_task: Task) -> None:
        """Update the per-job topic index with techniques from the completed task."""
        if completed_task.type not in (
            TaskType.ANALYZE_FRAMES,
            TaskType.SUMMARIZE_TRANSCRIPT,
            TaskType.ANNOTATE_SECTION,
        ):
            return

        result = completed_task.result
        if not result:
            return

        idx = self._storage.load_topic_index(job_id) or TopicIndex()
        idx.extract_and_add(
            result,
            task_id=completed_task.id,
            section_index=completed_task.section_index or 0,
        )
        self._storage.save_topic_index(job_id, idx)
```

In the `evaluate` method, add `_update_topic_index` call at the start (after getting `fresh`):

```python
    def evaluate(self, job_id: str, completed_task: Task) -> list[Task]:
        """Check if completing this task unblocks new downstream tasks."""
        tasks = self._storage.load_tasks(job_id)
        fresh = next((t for t in tasks if t.id == completed_task.id), completed_task)
        spawned = []

        # Update topic index with techniques from this task
        self._update_topic_index(job_id, fresh)

        if fresh.type == TaskType.REFINE_SCENES:
        # ... rest unchanged
```

**Step 4: Run tests to verify they pass**

Run: `cd /home/liory/Github/Visulize && uv run pytest tests/test_scheduler.py::TestTopicIndexIntegration -v`
Expected: All 3 tests PASS

**Step 5: Run full suite**

Run: `cd /home/liory/Github/Visulize && uv run pytest tests/ -q`
Expected: All tests PASS

**Step 6: Commit**

```bash
cd /home/liory/Github/Visulize
git add src/visulize/work/scheduler.py
git commit -m "feat(scheduler): update topic index on submit_result"
```

---

### Task 5: Scheduler — inject known_topics into downstream task context

**Files:**
- Modify: `src/visulize/work/scheduler.py:158-203` (inject known_topics in `_try_spawn_annotate`)
- Modify: `src/visulize/work/scheduler.py:205-240` (inject in `_try_spawn_compile`)
- Test: `tests/test_scheduler.py` (verify known_topics in context)

**Step 1: Write the failing test**

Add to `TestTopicIndexIntegration`:

```python
    def test_annotate_context_includes_known_topics(self, tmp_path):
        """annotate_section task context should include known_topics from the index."""
        store, job, queue, scheduler = self._setup(tmp_path)
        t_a = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, section_index=0, context={
            "frame_paths": [], "transcript": "hi", "section_index": 0, "timestamp_range": [0, 5],
        })
        t_s = queue.create_task(job.id, TaskType.SUMMARIZE_TRANSCRIPT, section_index=0, context={
            "transcript": "hi", "section_index": 0, "timestamp_range": [0, 5],
        })

        queue.claim(t_a.id, job.id)
        queue.submit_result(t_a.id, job.id, result={
            "analysis": {"techniques_observed": ["Color Ramp", "Noise Texture"]}
        })
        scheduler.evaluate(job.id, t_a)

        queue.claim(t_s.id, job.id)
        queue.submit_result(t_s.id, job.id, result={"summary": "things"})
        new = scheduler.evaluate(job.id, t_s)

        assert len(new) == 1
        assert new[0].type == TaskType.ANNOTATE_SECTION
        assert "known_topics" in new[0].context
        assert len(new[0].context["known_topics"]) == 2
```

**Step 2: Run test to verify it fails**

Run: `cd /home/liory/Github/Visulize && uv run pytest tests/test_scheduler.py::TestTopicIndexIntegration::test_annotate_context_includes_known_topics -v`
Expected: FAIL (known_topics not in context)

**Step 3: Write minimal implementation**

In `_try_spawn_annotate`, before the `task = self._queue.create_task(...)` call, add:

```python
            # Inject known topics from the accumulated index
            topic_idx = self._storage.load_topic_index(job_id)
            known_topics = topic_idx.to_compact_list() if topic_idx else []
```

Then add `"known_topics": known_topics` to the context dict:

```python
            task = self._queue.create_task(
                job_id, TaskType.ANNOTATE_SECTION,
                section_index=section_index,
                depends_on=dep_ids,
                context={
                    "frame_paths": frame_paths,
                    "analysis": analyze_result,
                    "summary": summarize_result,
                    "section_index": section_index,
                    "known_topics": known_topics,
                },
            )
```

Similarly in `_try_spawn_compile`, before creating the compile_summary task, add:

```python
            topic_idx = self._storage.load_topic_index(job_id)
            known_topics = topic_idx.to_compact_list() if topic_idx else []
```

And add `"known_topics": known_topics` to the compile_summary context.

**Step 4: Run tests to verify they pass**

Run: `cd /home/liory/Github/Visulize && uv run pytest tests/test_scheduler.py::TestTopicIndexIntegration -v`
Expected: All 4 tests PASS

**Step 5: Run full suite**

Run: `cd /home/liory/Github/Visulize && uv run pytest tests/ -q`
Expected: All tests PASS

**Step 6: Commit**

```bash
cd /home/liory/Github/Visulize
git add src/visulize/work/scheduler.py
git commit -m "feat(scheduler): inject known_topics into annotate and compile contexts"
```

---

### Task 6: Scheduler — spawn CONSOLIDATE_TOPICS after all annotate_section complete

**Files:**
- Modify: `src/visulize/work/scheduler.py:205-240` (modify `_try_spawn_compile` to spawn consolidate_topics first)
- Modify: `src/visulize/work/scheduler.py:133-156` (add CONSOLIDATE_TOPICS handler in `evaluate`)
- Test: `tests/test_scheduler.py` (verify consolidation spawns before compile_summary)

**Step 1: Write the failing test**

Add to `TestTopicIndexIntegration`:

```python
    def test_consolidate_topics_spawns_before_compile_summary(self, tmp_path):
        """After all annotate_sections complete, CONSOLIDATE_TOPICS should spawn before COMPILE_SUMMARY."""
        store, job, queue, scheduler = self._setup(tmp_path)
        sections = [{"index": 0, "frame_paths": ["/f.png"], "transcript": "hi", "timestamp_range": [0, 5]}]
        scheduler.spawn_initial_tasks(job.id, sections)

        # Drive through analyze + summarize + annotate
        for _ in range(10):
            tasks = store.load_tasks(job.id)
            pending = [t for t in tasks if t.status in (TaskStatus.PENDING, TaskStatus.CLAIMED)
                       and t.type not in (TaskType.CONSOLIDATE_TOPICS, TaskType.COMPILE_SUMMARY)]
            if not pending:
                break
            for t in pending:
                if t.status == TaskStatus.PENDING:
                    queue.claim(t.id, job.id)
                queue.submit_result(t.id, job.id, result={
                    "analysis": {"techniques_observed": ["Tech A"]},
                    "key_techniques": ["Tech B"],
                    "data": "x",
                })
                scheduler.evaluate(job.id, t)

        tasks = store.load_tasks(job.id)
        assert any(t.type == TaskType.CONSOLIDATE_TOPICS for t in tasks), \
            "CONSOLIDATE_TOPICS should spawn after all annotate_sections complete"
        assert not any(t.type == TaskType.COMPILE_SUMMARY for t in tasks), \
            "COMPILE_SUMMARY should NOT spawn yet — consolidate_topics must complete first"

    def test_compile_summary_spawns_after_consolidation(self, tmp_path):
        """COMPILE_SUMMARY should spawn only after CONSOLIDATE_TOPICS completes."""
        store, job, queue, scheduler = self._setup(tmp_path)
        sections = [{"index": 0, "frame_paths": ["/f.png"], "transcript": "hi", "timestamp_range": [0, 5]}]
        scheduler.spawn_initial_tasks(job.id, sections)

        # Drive through analyze + summarize + annotate
        for _ in range(10):
            tasks = store.load_tasks(job.id)
            pending = [t for t in tasks if t.status in (TaskStatus.PENDING, TaskStatus.CLAIMED)
                       and t.type not in (TaskType.CONSOLIDATE_TOPICS, TaskType.COMPILE_SUMMARY)]
            if not pending:
                break
            for t in pending:
                if t.status == TaskStatus.PENDING:
                    queue.claim(t.id, job.id)
                queue.submit_result(t.id, job.id, result={"data": "x"})
                scheduler.evaluate(job.id, t)

        # Now complete consolidate_topics
        tasks = store.load_tasks(job.id)
        ct = next(t for t in tasks if t.type == TaskType.CONSOLIDATE_TOPICS)
        queue.claim(ct.id, job.id)
        queue.submit_result(ct.id, job.id, result={
            "consolidated_index": {"tech a": {"category": "technique", "variants": ["Tech A"], "sections": [0], "merged_from": []}},
            "merge_log": [],
        })
        new = scheduler.evaluate(job.id, ct)

        assert any(t.type == TaskType.COMPILE_SUMMARY for t in new), \
            "COMPILE_SUMMARY should spawn after CONSOLIDATE_TOPICS completes"
```

**Step 2: Run tests to verify they fail**

Run: `cd /home/liory/Github/Visulize && uv run pytest tests/test_scheduler.py::TestTopicIndexIntegration::test_consolidate_topics_spawns_before_compile_summary -v`
Expected: FAIL

**Step 3: Write minimal implementation**

Modify `_try_spawn_compile` in scheduler.py. Replace the current logic that directly spawns `COMPILE_SUMMARY` with logic that spawns `CONSOLIDATE_TOPICS` first:

```python
    def _try_spawn_compile(self, job_id: str, tasks: list[Task]) -> list[Task]:
        """Spawn consolidate_topics (then compile_summary) if ALL annotate_section tasks are done."""
        refine_tasks = [t for t in tasks if t.type == TaskType.REFINE_SCENES]
        if refine_tasks and not all(t.status == TaskStatus.COMPLETED for t in refine_tasks):
            return []

        annotate_tasks = [t for t in tasks if t.type == TaskType.ANNOTATE_SECTION]
        if not annotate_tasks:
            return []
        all_done = all(t.status == TaskStatus.COMPLETED for t in annotate_tasks)

        # If consolidation hasn't been spawned yet, spawn it first
        already_consolidating = any(t.type == TaskType.CONSOLIDATE_TOPICS for t in tasks)
        already_compiling = any(t.type == TaskType.COMPILE_SUMMARY for t in tasks)

        if all_done and not already_consolidating and not already_compiling:
            # Update manifest with enriched section data
            sections_data = self._build_sections_data(annotate_tasks)
            self._storage.update_manifest_sections(job_id, sections_data)

            # Build consolidation context from the topic index
            topic_idx = self._storage.load_topic_index(job_id) or TopicIndex()
            section_summaries = []
            for at in sorted(annotate_tasks, key=lambda t: t.section_index or 0):
                ann = at.result or {}
                section_summaries.append({
                    "section_index": at.section_index,
                    "section_title": ann.get("section_title", f"Section {at.section_index}"),
                    "techniques": ann.get("key_techniques", []),
                })

            dep_ids = [t.id for t in annotate_tasks]
            task = self._queue.create_task(
                job_id, TaskType.CONSOLIDATE_TOPICS,
                depends_on=dep_ids,
                context={
                    "auto_matched_index": topic_idx.to_dict(),
                    "all_sections": section_summaries,
                },
            )
            return [task]

        return []
```

Add a `_build_sections_data` helper (extracted from the old `_try_spawn_compile`):

```python
    def _build_sections_data(self, annotate_tasks: list[Task]) -> list[dict]:
        """Build sections data from completed annotate tasks."""
        sections_data = []
        for at in sorted(annotate_tasks, key=lambda t: t.section_index or 0):
            sections_data.append({
                "section_index": at.section_index,
                "keyframe_paths": at.context.get("frame_paths", []),
                "analysis": at.context.get("analysis"),
                "summary": at.context.get("summary"),
                "annotations": at.result,
            })
        return sections_data
```

Add a new method `_try_spawn_compile_from_consolidation` that spawns compile_summary after consolidation:

```python
    def _try_spawn_compile_from_consolidation(self, job_id: str, tasks: list[Task]) -> list[Task]:
        """Spawn compile_summary after consolidate_topics completes."""
        already_exists = any(t.type == TaskType.COMPILE_SUMMARY for t in tasks)
        if already_exists:
            return []

        ct_task = next(
            (t for t in tasks if t.type == TaskType.CONSOLIDATE_TOPICS and t.status == TaskStatus.COMPLETED),
            None,
        )
        if not ct_task:
            return []

        # Save the consolidated index back to storage
        ct_result = ct_task.result or {}
        consolidated = ct_result.get("consolidated_index", {})
        if consolidated:
            idx = TopicIndex()
            # Rebuild index from consolidated result
            for canonical, entry in consolidated.items():
                for variant in entry.get("variants", [canonical]):
                    idx.add(variant, task_id=ct_task.id, section_index=0)
                # Set category
                if canonical.lower() in idx._entries:
                    idx._entries[canonical.lower()]["category"] = entry.get("category")
            self._storage.save_topic_index(job_id, idx)

        annotate_tasks = [t for t in tasks if t.type == TaskType.ANNOTATE_SECTION and t.status == TaskStatus.COMPLETED]
        sections_data = self._build_sections_data(annotate_tasks)

        # Inject consolidated topics into compile_summary context
        topic_idx = self._storage.load_topic_index(job_id)
        known_topics = topic_idx.to_compact_list() if topic_idx else []

        dep_ids = [ct_task.id]
        task = self._queue.create_task(
            job_id, TaskType.COMPILE_SUMMARY,
            depends_on=dep_ids,
            context={
                "sections": sections_data,
                "known_topics": known_topics,
            },
        )
        return [task]
```

In `evaluate`, add CONSOLIDATE_TOPICS handler:

```python
        elif fresh.type == TaskType.CONSOLIDATE_TOPICS:
            spawned.extend(self._try_spawn_compile_from_consolidation(job_id, tasks))
```

**Step 4: Run tests to verify they pass**

Run: `cd /home/liory/Github/Visulize && uv run pytest tests/test_scheduler.py::TestTopicIndexIntegration -v`
Expected: All 6 tests PASS

**Step 5: Run full suite and check for regressions**

Run: `cd /home/liory/Github/Visulize && uv run pytest tests/ -q`
Expected: All tests PASS. Some existing scheduler tests may need minor adjustments since `_try_spawn_compile` now spawns CONSOLIDATE_TOPICS instead of COMPILE_SUMMARY directly. If `test_completing_all_annotate_spawns_compile` fails, update it to expect CONSOLIDATE_TOPICS first, then drive it to completion to get COMPILE_SUMMARY.

**Step 6: Commit**

```bash
cd /home/liory/Github/Visulize
git add src/visulize/work/scheduler.py tests/test_scheduler.py
git commit -m "feat(scheduler): spawn consolidate_topics between annotate and compile"
```

---

### Task 7: Export — _merge_techniques uses consolidated index

**Files:**
- Modify: `src/visulize/export/documents.py:394-414` (use topic index for canonical names)
- Modify: `src/visulize/export/documents.py:472-666` (add Key Topics section to knowledge.md)
- Test: `tests/test_documents.py` (add topic-aware merge test)

**Step 1: Write the failing test**

Add to `tests/test_documents.py`:

```python
class TestTopicIndexExport:
    def test_merge_techniques_uses_topic_index(self):
        """_merge_techniques should use topic index to canonicalize technique names."""
        from visulize.topic_index import TopicIndex
        idx = TopicIndex()
        idx.add("Distribute Points on Faces for object scattering", task_id="t1", section_index=0)
        idx.add("Distribute Points on Faces for surface scattering", task_id="t2", section_index=1)

        section = {
            "analysis": {
                "techniques_observed": ["Distribute Points on Faces for object scattering"]
            },
            "annotations": {
                "key_techniques": ["Distribute Points on Faces for surface scattering", "Color Ramp"]
            },
        }

        result = _merge_techniques(section, topic_index=idx)
        # Both "Distribute Points on Faces" variants should merge to one canonical entry
        canonicals = [t for t in result if t.startswith("Distribute")]
        assert len(canonicals) == 1
        assert canonicals[0] == "Distribute Points on Faces"
        # Color Ramp should still appear
        assert "Color Ramp" in result

    def test_knowledge_doc_includes_key_topics_section(self, tmp_path):
        """knowledge.md should include a Key Topics table when topic index is provided."""
        from visulize.topic_index import TopicIndex
        idx = TopicIndex()
        idx.add("Color Ramp", task_id="t1", section_index=0)
        entry = list(idx._entries.values())[0]
        entry["category"] = "node"

        ctx = _make_rich_context()
        ctx["topic_index"] = idx.to_dict()

        path = compile_knowledge_doc(ctx, tmp_path / "output")
        text = path.read_text()
        assert "## Key Topics" in text
        assert "Color Ramp" in text
        assert "node" in text
```

**Step 2: Run tests to verify they fail**

Run: `cd /home/liory/Github/Visulize && uv run pytest tests/test_documents.py::TestTopicIndexExport -v`
Expected: FAIL

**Step 3: Write minimal implementation**

Modify `_merge_techniques` to accept an optional `topic_index` parameter:

```python
def _merge_techniques(section: dict, topic_index: "TopicIndex | None" = None) -> list[str]:
    """Merge techniques_observed and key_techniques into one deduplicated list.

    When a topic_index is provided, raw technique strings are mapped to their
    canonical names before deduplication.
    """
    seen: set[str] = set()
    merged: list[str] = []

    def _canonicalize(t: str) -> str:
        if topic_index is None:
            return t
        normalized = t.strip().lower()
        for entry in topic_index._entries.values():
            for v in entry["variants"]:
                if v.strip().lower() == normalized:
                    return entry["canonical"]
        return t

    analysis = _unwrap_analysis(section)
    for t in analysis.get("techniques_observed", []):
        canonical = _canonicalize(t)
        key = canonical.strip().lower()
        if key not in seen:
            seen.add(key)
            merged.append(canonical)

    ann = section.get("annotations", {})
    if isinstance(ann, dict):
        for t in ann.get("key_techniques", []):
            canonical = _canonicalize(t)
            key = canonical.strip().lower()
            if key not in seen:
                seen.add(key)
                merged.append(canonical)

    return merged
```

In `compile_knowledge_doc`, load topic index from context and pass to `_merge_techniques`. Also add Key Topics section:

After the Overview section (~line 521) and before Core Principles, add:

```python
    # -- Key Topics (from consolidated topic index) --------------------------
    topic_index_data = context.get("topic_index", {})
    topic_index = None
    if topic_index_data:
        from visulize.topic_index import TopicIndex
        topic_index = TopicIndex.from_dict(topic_index_data)

        categorized = [
            (entry["canonical"], entry.get("category", ""), entry["sections"])
            for entry in topic_index._entries.values()
        ]
        if categorized:
            lines.append("## Key Topics")
            lines.append("")
            lines.append("| Topic | Category | Sections |")
            lines.append("|-------|----------|----------|")
            for name, cat, secs in sorted(categorized, key=lambda x: x[0].lower()):
                sec_str = ", ".join(str(s) for s in sorted(secs))
                lines.append(f"| {name} | {cat or '-'} | {sec_str} |")
            lines.append("")
```

Then in the section rendering loop, change `_merge_techniques(section)` to `_merge_techniques(section, topic_index=topic_index)`.

**Step 4: Run tests to verify they pass**

Run: `cd /home/liory/Github/Visulize && uv run pytest tests/test_documents.py::TestTopicIndexExport -v`
Expected: All 2 tests PASS

**Step 5: Run full suite**

Run: `cd /home/liory/Github/Visulize && uv run pytest tests/ -q`
Expected: All tests PASS

**Step 6: Commit**

```bash
cd /home/liory/Github/Visulize
git add src/visulize/export/documents.py tests/test_documents.py
git commit -m "feat(export): use topic index for canonical technique names and Key Topics section"
```

---

### Task 8: Wire topic index into export_artifacts

**Files:**
- Modify: `src/visulize/server.py:201-256` (load topic index and inject into export context)
- Test: `tests/test_server.py` (add export with topic index test)

**Step 1: Write the failing test**

Add to `tests/test_server.py`:

```python
    def test_export_includes_topic_index(self, tmp_path):
        """export_artifacts should load topic index and include it in the export context."""
        store = self._setup(tmp_path)
        job = Job.create(source="test.mp4")
        store.save_job(job)
        sections = [Section(index=0, start=0.0, end=10.0, transcript="hi", keyframe_paths=[])]
        store.save_manifest(job.id, sections, {"title": "Test", "url": ""})

        # Save a topic index
        from visulize.topic_index import TopicIndex
        idx = TopicIndex()
        idx.add("Color Ramp", task_id="t1", section_index=0)
        store.save_topic_index(job.id, idx)

        queue = WorkQueue(store)
        t = queue.create_task(
            job.id, TaskType.COMPILE_DOCUMENTS,
            context={
                "video_meta": {"title": "Test", "url": ""},
                "summary": {"compiled_summary": "Summary text"},
                "abstract": {},
                "skill": {},
                "sections": [],
            },
        )
        queue.claim(t.id, job.id)
        queue.submit_result(t.id, job.id, result={"status": "complete"})

        result = _handle_export_artifacts(job.id, store)
        knowledge_text = Path(result["files"]["summary"]).read_text()
        assert "Key Topics" in knowledge_text
        assert "Color Ramp" in knowledge_text
```

**Step 2: Run test to verify it fails**

Run: `cd /home/liory/Github/Visulize && uv run pytest tests/test_server.py::TestServerHandlers::test_export_includes_topic_index -v`
Expected: FAIL

**Step 3: Write minimal implementation**

In `_handle_export_artifacts`, after building `ctx` (around line 222), inject the topic index:

```python
        # Load topic index for canonical technique mapping
        topic_idx = storage.load_topic_index(job_id)
        if topic_idx is not None:
            ctx["topic_index"] = topic_idx.to_dict()
```

**Step 4: Run tests to verify they pass**

Run: `cd /home/liory/Github/Visulize && uv run pytest tests/test_server.py::TestServerHandlers::test_export_includes_topic_index -v`
Expected: PASS

**Step 5: Run full suite**

Run: `cd /home/liory/Github/Visulize && uv run pytest tests/ -q`
Expected: All tests PASS

**Step 6: Commit**

```bash
cd /home/liory/Github/Visulize
git add src/visulize/server.py tests/test_server.py
git commit -m "feat(server): inject topic index into export context"
```

---

### Task 9: Fix existing scheduler tests for new cascade

**Files:**
- Modify: `tests/test_scheduler.py` (update tests that expect COMPILE_SUMMARY directly after annotate)

**Step 1: Identify broken tests**

Run: `cd /home/liory/Github/Visulize && uv run pytest tests/test_scheduler.py -v`

Tests that will need updating:
- `test_completing_all_annotate_spawns_compile` — now expects CONSOLIDATE_TOPICS first
- `test_compile_summary_waits_for_all_refine_scenes` — similar
- `test_completing_compile_spawns_extract_knowledge_via_cascade` — needs to drive through consolidation
- `test_compile_summary_spawns_extract_knowledge` — needs consolidation step before compile_summary
- `test_extract_knowledge_spawns_compile_documents` — needs consolidation step

**Step 2: Update each test**

The common pattern: where tests previously drove "annotate complete → compile_summary appears", they now need "annotate complete → consolidate_topics appears → complete it → compile_summary appears".

Add a helper method to `TestScheduler`:

```python
    def _drive_consolidation(self, store, job, queue, scheduler):
        """Complete the consolidate_topics task if present."""
        tasks = store.load_tasks(job.id)
        ct = next((t for t in tasks if t.type == TaskType.CONSOLIDATE_TOPICS and t.status == TaskStatus.PENDING), None)
        if ct is None:
            return
        queue.claim(ct.id, job.id)
        queue.submit_result(ct.id, job.id, result={
            "consolidated_index": {}, "merge_log": [],
        })
        scheduler.evaluate(job.id, ct)
```

Then insert `self._drive_consolidation(...)` calls in each affected test between the annotate completion and the compile_summary check.

**Step 3: Run tests to verify they pass**

Run: `cd /home/liory/Github/Visulize && uv run pytest tests/test_scheduler.py -v`
Expected: All tests PASS

**Step 4: Run full suite**

Run: `cd /home/liory/Github/Visulize && uv run pytest tests/ -q`
Expected: All tests PASS

**Step 5: Commit**

```bash
cd /home/liory/Github/Visulize
git add tests/test_scheduler.py
git commit -m "test(scheduler): update cascade tests for consolidate_topics stage"
```

---

### Task 10: Final integration verification

**Step 1: Run full test suite**

Run: `cd /home/liory/Github/Visulize && uv run pytest tests/ -v`
Expected: All tests PASS, zero failures

**Step 2: Verify test count grew**

Expected: ~190+ tests (was 172, added ~18-20 new tests across topic_index, storage, scheduler, documents, server)

**Step 3: Commit the implementation plan**

```bash
cd /home/liory/Github/Visulize
git add docs/plans/2026-02-26-topic-reference-index-implementation.md
git commit -m "docs: add topic reference index implementation plan"
```
