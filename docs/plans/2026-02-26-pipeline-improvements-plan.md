# Pipeline Improvements Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Implement 8 improvements from the stress test experience report across 3 waves (bug fixes, output quality, parallelism).

**Architecture:** Each improvement is a surgical change to 1-3 files. Wave 1 fixes runtime bugs (premature compile_summary, stuck claims). Wave 2 improves output quality (use compile_docs result, analytical prompts, frame dedup). Wave 3 adds parallelism features (cascade info, reduced depth, grouping hints). Changes are ordered so later tasks can depend on earlier ones.

**Tech Stack:** Python 3.12, pytest, Pillow (already installed), MCP server via FastMCP.

**Design Doc:** `docs/plans/2026-02-26-pipeline-improvements-design.md`

---

## Task 1: compile_summary Premature Triggering Guard

Guard `_try_spawn_compile` so it waits for all REFINE_SCENES tasks to complete before spawning compile_summary. Without this, late-finishing refine_scenes tasks spawn more annotate_sections that get missed.

**Files:**
- Modify: `src/visulize/work/scheduler.py:197-226` (`_try_spawn_compile`)
- Test: `tests/test_scheduler.py`

**Step 1: Write the failing test**

Add to `tests/test_scheduler.py` in class `TestScheduler`:

```python
def test_compile_summary_waits_for_all_refine_scenes(self, tmp_path):
    """compile_summary must NOT spawn while refine_scenes tasks are still pending/claimed."""
    store, job, queue, scheduler = self._setup(tmp_path)

    # Create 2 refine_scenes tasks (streaming pipeline scenario)
    r1 = queue.create_task(
        job.id, TaskType.REFINE_SCENES, section_index=0,
        context={"chunk_index": 0, "frame_paths": ["/f0.png"], "transcript": "a", "timestamp_range": [0, 30]},
    )
    r2 = queue.create_task(
        job.id, TaskType.REFINE_SCENES, section_index=1,
        context={"chunk_index": 1, "frame_paths": ["/f1.png"], "transcript": "b", "timestamp_range": [30, 60]},
    )

    # Complete r1 → spawns analyze+summarize for section 0
    queue.claim(r1.id, job.id)
    queue.submit_result(r1.id, job.id, result={
        "sections": [{"transcript": "a content", "timestamp_range": [0, 30], "frame_paths": ["/f0.png"]}],
    })
    scheduler.evaluate(job.id, r1)

    # Drive section 0 through analyze → summarize → annotate → complete annotate
    for _ in range(10):
        tasks = store.load_tasks(job.id)
        workable = [
            t for t in tasks
            if t.status in (TaskStatus.PENDING, TaskStatus.CLAIMED)
            and t.type not in (TaskType.REFINE_SCENES, TaskType.COMPILE_SUMMARY)
        ]
        if not workable:
            break
        for t in workable:
            if t.status == TaskStatus.PENDING:
                queue.claim(t.id, job.id)
            queue.submit_result(t.id, job.id, result={"data": "x"})
            scheduler.evaluate(job.id, t)

    # At this point all annotate_sections are done, but r2 is still pending.
    # compile_summary should NOT exist yet.
    tasks = store.load_tasks(job.id)
    assert not any(t.type == TaskType.COMPILE_SUMMARY for t in tasks), \
        "compile_summary spawned prematurely while refine_scenes r2 is still pending"

    # Now complete r2 and drive its sections through
    queue.claim(r2.id, job.id)
    queue.submit_result(r2.id, job.id, result={
        "sections": [{"transcript": "b content", "timestamp_range": [30, 60], "frame_paths": ["/f1.png"]}],
    })
    scheduler.evaluate(job.id, r2)

    for _ in range(10):
        tasks = store.load_tasks(job.id)
        workable = [
            t for t in tasks
            if t.status in (TaskStatus.PENDING, TaskStatus.CLAIMED)
            and t.type not in (TaskType.COMPILE_SUMMARY,)
        ]
        if not workable:
            break
        for t in workable:
            if t.status == TaskStatus.PENDING:
                queue.claim(t.id, job.id)
            queue.submit_result(t.id, job.id, result={"data": "x"})
            scheduler.evaluate(job.id, t)

    # NOW compile_summary should exist
    tasks = store.load_tasks(job.id)
    assert any(t.type == TaskType.COMPILE_SUMMARY for t in tasks), \
        "compile_summary should exist after all refine_scenes completed"
```

**Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_scheduler.py::TestScheduler::test_compile_summary_waits_for_all_refine_scenes -v`
Expected: FAIL — compile_summary spawns as soon as section 0's annotate completes

**Step 3: Implement the guard**

In `src/visulize/work/scheduler.py`, modify `_try_spawn_compile`:

```python
def _try_spawn_compile(self, job_id: str, tasks: list[Task]) -> list[Task]:
    """Spawn compile_summary if ALL annotate_section tasks are done."""
    # Guard: if any refine_scenes tasks exist and aren't all completed,
    # more annotate_sections may still appear.
    refine_tasks = [t for t in tasks if t.type == TaskType.REFINE_SCENES]
    if refine_tasks and not all(t.status == TaskStatus.COMPLETED for t in refine_tasks):
        return []

    annotate_tasks = [t for t in tasks if t.type == TaskType.ANNOTATE_SECTION]
    if not annotate_tasks:
        return []
    all_done = all(t.status == TaskStatus.COMPLETED for t in annotate_tasks)
    already_exists = any(t.type == TaskType.COMPILE_SUMMARY for t in tasks)
    if all_done and not already_exists:
        sections_data = []
        for at in sorted(annotate_tasks, key=lambda t: t.section_index or 0):
            sections_data.append({
                "section_index": at.section_index,
                "keyframe_paths": at.context.get("frame_paths", []),
                "analysis": at.context.get("analysis"),
                "summary": at.context.get("summary"),
                "annotations": at.result,
            })

        self._storage.update_manifest_sections(job_id, sections_data)

        dep_ids = [t.id for t in annotate_tasks]
        task = self._queue.create_task(
            job_id, TaskType.COMPILE_SUMMARY,
            depends_on=dep_ids,
            context={"sections": sections_data},
        )
        return [task]
    return []
