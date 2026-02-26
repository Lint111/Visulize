# Abstraction Layer Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Add an `abstract_knowledge` task to the cascade that transforms tool-specific knowledge into engine-agnostic rendering concepts with evidence-linked reference notation.

**Architecture:** New `ABSTRACT_KNOWLEDGE` task type spawned after `extract_skill` completes. The scheduler collects the extract_skill result, all section annotations with keyframe paths, and video metadata into the task context. The agent produces implicit knowledge (techniques, visual targets, compositions) with inline `[S{n}:F{n}]` / `[S{n}:T{mm:ss}]` references.

**Tech Stack:** Python, pytest, existing Visulize work queue infrastructure

---

### Task 1: Add ABSTRACT_KNOWLEDGE to TaskType enum

**Files:**
- Modify: `src/visulize/work/models.py:20-26`

**Step 1: Add the enum value**

In `src/visulize/work/models.py`, add one line to the `TaskType` enum after `EXTRACT_SKILL`:

```python
class TaskType(StrEnum):
    ANALYZE_FRAMES = "analyze_frames"
    SUMMARIZE_TRANSCRIPT = "summarize_transcript"
    OCR_REVIEW = "ocr_review"
    ANNOTATE_SECTION = "annotate_section"
    COMPILE_SUMMARY = "compile_summary"
    EXTRACT_SKILL = "extract_skill"
    ABSTRACT_KNOWLEDGE = "abstract_knowledge"
```

**Step 2: Verify existing tests still pass**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/test_models.py -v`
Expected: All PASS (no behavior changed, just a new enum value)

**Step 3: Commit**

```bash
cd /home/liory/Github/Visulize
git add src/visulize/work/models.py
git commit -m "feat(models): add ABSTRACT_KNOWLEDGE task type"
```

---

### Task 2: Write failing test for scheduler spawning abstract_knowledge

**Files:**
- Modify: `tests/test_scheduler.py`

**Step 1: Write the failing test**

Add to `tests/test_scheduler.py` at the end of `TestScheduler`:

```python
def test_completing_extract_skill_spawns_abstract_knowledge(self, tmp_path):
    store, job, queue, scheduler = self._setup(tmp_path)
    sections = [{"index": 0, "frame_paths": ["/f.png"], "transcript": "hi", "timestamp_range": [0, 5]}]
    scheduler.spawn_initial_tasks(job.id, sections)

    # Drive all tasks through to extract_skill
    for _ in range(15):
        tasks = store.load_tasks(job.id)
        pending_or_claimed = [t for t in tasks if t.status in (TaskStatus.PENDING, TaskStatus.CLAIMED)]
        if not pending_or_claimed:
            break
        for t in pending_or_claimed:
            if t.status == TaskStatus.PENDING:
                queue.claim(t.id, job.id)
            queue.submit_result(t.id, job.id, result={"data": "x"})
            scheduler.evaluate(job.id, t)

    # Now complete extract_skill
    tasks = store.load_tasks(job.id)
    extract = [t for t in tasks if t.type == TaskType.EXTRACT_SKILL][0]
    queue.claim(extract.id, job.id)
    queue.submit_result(extract.id, job.id, result={"skill_name": "Test Skill", "steps": []})
    new = scheduler.evaluate(job.id, extract)

    assert len(new) == 1
    assert new[0].type == TaskType.ABSTRACT_KNOWLEDGE
    # Context should include the extract_skill result and section annotations
    assert "skill" in new[0].context
    assert "sections" in new[0].context
    assert new[0].context["skill"]["skill_name"] == "Test Skill"
```

**Step 2: Run test to verify it fails**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/test_scheduler.py::TestScheduler::test_completing_extract_skill_spawns_abstract_knowledge -v`
Expected: FAIL — scheduler.evaluate doesn't handle EXTRACT_SKILL yet

**Step 3: Commit failing test**

