# Compile Documents Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Add `COMPILE_DOCUMENTS` task type that produces knowledge.md + skill.md from all cascade data, with annotated frame rendering.

**Architecture:** New terminal cascade step spawned after `abstract_knowledge`. The scheduler collects abstract_knowledge result, extract_skill result, compile_summary result, all section data with annotation metadata, and video_meta. A new export module renders both documents and produces annotated frame copies.

**Tech Stack:** Python, pytest, OpenCV (existing `draw_annotations`), existing Visulize work queue

---

### Task 1: Add COMPILE_DOCUMENTS to TaskType enum

**Files:**
- Modify: `src/visulize/work/models.py:20-27`

**Step 1: Add the enum value**

In `src/visulize/work/models.py`, add one line after `ABSTRACT_KNOWLEDGE`:

```python
class TaskType(StrEnum):
    ANALYZE_FRAMES = "analyze_frames"
    SUMMARIZE_TRANSCRIPT = "summarize_transcript"
    OCR_REVIEW = "ocr_review"
    ANNOTATE_SECTION = "annotate_section"
    COMPILE_SUMMARY = "compile_summary"
    EXTRACT_SKILL = "extract_skill"
    ABSTRACT_KNOWLEDGE = "abstract_knowledge"
    COMPILE_DOCUMENTS = "compile_documents"
```

**Step 2: Verify existing tests still pass**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/test_models.py -v`
Expected: All PASS

**Step 3: Commit**

```bash
cd /home/liory/Github/Visulize
git add src/visulize/work/models.py
git commit -m "feat(models): add COMPILE_DOCUMENTS task type"
```

---

### Task 2: Write failing test for scheduler spawning compile_documents

**Files:**
- Modify: `tests/test_scheduler.py`

**Step 1: Write the failing test**

Add to `tests/test_scheduler.py` at the end of `TestScheduler`:

```python
def test_completing_abstract_knowledge_spawns_compile_documents(self, tmp_path):
    store, job, queue, scheduler = self._setup(tmp_path)
    sections = [{"index": 0, "frame_paths": ["/f.png"], "transcript": "hi", "timestamp_range": [0, 5]}]
    scheduler.spawn_initial_tasks(job.id, sections)

    # Drive all tasks through to abstract_knowledge (but don't complete it)
    for _ in range(20):
        tasks = store.load_tasks(job.id)
        pending_or_claimed = [
            t for t in tasks
            if t.status in (TaskStatus.PENDING, TaskStatus.CLAIMED)
            and t.type != TaskType.ABSTRACT_KNOWLEDGE
        ]
        if not pending_or_claimed:
            break
        for t in pending_or_claimed:
            if t.status == TaskStatus.PENDING:
                queue.claim(t.id, job.id)
            queue.submit_result(t.id, job.id, result={"data": "x"})
            scheduler.evaluate(job.id, t)

    # Now complete abstract_knowledge
    tasks = store.load_tasks(job.id)
    abstract = [t for t in tasks if t.type == TaskType.ABSTRACT_KNOWLEDGE][0]
    queue.claim(abstract.id, job.id)
    queue.submit_result(abstract.id, job.id, result={"techniques": ["A"], "visual_target": {}})
    new = scheduler.evaluate(job.id, abstract)

    assert len(new) == 1
    assert new[0].type == TaskType.COMPILE_DOCUMENTS
    ctx = new[0].context
    assert "abstract" in ctx
    assert "skill" in ctx
    assert "summary" in ctx
    assert "sections" in ctx
    assert ctx["abstract"]["techniques"] == ["A"]
```

**Step 2: Run test to verify it fails**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/test_scheduler.py::TestScheduler::test_completing_abstract_knowledge_spawns_compile_documents -v`
Expected: FAIL — scheduler.evaluate doesn't handle ABSTRACT_KNOWLEDGE yet

**Step 3: Commit failing test**

```bash
cd /home/liory/Github/Visulize
git add tests/test_scheduler.py
git commit -m "test(scheduler): add failing test for compile_documents spawning"
```

---

### Task 3: Implement _try_spawn_compile_documents in scheduler