```

**Step 4: Run test to verify it passes**

Run: `.venv/bin/python -m pytest tests/test_scheduler.py -v`
Expected: ALL pass

**Step 5: Commit**

```bash
git add src/visulize/work/scheduler.py tests/test_scheduler.py
git commit -m "fix(scheduler): guard compile_summary until all refine_scenes complete"
```

---

## Task 2: Stale Claim Auto-Expiry + unclaim_task MCP Tool

Two mechanisms to recover stuck tasks: (1) auto-expiry on `poll` scans for claims older than a configurable timeout and reverts them to pending, (2) `unclaim_task` MCP tool for manual recovery.

**Files:**
- Modify: `src/visulize/work/models.py:164-166` (add `claimed_at` float tracking)
- Modify: `src/visulize/work/queue.py:39-51` (auto-expiry in `poll`), add `unclaim` method
- Modify: `src/visulize/server.py` (add `unclaim_task` MCP tool + handler)
- Test: `tests/test_scheduler.py` (claim expiry tests)
- Test: `tests/test_server.py` (unclaim handler test)

**Step 1: Write failing tests**

Add to `tests/test_scheduler.py` (new class):

```python
import time
from unittest.mock import patch
from visulize.work.models import Task, TaskType, TaskStatus, _now_iso


class TestClaimExpiry:
    def _setup(self, tmp_path):
        store = Storage(data_dir=tmp_path / "data")
        job = Job.create(source="test.mp4")
        store.save_job(job)
        queue = WorkQueue(store)
        return store, job, queue

    def test_stale_claim_reverted_on_poll(self, tmp_path):
        """Tasks claimed longer than timeout should revert to pending on next poll."""
        store, job, queue = self._setup(tmp_path)
        t = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={}, section_index=0)
        queue.claim(t.id, job.id)

        # Manually backdate claimed_at to 1 hour ago
        tasks = store.load_tasks(job.id)
        for task in tasks:
            if task.id == t.id:
                task.claimed_at = "2020-01-01T00:00:00+00:00"
        store.save_tasks(job.id, tasks)

        # Poll with 30-min timeout should revert the stale claim
        ready = queue.poll(job.id, limit=5, claim_timeout_minutes=30)
        assert len(ready) == 1
        assert ready[0].id == t.id

    def test_fresh_claim_not_reverted(self, tmp_path):
        """Recently claimed tasks should stay claimed."""
        store, job, queue = self._setup(tmp_path)
        t1 = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={}, section_index=0)
        t2 = queue.create_task(job.id, TaskType.SUMMARIZE_TRANSCRIPT, context={}, section_index=0)
        queue.claim(t1.id, job.id)

        ready = queue.poll(job.id, limit=5, claim_timeout_minutes=30)
        # Only t2 should be ready (t1 is freshly claimed)
        assert len(ready) == 1
        assert ready[0].id == t2.id

    def test_unclaim_task(self, tmp_path):
        """unclaim should revert a claimed task to pending."""
        store, job, queue = self._setup(tmp_path)
        t = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={}, section_index=0)
        queue.claim(t.id, job.id)

        task = queue.unclaim(t.id, job.id)
        assert task.status == TaskStatus.PENDING
        assert task.claimed_at is None

    def test_unclaim_non_claimed_raises(self, tmp_path):
        """unclaim on a non-claimed task should raise ValueError."""
        store, job, queue = self._setup(tmp_path)
        t = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={}, section_index=0)

        import pytest
        with pytest.raises(ValueError, match="not claimed"):
            queue.unclaim(t.id, job.id)
```

Add to `tests/test_server.py` in class `TestServerHandlers`:

```python
def test_handle_unclaim_task(self, tmp_path):
    store = self._setup(tmp_path)
    job = Job.create(source="test.mp4")
    store.save_job(job)
    queue = WorkQueue(store)
    t = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={})
    queue.claim(t.id, job.id)

    from visulize.server import _handle_unclaim_task
    result = _handle_unclaim_task(t.id, job.id, store)
    assert result["status"] == "unclaimed"
    assert result["task_id"] == t.id
```

**Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_scheduler.py::TestClaimExpiry -v`
Expected: FAIL — `poll` has no `claim_timeout_minutes` param, `unclaim` method doesn't exist

**Step 3: Implement claim expiry in queue.py**

Add `unclaim` method and modify `poll` in `src/visulize/work/queue.py`:

```python
from datetime import datetime, timezone

# In poll method — add claim_timeout_minutes parameter:
def poll(self, job_id: str, limit: int = 5, claim_timeout_minutes: float = 0) -> list[Task]:
    tasks = self._storage.load_tasks(job_id)

    # Auto-expire stale claims
    if claim_timeout_minutes > 0:
        now = datetime.now(timezone.utc)
        dirty = False
        for t in tasks:
            if t.status == TaskStatus.CLAIMED and t.claimed_at:
                try:
                    claimed = datetime.fromisoformat(t.claimed_at)
                    elapsed = (now - claimed).total_seconds() / 60.0
                    if elapsed > claim_timeout_minutes:
                        t.status = TaskStatus.PENDING
                        t.claimed_at = None
                        dirty = True
                except (ValueError, TypeError):
                    pass
        if dirty:
            self._storage.save_tasks(job_id, tasks)

    completed_ids = {t.id for t in tasks if t.status == TaskStatus.COMPLETED}
    ready = []
    for t in tasks:
        if t.status != TaskStatus.PENDING:
            continue
        if all(dep_id in completed_ids for dep_id in t.depends_on):
            ready.append(t)
        if len(ready) >= limit:
            break
    return ready

# New method:
def unclaim(self, task_id: str, job_id: str) -> Task:
    """Revert a claimed task back to pending."""
    tasks = self._storage.load_tasks(job_id)
    for t in tasks:
        if t.id == task_id:
            if t.status != TaskStatus.CLAIMED:
                raise ValueError(f"Task {task_id} is not claimed (status={t.status})")
            t.status = TaskStatus.PENDING
            t.claimed_at = None
            self._storage.save_tasks(job_id, tasks)
            return t
    raise ValueError(f"Task {task_id} not found")
```

**Step 4: Add MCP handler and tool in server.py**

Add handler function:

```python
def _handle_unclaim_task(task_id: str, job_id: str, storage: Storage) -> dict:
    queue = WorkQueue(storage)
    task = queue.unclaim(task_id, job_id)
    return {"status": "unclaimed", "task_id": task_id}
```

Add MCP tool:

```python
@mcp.tool()
async def unclaim_task(task_id: str, job_id: str) -> dict:
    """Manually unclaim a stuck task, reverting it to pending.

    Use when an orchestrator session died and left tasks claimed forever.

    Args:
        task_id: The task ID to unclaim.
        job_id: The job this task belongs to.
    """
    return _handle_unclaim_task(task_id, job_id, _get_storage())
```

Update `poll_work` MCP tool to pass `claim_timeout_minutes`:

```python
@mcp.tool()
async def poll_work(job_id: str, limit: int = 5, compact: bool = False, claim_timeout_minutes: float = 30) -> ...:
```

And update `_handle_poll_work`:

```python
def _handle_poll_work(job_id: str, limit: int, storage: Storage, compact: bool = False, claim_timeout_minutes: float = 0) -> list[dict]:
    queue = WorkQueue(storage)
    tasks = queue.poll(job_id, limit=limit, claim_timeout_minutes=claim_timeout_minutes)
    ...
```

**Step 5: Run all tests**

Run: `.venv/bin/python -m pytest tests/ -v`
Expected: ALL pass

**Step 6: Commit**

```bash
git add src/visulize/work/queue.py src/visulize/server.py tests/test_scheduler.py tests/test_server.py
git commit -m "feat(queue): stale claim auto-expiry + unclaim_task MCP tool"
```

---

## Task 3: Use compile_documents Result