```bash
cd /home/liory/Github/Visulize
git add tests/test_scheduler.py
git commit -m "test(scheduler): add failing test for abstract_knowledge spawning"
```

---

### Task 3: Implement _try_spawn_abstract in scheduler

**Files:**
- Modify: `src/visulize/work/scheduler.py:42-53` (evaluate method)
- Modify: `src/visulize/work/scheduler.py` (add new method at end)

**Step 1: Add the EXTRACT_SKILL case to evaluate()**

In `src/visulize/work/scheduler.py`, modify the `evaluate` method to handle `EXTRACT_SKILL`:

```python
def evaluate(self, job_id: str, completed_task: Task) -> list[Task]:
    """Check if completing this task unblocks new downstream tasks."""
    tasks = self._storage.load_tasks(job_id)
    spawned = []

    if completed_task.type in (TaskType.ANALYZE_FRAMES, TaskType.SUMMARIZE_TRANSCRIPT):
        spawned.extend(self._try_spawn_annotate(job_id, tasks, completed_task.section_index))
    elif completed_task.type == TaskType.ANNOTATE_SECTION:
        spawned.extend(self._try_spawn_compile(job_id, tasks))
    elif completed_task.type == TaskType.COMPILE_SUMMARY:
        spawned.extend(self._try_spawn_extract(job_id, tasks))
    elif completed_task.type == TaskType.EXTRACT_SKILL:
        spawned.extend(self._try_spawn_abstract(job_id, tasks))

    return spawned
```

**Step 2: Add _try_spawn_abstract method**

Add at the end of `scheduler.py`:

```python
def _try_spawn_abstract(self, job_id: str, tasks: list[Task]) -> list[Task]:
    """Spawn abstract_knowledge after extract_skill is done."""
    already_exists = any(t.type == TaskType.ABSTRACT_KNOWLEDGE for t in tasks)
    if already_exists:
        return []
    extract_task = next(
        (t for t in tasks if t.type == TaskType.EXTRACT_SKILL and t.status == TaskStatus.COMPLETED),
        None,
    )
    if not extract_task:
        return []

    # Gather all section annotations for evidence linking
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
        job_id, TaskType.ABSTRACT_KNOWLEDGE,
        depends_on=[extract_task.id],
        context={
            "skill": extract_task.result,
            "sections": sections_with_evidence,
            "video_meta": manifest.get("video_meta", {}),
        },
    )
    return [task]
```

**Step 3: Run the test**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/test_scheduler.py::TestScheduler::test_completing_extract_skill_spawns_abstract_knowledge -v`
Expected: PASS

**Step 4: Run all scheduler tests**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/test_scheduler.py -v`
Expected: All PASS

**Step 5: Commit**

```bash
cd /home/liory/Github/Visulize
git add src/visulize/work/scheduler.py
git commit -m "feat(scheduler): spawn abstract_knowledge after extract_skill completes"
```

---

### Task 4: Update integration test for the new cascade step

**Files:**
- Modify: `tests/test_integration.py`

**Step 1: Extend the integration test**

In `tests/test_integration.py`, replace the section starting at line 103 (`# 7. Complete extract_skill`) through the end of the test with:

```python
        # 7. Complete extract_skill
        tasks4 = _handle_poll_work(job.id, 10, store)
        extract = [t for t in tasks4 if t["type"] == "extract_skill"][0]
        _handle_claim_task(extract["id"], job.id, store)
        r4 = _handle_submit_result(
            extract["id"], job.id, {"skill_name": "Test", "steps": []}, store
        )
        # extract_skill done => abstract_knowledge should spawn
        assert len(r4["spawned_tasks"]) == 1

        # 8. Complete abstract_knowledge
        tasks5 = _handle_poll_work(job.id, 10, store)
        abstract = [t for t in tasks5 if t["type"] == "abstract_knowledge"][0]
        _handle_claim_task(abstract["id"], job.id, store)
        _handle_submit_result(
            abstract["id"], job.id, {"techniques": [], "visual_target": {}}, store
        )

        # 9. Export artifacts
        result = _handle_export_artifacts(job.id, store)
        assert Path(result["files"]["summary"]).name == "summary.md"
        assert Path(result["files"]["instructions"]).name == "instructions.md"
        assert Path(result["files"]["skill"]).name == "skill.md"

        # 10. All tasks should be completed
        all_tasks = store.load_tasks(job.id)
        assert all(t.status == TaskStatus.COMPLETED for t in all_tasks)
        # analyze + summarize + annotate + compile + extract + abstract = 6
        assert len(all_tasks) == 6
```