**Files:**
- Modify: `src/visulize/work/scheduler.py:42-56` (evaluate method)
- Modify: `src/visulize/work/scheduler.py` (add new method at end)

**Step 1: Add the ABSTRACT_KNOWLEDGE case to evaluate()**

In `scheduler.py`, add a new elif branch after the EXTRACT_SKILL case:

```python
elif completed_task.type == TaskType.ABSTRACT_KNOWLEDGE:
    spawned.extend(self._try_spawn_compile_documents(job_id, tasks))
```

**Step 2: Add _try_spawn_compile_documents method**

Add at the end of `scheduler.py`:

```python
def _try_spawn_compile_documents(self, job_id: str, tasks: list[Task]) -> list[Task]:
    """Spawn compile_documents after abstract_knowledge is done."""
    already_exists = any(t.type == TaskType.COMPILE_DOCUMENTS for t in tasks)
    if already_exists:
        return []
    abstract_task = next(
        (t for t in tasks if t.type == TaskType.ABSTRACT_KNOWLEDGE and t.status == TaskStatus.COMPLETED),
        None,
    )
    if not abstract_task:
        return []

    extract_task = next(
        (t for t in tasks if t.type == TaskType.EXTRACT_SKILL and t.status == TaskStatus.COMPLETED),
        None,
    )
    compile_task = next(
        (t for t in tasks if t.type == TaskType.COMPILE_SUMMARY and t.status == TaskStatus.COMPLETED),
        None,
    )

    # Gather per-section data from annotate_section results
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
        depends_on=[abstract_task.id],
        context={
            "abstract": abstract_task.result,
            "skill": extract_task.result if extract_task else {},
            "summary": compile_task.result if compile_task else {},
            "sections": sections_data,
            "video_meta": manifest.get("video_meta", {}),
        },
    )
    return [task]
```

**Step 3: Run the test**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/test_scheduler.py::TestScheduler::test_completing_abstract_knowledge_spawns_compile_documents -v`
Expected: PASS

**Step 4: Run all scheduler tests**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/test_scheduler.py -v`
Expected: All PASS

**Step 5: Commit**

```bash
cd /home/liory/Github/Visulize
git add src/visulize/work/scheduler.py
git commit -m "feat(scheduler): spawn compile_documents after abstract_knowledge completes"
```

---

### Task 4: Create export/documents.py

**Files:**
- Create: `src/visulize/export/documents.py`

**Step 1: Write the export module**

Create `src/visulize/export/documents.py`:

```python
"""Compile all cascade data into knowledge.md and skill.md."""

from __future__ import annotations

import re
from pathlib import Path

from visulize.pipeline.annotate import draw_annotations


def _slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9-]", "", re.sub(r"\s+", "-", text.lower().strip()))[:60]


def _render_annotated_frames(sections: list[dict], output_dir: Path) -> dict[str, list[str]]:
    """Render annotations onto keyframes. Returns {section_index: [annotated_paths]}."""
    annotated_dir = output_dir / "annotated"
    annotated_dir.mkdir(exist_ok=True)
    result = {}
    for section in sections:
        idx = section.get("section_index", 0)
        frame_paths = section.get("keyframe_paths", [])
        analysis = section.get("analysis") or {}
        annotations = analysis.get("annotations", [])
        paths = []
        for i, fp in enumerate(frame_paths):
            src = Path(fp)
            if not src.exists() or not annotations:
                paths.append(fp)
                continue
            out = annotated_dir / f"s{idx}_f{i}{src.suffix}"
            try:
                draw_annotations(src, annotations, out)
                paths.append(str(out))
            except Exception:
                paths.append(fp)
        result[idx] = paths
    return result


def compile_knowledge_doc(context: dict, output_dir: Path) -> Path:
    """Write knowledge.md — human reference guide with annotated frame references."""
    output_dir.mkdir(exist_ok=True)
    video_meta = context.get("video_meta", {})
    title = video_meta.get("title", "Video Knowledge Reference")
    summary = context.get("summary", {})
    abstract = context.get("abstract", {})
    sections = context.get("sections", [])

    # Render annotated frames
    annotated = _render_annotated_frames(sections, output_dir)

    lines = [
        f"# {title}",
        "",
        f"**Source:** {video_meta.get('url', 'Local file')}",
        "",
        "## Overview",
        "",
        summary.get("compiled_summary", "") if isinstance(summary, dict) else str(summary),
        "",
    ]

    # Techniques from abstract_knowledge
    techniques = abstract.get("techniques", [])
    if techniques:
        lines.append("## Techniques")
        lines.append("")
        for i, tech in enumerate(techniques):
            if isinstance(tech, dict):
                name = tech.get("name", f"Technique {i + 1}")
                desc = tech.get("description", "")
                params = tech.get("parameters", {})
                lines.append(f"### {i + 1}. {name}")
                lines.append("")
                if desc:
                    lines.append(desc)
                    lines.append("")
                if params:
                    lines.append("**Parameters:**")
                    for k, v in params.items():
                        lines.append(f"- `{k}`: {v}")
                    lines.append("")
            else:
                lines.append(f"### {i + 1}. {tech}")
                lines.append("")

    # Per-section evidence
    lines.append("## Sections")
    lines.append("")
    for section in sections:
        idx = section.get("section_index", 0)
        analysis = section.get("analysis") or {}
        summary_data = section.get("summary") or {}
        annotations_result = section.get("annotations") or {}

        lines.append(f"### Section {idx}")
        lines.append("")

        # Summary text
        if isinstance(summary_data, dict) and summary_data.get("text"):
            lines.append(summary_data["text"])
            lines.append("")
        elif isinstance(summary_data, str) and summary_data:
            lines.append(summary_data)
            lines.append("")

        # Analysis description
        if isinstance(analysis, dict) and analysis.get("description"):
            lines.append(f"**Visual:** {analysis['description']}")
            lines.append("")

        # Annotated frame references
        section_frames = annotated.get(idx, section.get("keyframe_paths", []))
        for j, fp in enumerate(section_frames):
            lines.append(f"![S{idx}:F{j}]({fp})")
        if section_frames:
            lines.append("")

    path = output_dir / "knowledge.md"
    path.write_text("\n".join(lines))
    return path


def compile_skill_doc(context: dict, output_dir: Path) -> Path:
    """Write skill.md — agent cookbook in Claude Code skill format."""
    output_dir.mkdir(exist_ok=True)
    video_meta = context.get("video_meta", {})
    title = video_meta.get("title", "Extracted Skill")
    slug = _slugify(title)
    skill = context.get("skill", {})
    abstract = context.get("abstract", {})
    summary = context.get("summary", {})
    sections = context.get("sections", [])

    skill_name = skill.get("skill_name", title)
    steps = skill.get("steps", [])
    techniques = abstract.get("techniques", [])

    lines = [
        "---",
        f"name: {slug}",
        f"description: {skill_name} — extracted from video tutorial",
        "---",
        "",
        f"# {skill_name}",
        "",
        "## Summary",
        "",
        summary.get("compiled_summary", "No summary available.") if isinstance(summary, dict) else str(summary),
        "",
    ]

    # Techniques (engine-agnostic)
    if techniques:
        lines.append("## Techniques")
        lines.append("")
        for tech in techniques:
            if isinstance(tech, dict):
                lines.append(f"- **{tech.get('name', '?')}**: {tech.get('description', '')}")
            else:
                lines.append(f"- {tech}")
        lines.append("")

    # Workflow steps
    if steps:
        lines.append("## Steps")
        lines.append("")
        for i, step in enumerate(steps):
            if isinstance(step, dict):
                desc = step.get("description", step.get("action", str(step)))
                evidence = step.get("evidence", "")
                lines.append(f"{i + 1}. {desc}")
                if evidence:
                    lines.append(f"   > Evidence: {evidence}")
            else:
                lines.append(f"{i + 1}. {step}")
        lines.append("")

    # Evidence reference
    lines.append("## Evidence")
    lines.append("")
    for section in sections:
        idx = section.get("section_index", 0)
        frame_paths = section.get("keyframe_paths", [])
        for j, fp in enumerate(frame_paths):
            lines.append(f"- `[S{idx}:F{j}]` — {fp}")
    lines.append("")

    lines.append("## Source")
    lines.append("")
    lines.append(f"- Video: {video_meta.get('url', 'Local file')}")
    lines.append("")

    path = output_dir / "skill.md"
    path.write_text("\n".join(lines))
    return path
```