`export_artifacts` currently reads from `compile_docs_task.context` (raw inputs) and ignores `compile_docs_task.result` (the agent's synthesized output). Try the result first, normalize it, fall back to context.

**Files:**
- Modify: `src/visulize/export/documents.py` (add `_normalize_compile_documents_result`)
- Modify: `src/visulize/server.py:167-215` (`_handle_export_artifacts`)
- Test: `tests/test_server.py`
- Test: `tests/test_documents.py`

**Step 1: Write failing test**

Add to `tests/test_server.py`:

```python
def test_export_prefers_compile_documents_result(self, tmp_path):
    """export_artifacts should use compile_documents result over context when available."""
    store = self._setup(tmp_path)
    job = Job.create(source="test.mp4")
    store.save_job(job)
    sections = [Section(index=0, start=0.0, end=10.0, transcript="hi", keyframe_paths=[])]
    store.save_manifest(job.id, sections, {"title": "Test", "url": ""})

    queue = WorkQueue(store)
    t = queue.create_task(
        job.id, TaskType.COMPILE_DOCUMENTS,
        context={
            "video_meta": {"title": "Context Title", "url": ""},
            "summary": {"compiled_summary": "Context summary"},
            "abstract": {},
            "skill": {},
            "sections": [],
        },
    )
    queue.claim(t.id, job.id)
    # Agent returns a synthesized result with documents
    queue.submit_result(t.id, job.id, result={
        "documents": {
            "tutorial_guide": {
                "overview": "Result overview from agent",
                "sections": [],
            },
            "skill_reference": {
                "skill_name": "Result Skill",
                "skill_tree": {"core_skills": [{"id": "s1", "name": "From Result", "description": "Agent made this", "techniques": []}]},
            },
            "knowledge_base": {
                "core_principles": [{"name": "Result Principle", "description": "From result"}],
            },
        },
    })

    result = _handle_export_artifacts(job.id, store)
    knowledge_text = Path(result["files"]["summary"]).read_text()
    # Should use the result, not context
    assert "Result overview from agent" in knowledge_text or "Result Principle" in knowledge_text
```

Add to `tests/test_documents.py` (new class):

```python
class TestNormalizeCompileDocumentsResult:
    def test_documents_shape(self):
        """Standard compile_documents result with documents key."""
        from visulize.export.documents import _normalize_compile_documents_result
        result = {
            "documents": {
                "tutorial_guide": {"overview": "Guide overview", "sections": []},
                "skill_reference": {"skill_name": "Test", "skill_tree": {"core_skills": []}},
                "knowledge_base": {"core_principles": [{"name": "P1"}]},
            }
        }
        ctx = _normalize_compile_documents_result(result, {})
        assert ctx["summary"]["compiled_summary"] == "Guide overview"
        assert ctx["skill"]["skill_name"] == "Test"
        assert len(ctx["abstract"]["core_principles"]) == 1

    def test_empty_result_returns_none(self):
        from visulize.export.documents import _normalize_compile_documents_result
        assert _normalize_compile_documents_result({}, {}) is None
        assert _normalize_compile_documents_result({"status": "complete"}, {}) is None
```

**Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_documents.py::TestNormalizeCompileDocumentsResult -v`
Expected: FAIL — `_normalize_compile_documents_result` doesn't exist

**Step 3: Implement normalization**

Add to `src/visulize/export/documents.py`:

```python
def _normalize_compile_documents_result(result: dict, context: dict) -> dict | None:
    """Try to build an export context from the compile_documents result.

    Returns a dict suitable for compile_knowledge_doc/compile_skill_doc,
    or None if the result doesn't contain usable document data.
    """
    if not isinstance(result, dict):
        return None

    docs = result.get("documents", {})
    if not isinstance(docs, dict) or not docs:
        return None

    guide = docs.get("tutorial_guide", {})
    skill_ref = docs.get("skill_reference", {})
    knowledge = docs.get("knowledge_base", {})

    # Need at least one meaningful piece
    if not any([guide, skill_ref, knowledge]):
        return None

    overview = ""
    if isinstance(guide, dict):
        overview = guide.get("overview", "")

    return {
        "video_meta": context.get("video_meta", {}),
        "summary": {"compiled_summary": overview} if overview else context.get("summary", {}),
        "abstract": knowledge if isinstance(knowledge, dict) and knowledge else context.get("abstract", {}),
        "skill": skill_ref if isinstance(skill_ref, dict) and skill_ref else context.get("skill", {}),
        "sections": context.get("sections", []),
    }
```

**Step 4: Update export_artifacts to try result first**

In `src/visulize/server.py`, modify `_handle_export_artifacts`:

```python
def _handle_export_artifacts(job_id: str, storage: Storage) -> dict:
    job_dir = storage.get_job_dir(job_id)
    output_dir = job_dir / "output"
    output_dir.mkdir(exist_ok=True)

    tasks = storage.load_tasks(job_id)

    compile_docs_task = next(
        (t for t in tasks if t.type == TaskType.COMPILE_DOCUMENTS and t.status == TaskStatus.COMPLETED),
        None,
    )
    if compile_docs_task:
        from visulize.export.documents import (
            compile_knowledge_doc, compile_skill_doc,
            _normalize_compile_documents_result,
        )
        ctx = compile_docs_task.context

        # Try using the agent's synthesized result first
        if compile_docs_task.result:
            result_ctx = _normalize_compile_documents_result(
                compile_docs_task.result, ctx
            )
            if result_ctx is not None:
                ctx = result_ctx

        knowledge_path = compile_knowledge_doc(ctx, output_dir)
        skill_path = compile_skill_doc(ctx, output_dir)
        return {
            "files": {
                "summary": str(knowledge_path),
                "instructions": str(knowledge_path),
                "skill": str(skill_path),
            }
        }

    # ... fallback unchanged ...
```

**Step 5: Run all tests**

Run: `.venv/bin/python -m pytest tests/ -v`
Expected: ALL pass

**Step 6: Commit**

```bash
git add src/visulize/export/documents.py src/visulize/server.py tests/test_documents.py tests/test_server.py
git commit -m "feat(export): use compile_documents result when available, fallback to context"
```

---

## Task 4: Analytical Section Prompts

Add `_prompt` field to ANNOTATE_SECTION, COMPILE_SUMMARY, EXTRACT_SKILL, and ABSTRACT_KNOWLEDGE schemas. Make prompts directive: "Extract concrete key_points", "Do NOT just describe what the speaker says".

**Files:**
- Modify: `src/visulize/work/schemas.py`
- Test: `tests/test_scheduler.py` (verify prompt in context)

**Step 1: Write failing test**

Add to `tests/test_scheduler.py` class `TestScheduler`:

```python
def test_annotate_section_schema_has_prompt(self, tmp_path):
    """Schemas for analytical tasks should include a _prompt directive."""
    from visulize.work.schemas import get_schema
    schema = get_schema("annotate_section")
    assert "_prompt" in schema
    assert "key_points" in schema["_prompt"].lower() or "analytical" in schema["_prompt"].lower()

def test_extract_skill_schema_has_prompt(self, tmp_path):
    from visulize.work.schemas import get_schema
    schema = get_schema("extract_skill")
    assert "_prompt" in schema

def test_abstract_knowledge_schema_has_prompt(self, tmp_path):
    from visulize.work.schemas import get_schema
    schema = get_schema("abstract_knowledge")
    assert "_prompt" in schema
```

**Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_scheduler.py::TestScheduler::test_annotate_section_schema_has_prompt -v`
Expected: FAIL — `_prompt` key not present

**Step 3: Add prompts to schemas**

In `src/visulize/work/schemas.py`, add `_prompt` to the relevant entries:

For `ANNOTATE_SECTION`:
```python
"_prompt": (
    "Combine the visual analysis and transcript summary into a structured annotation. "
    "Extract CONCRETE key_techniques — specific tool operations, settings, or methods taught. "
    "Provide an analytical section_title (5-8 words) that captures WHAT is taught, not 'The speaker discusses...' "
    "Do NOT just describe what happens — extract the actionable knowledge."
),
```

For `COMPILE_SUMMARY`:
```python
"_prompt": (
    "Synthesize ALL section annotations into a coherent multi-paragraph overview. "
    "Structure: (1) what the video teaches and why, (2) the progression of topics, "
    "(3) key techniques and tools used. Be analytical, not descriptive — "
    "explain WHY techniques are used, not just THAT they are used."
),
```

For `EXTRACT_SKILL`:
```python
"_prompt": (
    "Extract a structured skill tree from the compiled summary. "
    "Each core_skill should be a distinct learnable capability with specific techniques. "
    "List concrete steps (not vague descriptions). "
    "transferable_concepts should be tool-agnostic principles that apply beyond this specific software."
),
```

For `ABSTRACT_KNOWLEDGE`:
```python
"_prompt": (
    "Extract tool-agnostic principles from the specific skills. "
    "Each core_principle should describe a general technique or pattern, NOT a tool-specific operation. "
    "Provide evidence linking each principle to specific sections. "
    "design_patterns should be reusable approaches. "
    "optimization_strategies should include explicit tradeoffs."
),
```

**Step 4: Run all tests**

Run: `.venv/bin/python -m pytest tests/ -v`
Expected: ALL pass

**Step 5: Commit**

```bash
git add src/visulize/work/schemas.py tests/test_scheduler.py
git commit -m "feat(schemas): add analytical _prompt directives to task schemas"
```

---

## Task 5: Frame Deduplication

After extracting N keyframes, compare consecutive pairs using perceptual hash. If hamming distance < threshold, drop the duplicate and extract a replacement at a different timestamp.

**Files:**
- Modify: `src/visulize/pipeline/extract.py`
- Test: `tests/test_extract.py` (new file)

**Step 1: Write failing tests**

Create `tests/test_extract.py`:

```python
"""Tests for keyframe extraction and deduplication."""

from pathlib import Path
from unittest.mock import patch, MagicMock
from PIL import Image
import struct

from visulize.pipeline.extract import _average_hash, _hamming_distance, deduplicate_frames


class TestAverageHash:
    def test_identical_images_same_hash(self, tmp_path):
        """Identical images should produce the same hash."""
        img = Image.new("RGB", (64, 64), color=(128, 128, 128))
        h1 = _average_hash(img)
        h2 = _average_hash(img)
        assert h1 == h2

    def test_different_images_different_hash(self, tmp_path):
        """Very different images should produce different hashes."""
        img1 = Image.new("RGB", (64, 64), color=(0, 0, 0))
        img2 = Image.new("RGB", (64, 64), color=(255, 255, 255))
        h1 = _average_hash(img1)
        h2 = _average_hash(img2)
        assert h1 != h2


class TestHammingDistance:
    def test_identical(self):
        assert _hamming_distance(0, 0) == 0
        assert _hamming_distance(0xFFFFFFFF, 0xFFFFFFFF) == 0

    def test_one_bit_different(self):
        assert _hamming_distance(0, 1) == 1

    def test_all_bits_different(self):
        # 64-bit hash, all bits flipped
        assert _hamming_distance(0, (1 << 64) - 1) == 64


class TestDeduplicateFrames:
    def _make_frame(self, path: Path, color: tuple) -> str:
        """Create a solid-color test frame."""
        img = Image.new("RGB", (64, 64), color=color)
        img.save(path)
        return str(path)

    def test_identical_frames_detected(self, tmp_path):
        """Near-identical frames should be flagged for replacement."""
        frames = [
            {"path": self._make_frame(tmp_path / "f0.png", (100, 100, 100)), "timestamp": 1.0},
            {"path": self._make_frame(tmp_path / "f1.png", (100, 100, 100)), "timestamp": 2.0},
            {"path": self._make_frame(tmp_path / "f2.png", (200, 50, 50)), "timestamp": 3.0},
        ]
        dupes = deduplicate_frames(frames, threshold=5)
        # f0 and f1 are identical → one should be flagged
        assert len(dupes) >= 1
        assert dupes[0]["index"] == 1  # second of the pair is the dupe

    def test_different_frames_not_flagged(self, tmp_path):
        """Sufficiently different frames should not be flagged."""
        frames = [
            {"path": self._make_frame(tmp_path / "f0.png", (0, 0, 0)), "timestamp": 1.0},
            {"path": self._make_frame(tmp_path / "f1.png", (255, 255, 255)), "timestamp": 2.0},
            {"path": self._make_frame(tmp_path / "f2.png", (0, 255, 0)), "timestamp": 3.0},
        ]
        dupes = deduplicate_frames(frames, threshold=5)
        assert len(dupes) == 0

    def test_empty_frames(self):
        assert deduplicate_frames([], threshold=5) == []

    def test_single_frame(self, tmp_path):
        frames = [
            {"path": self._make_frame(tmp_path / "f0.png", (100, 100, 100)), "timestamp": 1.0},
        ]
        assert deduplicate_frames(frames, threshold=5) == []
```

**Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_extract.py -v`
Expected: FAIL — `_average_hash`, `_hamming_distance`, `deduplicate_frames` don't exist

**Step 3: Implement deduplication**

Add to `src/visulize/pipeline/extract.py`:

```python
from PIL import Image


def _average_hash(img: Image.Image, hash_size: int = 8) -> int:
    """Compute average hash of an image. Returns a 64-bit integer."""
    resized = img.convert("L").resize((hash_size, hash_size), Image.LANCZOS)
    pixels = list(resized.getdata())
    avg = sum(pixels) / len(pixels)
    bits = 0
    for i, px in enumerate(pixels):
        if px >= avg:
            bits |= 1 << i
    return bits


def _hamming_distance(h1: int, h2: int) -> int:
    """Count differing bits between two hashes."""
    return bin(h1 ^ h2).count("1")


def deduplicate_frames(
    frames: list[dict], threshold: int = 5
) -> list[dict]:
    """Find near-duplicate consecutive frames.

    Returns a list of dicts with {"index": i, "timestamp": t} for each
    frame that should be replaced. The caller is responsible for
    extracting a replacement frame at a different timestamp.
    """
    if len(frames) < 2:
        return []

    hashes = []
    for f in frames:
        try:
            img = Image.open(f["path"])
            hashes.append(_average_hash(img))
        except Exception:
            hashes.append(None)

    duplicates = []
    for i in range(1, len(hashes)):
        if hashes[i] is None or hashes[i - 1] is None:
            continue
        if _hamming_distance(hashes[i], hashes[i - 1]) < threshold:
            duplicates.append({"index": i, "timestamp": frames[i]["timestamp"]})

    return duplicates
```

**Step 4: Integrate into extract_keyframes**

Modify `extract_keyframes` to call `deduplicate_frames` and re-extract replacements:

```python
def extract_keyframes(video_path, section, output_dir, max_frames=3):
    output_dir.mkdir(parents=True, exist_ok=True)
    start = section["start"]
    end = section["end"]
    duration = end - start
    interval = duration / (max_frames + 1)
    frames = []
    for i in range(max_frames):
        timestamp = start + interval * (i + 1)
        out_path = output_dir / f"frame_{i:03d}.png"
        subprocess.run(
            ["ffmpeg", "-y", "-ss", f"{timestamp:.3f}", "-i", str(video_path),
             "-frames:v", "1", "-q:v", "2", str(out_path)],
            capture_output=True, check=True,
        )
        frames.append({"path": str(out_path), "timestamp": round(timestamp, 2)})
        logger.info("Extracted frame %d at %.1fs -> %s", i, timestamp, out_path)

    # Deduplicate: replace near-identical consecutive frames
    dupes = deduplicate_frames(frames, threshold=5)
    for dupe in dupes:
        idx = dupe["index"]
        # Pick midpoint between the kept frame's neighbor and the next frame
        prev_ts = frames[idx - 1]["timestamp"]
        next_ts = frames[idx + 1]["timestamp"] if idx + 1 < len(frames) else end
        new_ts = (prev_ts + next_ts) / 2.0
        # Only re-extract if the new timestamp is sufficiently different
        if abs(new_ts - frames[idx]["timestamp"]) > 0.5:
            out_path = output_dir / f"frame_{idx:03d}.png"
            subprocess.run(
                ["ffmpeg", "-y", "-ss", f"{new_ts:.3f}", "-i", str(video_path),
                 "-frames:v", "1", "-q:v", "2", str(out_path)],
                capture_output=True, check=True,
            )
            frames[idx] = {"path": str(out_path), "timestamp": round(new_ts, 2)}
            logger.info("Replaced duplicate frame %d at %.1fs -> %s", idx, new_ts, out_path)

    return frames
```

**Step 5: Run all tests**

Run: `.venv/bin/python -m pytest tests/ -v`
Expected: ALL pass

**Step 6: Commit**

```bash
git add src/visulize/pipeline/extract.py tests/test_extract.py
git commit -m "feat(extract): perceptual hash deduplication for near-identical keyframes"
```

---

## Task 6: Agent-Side Cascading Info in submit_result

Expand `submit_result` response to include compact info about unlocked tasks so orchestrators can dispatch immediately without a poll round-trip.

**Files:**
- Modify: `src/visulize/server.py:114-126` (`_handle_submit_result`)
- Test: `tests/test_server.py`

**Step 1: Write failing test**

Add to `tests/test_server.py`:

```python
def test_submit_result_includes_unlocked(self, tmp_path):
    """submit_result response should include compact info about spawned+unlocked tasks."""
    store = self._setup(tmp_path)
    job = Job.create(source="test.mp4")
    store.save_job(job)
    queue = WorkQueue(store)
    t1 = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={}, section_index=0)
    t2 = queue.create_task(job.id, TaskType.SUMMARIZE_TRANSCRIPT, context={}, section_index=0)

    queue.claim(t1.id, job.id)
    _handle_submit_result(t1.id, job.id, {"analysis": "x"}, store)
    queue.claim(t2.id, job.id)
    result = _handle_submit_result(t2.id, job.id, {"summary": "y"}, store)

    assert "unlocked" in result
    assert len(result["unlocked"]) == 1
    unlocked = result["unlocked"][0]
    assert "id" in unlocked
    assert unlocked["type"] == "annotate_section"
    assert unlocked["section_index"] == 0