**Step 2: Run the integration test**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/test_integration.py -v`
Expected: PASS

**Step 3: Commit**

```bash
cd /home/liory/Github/Visulize
git add tests/test_integration.py
git commit -m "test(integration): extend end-to-end test to cover abstract_knowledge cascade step"
```

---

### Task 5: Write test for abstract_knowledge context structure

**Files:**
- Modify: `tests/test_scheduler.py`

**Step 1: Write the test**

Add to `tests/test_scheduler.py`:

```python
def test_abstract_knowledge_context_includes_evidence(self, tmp_path):
    """The abstract_knowledge context should include section keyframes and annotations for evidence linking."""
    store, job, queue, scheduler = self._setup(tmp_path)
    sections = [
        {"index": 0, "frame_paths": ["/frame_000.png", "/frame_001.png"], "transcript": "hello world", "timestamp_range": [0, 10]},
        {"index": 1, "frame_paths": ["/frame_010.png"], "transcript": "goodbye", "timestamp_range": [10, 20]},
    ]
    scheduler.spawn_initial_tasks(job.id, sections)

    # Drive all tasks through to completion
    for _ in range(20):
        tasks = store.load_tasks(job.id)
        pending_or_claimed = [t for t in tasks if t.status in (TaskStatus.PENDING, TaskStatus.CLAIMED)]
        if not pending_or_claimed:
            break
        for t in pending_or_claimed:
            if t.status == TaskStatus.PENDING:
                queue.claim(t.id, job.id)
            queue.submit_result(t.id, job.id, result={"data": "x"})
            scheduler.evaluate(job.id, t)

    # Complete extract_skill
    tasks = store.load_tasks(job.id)
    extract = [t for t in tasks if t.type == TaskType.EXTRACT_SKILL][0]
    queue.claim(extract.id, job.id)
    queue.submit_result(extract.id, job.id, result={"skill_name": "S", "steps": ["a"]})
    new = scheduler.evaluate(job.id, extract)

    abstract = new[0]
    ctx = abstract.context
    # Should have 2 sections with keyframe paths
    assert len(ctx["sections"]) == 2
    assert ctx["sections"][0]["keyframe_paths"] == ["/frame_000.png", "/frame_001.png"]
    assert ctx["sections"][1]["keyframe_paths"] == ["/frame_010.png"]
    # Should carry the skill result
    assert ctx["skill"]["steps"] == ["a"]
```

**Step 2: Run the test**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/test_scheduler.py::TestScheduler::test_abstract_knowledge_context_includes_evidence -v`
Expected: PASS (implementation already handles this from Task 3)

**Step 3: Run full test suite**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/ -v`
Expected: All PASS

**Step 4: Commit**

```bash
cd /home/liory/Github/Visulize
git add tests/test_scheduler.py
git commit -m "test(scheduler): verify abstract_knowledge context includes evidence data"
```

---

### Task 6: Run full test suite and verify green

**Step 1: Run all tests**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/ -v`
Expected: All PASS, total count increased by 2 (new scheduler test + updated integration test)

**Step 2: Verify the cascade visually**

The complete cascade is now:
```
analyze_frames + summarize_transcript (per section)
    → annotate_section (per section)
    → compile_summary (once, all sections)
    → extract_skill (once — explicit knowledge)
    → abstract_knowledge (once — implicit knowledge)
```

No further commits needed if green.