**Step 2: Write a basic test for the export functions**

Create `tests/test_documents.py`:

```python
"""Tests for document compilation."""

from visulize.export.documents import compile_knowledge_doc, compile_skill_doc


class TestCompileDocuments:
    def test_knowledge_doc_basic(self, tmp_path):
        context = {
            "video_meta": {"title": "Test Video", "url": "https://example.com"},
            "summary": {"compiled_summary": "Overview text"},
            "abstract": {"techniques": [{"name": "Scatter", "description": "Distributes instances"}]},
            "skill": {},
            "sections": [
                {
                    "section_index": 0,
                    "keyframe_paths": ["/f0.png"],
                    "analysis": {"description": "Shows node graph"},
                    "summary": {"text": "Section about nodes"},
                    "annotations": {},
                },
            ],
        }
        path = compile_knowledge_doc(context, tmp_path / "output")
        assert path.exists()
        text = path.read_text()
        assert "Test Video" in text
        assert "Overview text" in text
        assert "Scatter" in text
        assert "Section 0" in text

    def test_skill_doc_basic(self, tmp_path):
        context = {
            "video_meta": {"title": "Test Tutorial", "url": "https://example.com"},
            "summary": {"compiled_summary": "Summary text"},
            "abstract": {"techniques": [{"name": "Scatter", "description": "Distributes"}]},
            "skill": {"skill_name": "Grass Setup", "steps": ["Create plane", "Add scatter"]},
            "sections": [
                {"section_index": 0, "keyframe_paths": ["/f0.png"], "analysis": {}, "summary": {}, "annotations": {}},
            ],
        }
        path = compile_skill_doc(context, tmp_path / "output")
        assert path.exists()
        text = path.read_text()
        assert "Grass Setup" in text
        assert "Create plane" in text
        assert "Scatter" in text
        assert "[S0:F0]" in text

    def test_knowledge_doc_empty_context(self, tmp_path):
        """Handles missing/empty data gracefully."""
        context = {}
        path = compile_knowledge_doc(context, tmp_path / "output")
        assert path.exists()

    def test_skill_doc_empty_context(self, tmp_path):
        """Handles missing/empty data gracefully."""
        context = {}
        path = compile_skill_doc(context, tmp_path / "output")
        assert path.exists()
```

**Step 3: Run the tests**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/test_documents.py -v`
Expected: All PASS

**Step 4: Commit**

```bash
cd /home/liory/Github/Visulize
git add src/visulize/export/documents.py tests/test_documents.py
git commit -m "feat(export): add compile_knowledge_doc and compile_skill_doc for COMPILE_DOCUMENTS"
```

---

### Task 5: Update _handle_export_artifacts to use COMPILE_DOCUMENTS

**Files:**
- Modify: `src/visulize/server.py:118-157`

**Step 1: Update the export handler**

Replace `_handle_export_artifacts` in `server.py`:

```python
def _handle_export_artifacts(job_id: str, storage: Storage) -> dict:
    job_dir = storage.get_job_dir(job_id)
    output_dir = job_dir / "output"
    output_dir.mkdir(exist_ok=True)

    tasks = storage.load_tasks(job_id)

    # Prefer COMPILE_DOCUMENTS if available (new cascade)
    compile_docs_task = next(
        (t for t in tasks if t.type == TaskType.COMPILE_DOCUMENTS and t.status == TaskStatus.COMPLETED),
        None,
    )
    if compile_docs_task:
        from visulize.export.documents import compile_knowledge_doc, compile_skill_doc
        ctx = compile_docs_task.context
        knowledge_path = compile_knowledge_doc(ctx, output_dir)
        skill_path = compile_skill_doc(ctx, output_dir)
        return {
            "files": {
                "summary": str(knowledge_path),
                "instructions": str(knowledge_path),
                "skill": str(skill_path),
            }
        }

    # Fallback: legacy export from compile_summary
    manifest = storage.load_manifest(job_id) or {}
    video_meta = manifest.get("video_meta", {})

    compile_task = next(
        (t for t in tasks if t.type == TaskType.COMPILE_SUMMARY and t.status == TaskStatus.COMPLETED),
        None,
    )
    sections_data = compile_task.context.get("sections", []) if compile_task else []
    summary_text = ""
    if compile_task and compile_task.result:
        summary_text = compile_task.result.get("compiled_summary", "")

    summary_path = compile_summary(sections_data, video_meta, output_dir / "summary.md")
    instructions_path = compile_instructions(sections_data, video_meta, output_dir / "instructions.md")
    skill_path = compile_skill(sections_data, video_meta, summary_text, output_dir / "skill.md")

    return {
        "files": {
            "summary": str(summary_path),
            "instructions": str(instructions_path),
            "skill": str(skill_path),
        }
    }