```

**Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_server.py::TestServerHandlers::test_submit_result_includes_unlocked -v`
Expected: FAIL — `unlocked` key not in response

**Step 3: Implement**

Modify `_handle_submit_result` in `src/visulize/server.py`:

```python
def _handle_submit_result(
    task_id: str, job_id: str, result: dict, storage: Storage
) -> dict:
    with _get_job_lock(job_id):
        queue = WorkQueue(storage)
        task = queue.submit_result(task_id, job_id, result=result)
        scheduler = Scheduler(queue, storage)
        new_tasks = scheduler.evaluate(job_id, task)
        return {
            "status": "completed",
            "task_id": task_id,
            "spawned_tasks": [t.id for t in new_tasks],
            "unlocked": [
                {
                    "id": t.id,
                    "type": t.type.value if hasattr(t.type, "value") else str(t.type),
                    "section_index": t.section_index,
                }
                for t in new_tasks
            ],
        }
```

**Step 4: Run all tests**

Run: `.venv/bin/python -m pytest tests/ -v`
Expected: ALL pass

**Step 5: Commit**

```bash
git add src/visulize/server.py tests/test_server.py
git commit -m "feat(server): include unlocked task info in submit_result response"
```

---

## Task 7: Reduce Cascade Depth 7 to 5 (extract_skill + abstract_knowledge → extract_knowledge)

Merge `extract_skill` and `abstract_knowledge` into a single `extract_knowledge` task type. The new task produces both skill and abstract output in one result. Old task types remain in the enum for reading old work_logs.

**Files:**
- Modify: `src/visulize/work/models.py` (add `EXTRACT_KNOWLEDGE` to TaskType)
- Modify: `src/visulize/work/schemas.py` (add schema for `extract_knowledge`)
- Modify: `src/visulize/work/scheduler.py` (replace `_try_spawn_extract` + `_try_spawn_abstract` with `_try_spawn_extract_knowledge`, update `evaluate`)
- Modify: `src/visulize/export/documents.py` (handle new task type in context)
- Modify: `src/visulize/server.py` (handle new task type in export)
- Test: `tests/test_scheduler.py`

**Step 1: Write failing test**

Add to `tests/test_scheduler.py`:

```python
def test_compile_summary_spawns_extract_knowledge(self, tmp_path):
    """Completing compile_summary should spawn extract_knowledge (merged task)."""
    store, job, queue, scheduler = self._setup(tmp_path)
    sections = [{"index": 0, "frame_paths": ["/f.png"], "transcript": "hi", "timestamp_range": [0, 5]}]
    scheduler.spawn_initial_tasks(job.id, sections)

    # Drive everything through to compile_summary
    for _ in range(10):
        tasks = store.load_tasks(job.id)
        pending_or_claimed = [t for t in tasks if t.status in (TaskStatus.PENDING, TaskStatus.CLAIMED)]
        if not pending_or_claimed:
            break
        for t in pending_or_claimed:
            if t.status == TaskStatus.PENDING:
                queue.claim(t.id, job.id)
            queue.submit_result(t.id, job.id, result={"data": "x"})
            scheduler.evaluate(job.id, t)

    tasks = store.load_tasks(job.id)
    compile_task = next(t for t in tasks if t.type == TaskType.COMPILE_SUMMARY)
    queue.claim(compile_task.id, job.id)
    queue.submit_result(compile_task.id, job.id, result={"compiled_summary": "overview"})
    new = scheduler.evaluate(job.id, compile_task)

    assert len(new) == 1
    assert new[0].type == TaskType.EXTRACT_KNOWLEDGE
    assert "summary" in new[0].context
    assert "sections" in new[0].context

def test_extract_knowledge_spawns_compile_documents(self, tmp_path):
    """Completing extract_knowledge should spawn compile_documents directly."""
    store, job, queue, scheduler = self._setup(tmp_path)
    sections = [{"index": 0, "frame_paths": ["/f.png"], "transcript": "hi", "timestamp_range": [0, 5]}]
    scheduler.spawn_initial_tasks(job.id, sections)

    # Drive everything through to extract_knowledge
    for _ in range(20):
        tasks = store.load_tasks(job.id)
        pending_or_claimed = [
            t for t in tasks
            if t.status in (TaskStatus.PENDING, TaskStatus.CLAIMED)
            and t.type != TaskType.EXTRACT_KNOWLEDGE
        ]
        if not pending_or_claimed:
            break
        for t in pending_or_claimed:
            if t.status == TaskStatus.PENDING:
                queue.claim(t.id, job.id)
            queue.submit_result(t.id, job.id, result={"data": "x"})
            scheduler.evaluate(job.id, t)

    tasks = store.load_tasks(job.id)
    ek = next(t for t in tasks if t.type == TaskType.EXTRACT_KNOWLEDGE)
    queue.claim(ek.id, job.id)
    queue.submit_result(ek.id, job.id, result={
        "skill": {"skill_name": "Test", "skill_tree": {"core_skills": []}},
        "abstract": {"core_principles": [{"name": "P1"}]},
    })
    new = scheduler.evaluate(job.id, ek)

    assert len(new) == 1
    assert new[0].type == TaskType.COMPILE_DOCUMENTS
    # Context should carry both skill and abstract from the merged result
    ctx = new[0].context
    assert ctx["skill"]["skill_name"] == "Test"
    assert ctx["abstract"]["core_principles"][0]["name"] == "P1"
```

**Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_scheduler.py::TestScheduler::test_compile_summary_spawns_extract_knowledge -v`
Expected: FAIL — `TaskType.EXTRACT_KNOWLEDGE` doesn't exist

**Step 3: Add task type to models**

In `src/visulize/work/models.py`, add to `TaskType`:

```python
EXTRACT_KNOWLEDGE = "extract_knowledge"
```

**Step 4: Add schema**

In `src/visulize/work/schemas.py`, add:

```python
TaskType.EXTRACT_KNOWLEDGE: {
    "_description": "Extract both actionable skills AND tool-agnostic principles in one pass.",
    "_prompt": (
        "Produce BOTH a structured skill tree AND abstracted principles from the compiled summary. "
        "The 'skill' section should contain learnable capabilities with techniques. "
        "The 'abstract' section should contain tool-agnostic principles with evidence. "
        "Do NOT just describe — extract concrete, actionable knowledge."
    ),
    "skill": {
        "skill_name": "Name of the primary skill taught",
        "skill_category": "Category",
        "difficulty": "beginner|intermediate|advanced",
        "software": ["Tool 1"],
        "prerequisites": ["Prerequisite 1"],
        "skill_tree": {
            "core_skills": [
                {
                    "id": "s1",
                    "name": "Skill name",
                    "description": "What this skill covers",
                    "techniques": ["Technique 1"],
                    "section_refs": [0, 100],
                }
            ],
            "optimization_skills": [],
        },
        "steps": ["Step 1: action..."],
        "transferable_concepts": ["Concept 1"],
    },
    "abstract": {
        "core_principles": [
            {
                "name": "Principle name",
                "description": "Tool-agnostic description",
                "evidence": [{"section_index": 0, "technique": "How it appears"}],
                "generalized_applications": ["Application 1"],
            }
        ],
        "design_patterns": [
            {"name": "Pattern", "description": "When to use", "example": "Example"}
        ],
        "optimization_strategies": [
            {"name": "Strategy", "description": "What it optimizes", "tradeoff": "Tradeoff"}
        ],
    },
},
```

**Step 5: Update scheduler**

In `src/visulize/work/scheduler.py`, modify `evaluate` and add `_try_spawn_extract_knowledge`:

```python
def evaluate(self, job_id: str, completed_task: Task) -> list[Task]:
    tasks = self._storage.load_tasks(job_id)
    fresh = next((t for t in tasks if t.id == completed_task.id), completed_task)
    spawned = []

    if fresh.type == TaskType.REFINE_SCENES:
        spawned.extend(self._spawn_from_refined(job_id, fresh))
    elif fresh.type in (TaskType.ANALYZE_FRAMES, TaskType.SUMMARIZE_TRANSCRIPT):
        spawned.extend(self._try_spawn_annotate(job_id, tasks, fresh.section_index))
    elif fresh.type == TaskType.ANNOTATE_SECTION:
        spawned.extend(self._try_spawn_compile(job_id, tasks))
    elif fresh.type == TaskType.COMPILE_SUMMARY:
        spawned.extend(self._try_spawn_extract_knowledge(job_id, tasks))
    elif fresh.type == TaskType.EXTRACT_KNOWLEDGE:
        spawned.extend(self._try_spawn_compile_documents_from_knowledge(job_id, tasks))
    # Legacy paths for old work_logs
    elif fresh.type == TaskType.EXTRACT_SKILL:
        spawned.extend(self._try_spawn_abstract(job_id, tasks))
    elif fresh.type == TaskType.ABSTRACT_KNOWLEDGE:
        spawned.extend(self._try_spawn_compile_documents(job_id, tasks))

    return spawned

def _try_spawn_extract_knowledge(self, job_id: str, tasks: list[Task]) -> list[Task]:
    """Spawn extract_knowledge (merged skill+abstract) after compile_summary is done."""
    # Don't spawn if legacy or new path already exists
    already_exists = any(
        t.type in (TaskType.EXTRACT_KNOWLEDGE, TaskType.EXTRACT_SKILL)
        for t in tasks
    )
    if already_exists:
        return []
    compile_task = next(
        (t for t in tasks if t.type == TaskType.COMPILE_SUMMARY and t.status == TaskStatus.COMPLETED),
        None,
    )
    if not compile_task:
        return []

    annotate_tasks = sorted(
        [t for t in tasks if t.type == TaskType.ANNOTATE_SECTION and t.status == TaskStatus.COMPLETED],
        key=lambda t: t.section_index or 0,
    )
    sections_with_evidence = []
    for at in annotate_tasks:
        sections_with_evidence.append({
            "section_index": at.section_index,
            "keyframe_paths": at.context.get("frame_paths", []),
            "timestamp_range": at.context.get("summary", {}).get("timestamp_range"),
            "annotations": at.result,
            "analysis": at.context.get("analysis"),
            "summary": at.context.get("summary"),
        })

    manifest = self._storage.load_manifest(job_id) or {}
    task = self._queue.create_task(
        job_id, TaskType.EXTRACT_KNOWLEDGE,
        depends_on=[compile_task.id],
        context={
            "summary": compile_task.result,
            "sections": sections_with_evidence,
            "video_meta": manifest.get("video_meta", {}),
        },
    )
    return [task]