```

**Step 2: Run existing export tests (integration)**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/test_integration.py -v`
Expected: PASS (falls through to legacy path since integration test doesn't complete compile_documents yet)

**Step 3: Commit**

```bash
cd /home/liory/Github/Visulize
git add src/visulize/server.py
git commit -m "feat(server): use COMPILE_DOCUMENTS data in export_artifacts with legacy fallback"
```

---

### Task 6: Update integration test for 7-task cascade

**Files:**
- Modify: `tests/test_integration.py`

**Step 1: Extend the integration test**

In `tests/test_integration.py`, replace from line 113 (`# 8. Complete abstract_knowledge`) through end of test with:

```python
        # 8. Complete abstract_knowledge
        tasks5 = _handle_poll_work(job.id, 10, store)
        abstract = [t for t in tasks5 if t["type"] == "abstract_knowledge"][0]
        _handle_claim_task(abstract["id"], job.id, store)
        r5 = _handle_submit_result(
            abstract["id"], job.id, {"techniques": [], "visual_target": {}}, store
        )
        # abstract_knowledge done => compile_documents should spawn
        assert len(r5["spawned_tasks"]) == 1

        # 9. Complete compile_documents
        tasks6 = _handle_poll_work(job.id, 10, store)
        compile_doc = [t for t in tasks6 if t["type"] == "compile_documents"][0]
        _handle_claim_task(compile_doc["id"], job.id, store)
        _handle_submit_result(
            compile_doc["id"], job.id, {"documents": ["knowledge.md", "skill.md"]}, store
        )

        # 10. Export artifacts
        result = _handle_export_artifacts(job.id, store)
        assert Path(result["files"]["summary"]).name in ("summary.md", "knowledge.md")
        assert Path(result["files"]["skill"]).name == "skill.md"

        # 11. All tasks should be completed
        all_tasks = store.load_tasks(job.id)
        assert all(t.status == TaskStatus.COMPLETED for t in all_tasks)
        # analyze + summarize + annotate + compile + extract + abstract + compile_documents = 7
        assert len(all_tasks) == 7
```

**Step 2: Run the integration test**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/test_integration.py -v`
Expected: PASS

**Step 3: Commit**

```bash
cd /home/liory/Github/Visulize
git add tests/test_integration.py
git commit -m "test(integration): extend end-to-end test to cover compile_documents cascade step"
```

---

### Task 7: Run full test suite and verify green

**Step 1: Run all tests**

Run: `cd /home/liory/Github/Visulize && .venv/bin/python -m pytest tests/ -v`
Expected: All PASS

**Step 2: Verify the cascade**

The complete cascade is now:
```
analyze_frames + summarize_transcript (per section)
    -> annotate_section (per section)
    -> compile_summary (once, all sections)
    -> extract_skill (once — explicit knowledge)
    -> abstract_knowledge (once — implicit knowledge)
    -> compile_documents (once — final output documents)
```

No further commits needed if green.