def _try_spawn_compile_documents_from_knowledge(self, job_id: str, tasks: list[Task]) -> list[Task]:
    """Spawn compile_documents from the merged extract_knowledge result."""
    already_exists = any(t.type == TaskType.COMPILE_DOCUMENTS for t in tasks)
    if already_exists:
        return []
    ek_task = next(
        (t for t in tasks if t.type == TaskType.EXTRACT_KNOWLEDGE and t.status == TaskStatus.COMPLETED),
        None,
    )
    if not ek_task:
        return []

    compile_task = next(
        (t for t in tasks if t.type == TaskType.COMPILE_SUMMARY and t.status == TaskStatus.COMPLETED),
        None,
    )

    ek_result = ek_task.result or {}
    annotate_tasks = sorted(
        [t for t in tasks if t.type == TaskType.ANNOTATE_SECTION and t.status == TaskStatus.COMPLETED],
        key=lambda t: t.section_index or 0,
    )
    sections_data = []
    for at in annotate_tasks:
        sections_data.append({
            "section_index": at.section_index,
            "keyframe_paths": at.context.get("frame_paths", []),
            "analysis": at.context.get("analysis"),
            "summary": at.context.get("summary"),
            "annotations": at.result,
        })

    manifest = self._storage.load_manifest(job_id) or {}
    task = self._queue.create_task(
        job_id, TaskType.COMPILE_DOCUMENTS,
        depends_on=[ek_task.id],
        context={
            "abstract": ek_result.get("abstract", {}),
            "skill": ek_result.get("skill", {}),
            "summary": compile_task.result if compile_task else {},
            "sections": sections_data,
            "video_meta": manifest.get("video_meta", {}),
        },
    )
    return [task]
```

**Step 6: Run all tests**

Run: `.venv/bin/python -m pytest tests/ -v`
Expected: ALL pass (old cascade tests still pass via legacy paths, new tests pass via merged path)

**Step 7: Commit**

```bash
git add src/visulize/work/models.py src/visulize/work/schemas.py src/visulize/work/scheduler.py tests/test_scheduler.py
git commit -m "feat(scheduler): merge extract_skill + abstract_knowledge into extract_knowledge (7→5 stages)"
```

---

## Task 8: Pre-Dispatch Grouping Hints

Add `groups` field to `poll_work` response that clusters pending tasks by `section_index`, so orchestrators know which tasks are logically paired.

**Files:**
- Modify: `src/visulize/work/queue.py` (add `get_groups` method)
- Modify: `src/visulize/server.py` (`_handle_poll_work` includes groups)
- Test: `tests/test_server.py`

**Step 1: Write failing test**

Add to `tests/test_server.py`:

```python
def test_poll_work_includes_groups(self, tmp_path):
    """poll_work should include groups clustering tasks by section_index."""
    store = self._setup(tmp_path)
    job = Job.create(source="test.mp4")
    store.save_job(job)
    queue = WorkQueue(store)

    # Create 2 pairs: analyze+summarize for section 0 and section 1
    queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={}, section_index=0)
    queue.create_task(job.id, TaskType.SUMMARIZE_TRANSCRIPT, context={}, section_index=0)
    queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={}, section_index=1)
    queue.create_task(job.id, TaskType.SUMMARIZE_TRANSCRIPT, context={}, section_index=1)

    result = _handle_poll_work(job.id, 10, store)
    assert "groups" in result
    groups = result["groups"]
    assert "0" in groups
    assert "1" in groups
    assert len(groups["0"]) == 2
    assert len(groups["1"]) == 2
```

**Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_server.py::TestServerHandlers::test_poll_work_includes_groups -v`
Expected: FAIL — result is a list, not a dict with `groups` key

**Step 3: Implement**

Modify `_handle_poll_work` in `src/visulize/server.py` to return a dict:

```python
def _handle_poll_work(
    job_id: str, limit: int, storage: Storage,
    compact: bool = False, claim_timeout_minutes: float = 0,
) -> dict:
    queue = WorkQueue(storage)
    tasks = queue.poll(job_id, limit=limit, claim_timeout_minutes=claim_timeout_minutes)

    if compact:
        task_list = [
            {"id": t.id, "type": t.type.value if hasattr(t.type, "value") else str(t.type),
             "section_index": t.section_index, "status": t.status.value}
            for t in tasks
        ]
    else:
        task_list = [t.to_dict() for t in tasks]

    # Build section-based groups
    groups: dict[str, list[str]] = {}
    for t in tasks:
        if t.section_index is not None:
            key = str(t.section_index)
            if key not in groups:
                groups[key] = []
            groups[key].append(t.id)

    return {"tasks": task_list, "groups": groups}
```

**Important:** This changes `poll_work` from returning `list[dict]` to `dict`. Update the return type annotations on both the handler and MCP tool:

```python
@mcp.tool()
async def poll_work(job_id: str, limit: int = 5, compact: bool = False, claim_timeout_minutes: float = 30) -> dict:
```

**Step 4: Update existing tests that rely on poll_work returning a list**

The existing test `test_handle_poll_and_claim` uses `polled = _handle_poll_work(...)` as a list. Update it:

```python
def test_handle_poll_and_claim(self, tmp_path):
    store = self._setup(tmp_path)
    job = Job.create(source="test.mp4")
    store.save_job(job)
    queue = WorkQueue(store)
    t = queue.create_task(job.id, TaskType.ANALYZE_FRAMES, context={"x": 1})

    result = _handle_poll_work(job.id, 5, store)
    assert len(result["tasks"]) == 1
    assert result["tasks"][0]["id"] == t.id

    claimed = _handle_claim_task(t.id, job.id, store)
    assert claimed["status"] == "claimed"
```

**Step 5: Run all tests**

Run: `.venv/bin/python -m pytest tests/ -v`
Expected: ALL pass

**Step 6: Commit**

```bash
git add src/visulize/server.py tests/test_server.py
git commit -m "feat(server): add section-based grouping hints to poll_work response"
```

---

## Verification

After all 8 tasks are complete:

**Run full test suite:**
```bash
cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/ -v
```
Expected: All tests pass (131 existing + ~25 new ≈ 156 total)

**Re-export stress test job to verify output quality:**
```bash
# Via MCP or direct Python call
```

**Verify the new cascade depth (5 stages) works end-to-end:**
The existing `test_completing_abstract_knowledge_spawns_compile_documents` still passes (legacy path), and the new `test_extract_knowledge_spawns_compile_documents` proves the merged path works.
