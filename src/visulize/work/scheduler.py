"""Dependency graph — spawns downstream tasks when dependencies complete."""

from __future__ import annotations

import json
import logging

from visulize.storage import Storage
from visulize.topic_index import TopicIndex
from visulize.operation_index import OperationIndex
from visulize.work.queue import WorkQueue
from visulize.work.models import JobStatus, Task, TaskType, TaskStatus
from visulize.work.schemas import is_shader_graph

logger = logging.getLogger("visulize.scheduler")


def _apply_frame_selection(section: dict, selected_frames: list[dict]) -> dict:
    """Prune section keyframe_paths based on agent frame selection."""
    paths = section.get("keyframe_paths", [])
    if not selected_frames or not paths:
        return section

    kept_indices = {
        s["frame_index"] for s in selected_frames
        if s.get("keep", True) and s["frame_index"] < len(paths)
    }

    if not kept_indices:
        kept_indices = {0}

    pruned = [p for i, p in enumerate(paths) if i in kept_indices]
    result = dict(section)
    result["keyframe_paths"] = pruned
    return result


def _redistribute_frames(sub_sections: list[dict], parent_frames: list[str]) -> None:
    """Distribute parent keyframes across sub-sections that lack their own.

    When a refine_scenes agent doesn't propagate frame_paths to sub-sections,
    this evenly distributes the parent chunk's frames.  Modifies sub-sections
    in place.  Sub-sections that already have frames are left untouched;
    only empty ones receive frames from the parent pool.
    """
    if not parent_frames:
        return

    # Find which sub-sections need frames
    empty_indices = [i for i, s in enumerate(sub_sections) if not s.get("frame_paths")]
    if not empty_indices:
        return  # All sub-sections already have frames

    n_subs = len(sub_sections)
    n_frames = len(parent_frames)

    if not any(s.get("frame_paths") for s in sub_sections):
        # No sub-section has frames — full redistribution across all
        if n_subs <= n_frames:
            for i, sub in enumerate(sub_sections):
                start = i * n_frames // n_subs
                end = (i + 1) * n_frames // n_subs
                sub["frame_paths"] = parent_frames[start:end]
        else:
            for i, sub in enumerate(sub_sections):
                if i < n_frames:
                    sub["frame_paths"] = [parent_frames[i]]
                else:
                    sub["frame_paths"] = []
    else:
        # Partial — only fill empty sub-sections with nearest proportional frame
        for i in empty_indices:
            frame_idx = min(i * n_frames // n_subs, n_frames - 1)
            sub_sections[i]["frame_paths"] = [parent_frames[frame_idx]]


_TRIM_RULES: dict[str, set[str]] = {
    TaskType.COMPILE_SUMMARY: {
        "analysis.frame_descriptions", "analysis.selected_frames",
        "analysis.annotations", "keyframe_paths",
    },
    TaskType.EXTRACT_KNOWLEDGE: {
        "analysis.frame_descriptions", "analysis.selected_frames",
        "analysis.annotations", "keyframe_paths",
    },
    TaskType.COMPILE_DOCUMENTS: {
        "analysis.frame_descriptions", "analysis.selected_frames",
    },
    TaskType.DISTILL_CHUNK: {
        "analysis.frame_descriptions", "analysis.selected_frames",
        "analysis.annotations", "keyframe_paths",
    },
}


def _trim_section(section: dict, task_type: str) -> dict:
    """Remove unnecessary fields from a section dict based on the consuming task type."""
    rules = _TRIM_RULES.get(task_type)
    if not rules:
        return section
    result = dict(section)
    for rule in rules:
        if "." in rule:
            parent, child = rule.split(".", 1)
            if parent in result and isinstance(result[parent], dict):
                result[parent] = {k: v for k, v in result[parent].items() if k != child}
        else:
            result.pop(rule, None)
    return result


# Stages that can be regenerated after a job finished (e.g. after a prompt change).
RERUNNABLE_STAGES: tuple[TaskType, ...] = (
    TaskType.EXTRACT_EQUATIONS,
    TaskType.EXTRACT_KNOWLEDGE,
    TaskType.EXTRACT_OPERATIONS,
    TaskType.CONSOLIDATE_OPERATIONS,
    TaskType.COMPILE_DOCUMENTS,
)

# Stages whose task context is built from another stage's result. Not every such
# link is recorded in depends_on (consolidate_operations depends on the section
# tasks but embeds extract_knowledge's skill tree), so reruns follow this map too.
_STAGE_CONSUMERS: dict[TaskType, tuple[TaskType, ...]] = {
    TaskType.EXTRACT_KNOWLEDGE: (
        TaskType.EXTRACT_OPERATIONS,
        TaskType.CONSOLIDATE_OPERATIONS,
        TaskType.COMPILE_DOCUMENTS,
    ),
    TaskType.EXTRACT_OPERATIONS: (TaskType.COMPILE_DOCUMENTS,),
    TaskType.CONSOLIDATE_OPERATIONS: (TaskType.COMPILE_DOCUMENTS,),
}


def _with_dependents(tasks: list[Task], ids: set[str]) -> set[str]:
    """*ids* plus every task whose depends_on reaches one of them."""
    ids = set(ids)
    grew = True
    while grew:
        grew = False
        for t in tasks:
            if t.id not in ids and ids.intersection(t.depends_on or []):
                ids.add(t.id)
                grew = True
    return ids


def rerun_task_ids(tasks: list[Task], stage: TaskType) -> set[str]:
    """IDs of the tasks a rerun of *stage* replaces: the stage and everything built on it."""
    stages = {stage}
    pending = [stage]
    while pending:
        for consumer in _STAGE_CONSUMERS.get(pending.pop(), ()):
            if consumer not in stages:
                stages.add(consumer)
                pending.append(consumer)
    return _with_dependents(tasks, {t.id for t in tasks if t.type in stages})


# Per-section stages built on a section's frames. annotate_section and
# extract_equations record only the task that triggered them in depends_on
# (usually summarize_transcript), so a frame rerun selects them by section.
_SECTION_FRAME_STAGES = frozenset({
    TaskType.ANALYZE_FRAMES,
    TaskType.ANNOTATE_SECTION,
    TaskType.ANALYZE_NODE_GRAPH,
    TaskType.EXTRACT_CODE_BLOCKS,
    TaskType.EXTRACT_EQUATIONS,
    TaskType.DERIVE_SHADER_MATH,
    TaskType.GENERATE_VARIANTS,
    TaskType.ANALYZE_VARIANT,
    TaskType.EXTRACT_SECTION_OPERATIONS,
})

# Job-wide stages that read every section's results.
_JOB_WIDE_STAGES = frozenset({
    TaskType.CONSOLIDATE_TOPICS,
    TaskType.DISTILL_CHUNK,
    TaskType.COMPILE_SUMMARY,
    TaskType.EXTRACT_KNOWLEDGE,
    TaskType.EXTRACT_OPERATIONS,
    TaskType.CONSOLIDATE_OPERATIONS,
    TaskType.COMPILE_DOCUMENTS,
    TaskType.EXTRACT_SKILL,
    TaskType.ABSTRACT_KNOWLEDGE,
})

# Every job-wide stage reads the equations through the enriched sections.
_STAGE_CONSUMERS[TaskType.EXTRACT_EQUATIONS] = tuple(sorted(_JOB_WIDE_STAGES))

# Per-section tasks that run beside annotate_section and feed the job-wide
# stages. Those stages wait for them, or they would compile without them.
_SECTION_SIDE_STAGES = frozenset({
    TaskType.ANALYZE_NODE_GRAPH,
    TaskType.EXTRACT_CODE_BLOCKS,
    TaskType.EXTRACT_EQUATIONS,
    TaskType.DERIVE_SHADER_MATH,
})

# The two per-section stages annotate_section is built on.
_SECTION_INPUT_STAGES = frozenset({TaskType.ANALYZE_FRAMES, TaskType.SUMMARIZE_TRANSCRIPT})


def _is_text_equation_task(task: Task) -> bool:
    """True for extract_equations spawned from the transcript, False for on-screen ones."""
    return (task.context or {}).get("source") == "text"


def merge_equation_results(results: list) -> dict:
    """Merge one section's extract_equations results into one.

    A section can have both an on-screen and a transcript extraction. Pass the
    on-screen result first: an equation both found is kept once, in that form.
    """
    equations: list = []
    seen: set[str] = set()
    summaries: list[str] = []
    for result in results:
        if not isinstance(result, dict):
            continue
        items = result.get("equations", result.get("formulas", []))
        for eq in items if isinstance(items, list) else []:
            key = "".join(str(eq.get("latex", "")).split()) if isinstance(eq, dict) else ""
            if key and key in seen:
                continue
            if key:
                seen.add(key)
            equations.append(eq)
        summary = result.get("summary")
        if isinstance(summary, str) and summary.strip() and summary not in summaries:
            summaries.append(summary)
    return {"equations": equations, "summary": " ".join(summaries)}


def equations_by_section(tasks: list[Task]) -> dict[int, dict]:
    """Completed extract_equations results by section, on-screen and transcript merged."""
    grouped: dict[int, list[Task]] = {}
    for t in tasks:
        if (t.type == TaskType.EXTRACT_EQUATIONS and t.status == TaskStatus.COMPLETED
                and t.result and t.section_index is not None):
            grouped.setdefault(t.section_index, []).append(t)
    return {
        si: merge_equation_results([t.result for t in sorted(group, key=_is_text_equation_task)])
        for si, group in grouped.items()
    }


def frame_rerun_task_ids(tasks: list[Task], section_indices) -> set[str]:
    """IDs of the tasks replaced when *section_indices* get new keyframes.

    That is each section's frame-built tasks, every job-wide stage, and
    whatever depends on those. summarize_transcript and the other sections'
    tasks are kept.
    """
    sections = set(section_indices)
    ids = {
        t.id for t in tasks
        if t.type in _JOB_WIDE_STAGES
        or (t.type in _SECTION_FRAME_STAGES and t.section_index in sections)
    }
    return _with_dependents(tasks, ids)


class Scheduler:
    def __init__(self, queue: WorkQueue, storage: Storage):
        self._queue = queue
        self._storage = storage

    def respawn_stage(self, job_id: str, stage: TaskType) -> list[Task]:
        """Create *stage*'s task again from its completed inputs.

        The caller removes the previous tasks first (see rerun_task_ids); the
        spawners refuse to duplicate a stage that still exists. Downstream stages
        then cascade as usual when the new task completes.
        """
        tasks = self._storage.load_tasks(job_id)
        if stage == TaskType.EXTRACT_EQUATIONS:
            # On-screen extraction from each analyzed section, transcript extraction
            # from each summary; the job-wide stages cascade once they complete.
            spawned: list[Task] = []
            for t in sorted(tasks, key=lambda t: t.section_index or 0):
                if t.status != TaskStatus.COMPLETED:
                    continue
                if t.type == TaskType.ANALYZE_FRAMES:
                    new = self._try_spawn_equation_extraction(job_id, tasks, t)
                elif t.type == TaskType.SUMMARIZE_TRANSCRIPT:
                    new = self._try_spawn_text_equation_extraction(job_id, tasks, t)
                else:
                    continue
                spawned.extend(new)
                tasks.extend(new)
            return spawned
        if stage == TaskType.EXTRACT_KNOWLEDGE:
            return self._try_spawn_extract_knowledge(job_id, tasks)
        if stage == TaskType.EXTRACT_OPERATIONS:
            return self._try_spawn_extract_operations(job_id, tasks)
        if stage == TaskType.CONSOLIDATE_OPERATIONS:
            return self._try_spawn_consolidate_operations(job_id, tasks)
        if stage == TaskType.COMPILE_DOCUMENTS:
            return (
                self._try_spawn_compile_documents_from_consolidated_ops(job_id, tasks)
                or self._try_spawn_compile_documents_from_operations(job_id, tasks)
            )
        raise ValueError(f"Stage {stage.value} cannot be rerun")

    def respawn_visual_sections(
        self, job_id: str, frames_by_section: dict[int, list[str]],
    ) -> list[Task]:
        """Spawn analyze_frames again for sections that have new keyframes.

        The caller removes the replaced tasks first (see frame_rerun_task_ids).
        Each section reuses its completed summarize_transcript; annotate,
        equations and the job-wide stages cascade from the new analyses.
        """
        tasks = self._storage.load_tasks(job_id)
        summaries = {
            t.section_index: t for t in tasks
            if t.type == TaskType.SUMMARIZE_TRANSCRIPT and t.status == TaskStatus.COMPLETED
        }
        sections = []
        for idx in sorted(frames_by_section):
            summary = summaries.get(idx)
            if summary is None or not frames_by_section[idx]:
                continue
            sections.append({
                "index": idx,
                "keyframe_paths": frames_by_section[idx],
                "transcript": summary.context.get("transcript", ""),
                "timestamp_range": summary.context.get("timestamp_range", []),
            })
        self._rebuild_topic_index(job_id, tasks)
        return self.spawn_visual_tasks(job_id, sections)

    def _rebuild_topic_index(self, job_id: str, tasks: list[Task]) -> None:
        """Rebuild the topic index from the tasks still in the work log."""
        idx = TopicIndex()
        for t in tasks:
            if t.status == TaskStatus.COMPLETED and t.result and t.type in (
                TaskType.ANALYZE_FRAMES,
                TaskType.SUMMARIZE_TRANSCRIPT,
                TaskType.ANNOTATE_SECTION,
                TaskType.ANALYZE_VARIANT,
            ):
                idx.extract_and_add(t.result, task_id=t.id, section_index=t.section_index or 0)
        self._storage.save_topic_index(job_id, idx)

    def _build_sections_data(
        self,
        annotate_tasks: list[Task],
        include_timestamp: bool = False,
        job_id: str | None = None,
    ) -> list[dict]:
        """Build sections_data list from completed annotate_section tasks.

        When ``job_id`` is provided, each entry is enriched with the
        ``source_ref`` from the job manifest so downstream export can
        format references appropriately for the source type (video
        timestamps vs. article line numbers vs. PDF pages).
        """
        source_refs_by_index: dict[int, dict] = {}
        if job_id is not None:
            try:
                manifest = self._storage.load_manifest(job_id) or {}
                for sec in manifest.get("sections", []) or []:
                    idx = sec.get("index", sec.get("section_index"))
                    ref = sec.get("source_ref")
                    if idx is not None and ref:
                        source_refs_by_index[idx] = ref
            except Exception:  # manifest optional; don't break scheduling
                pass

        sections = []
        for at in sorted(annotate_tasks, key=lambda t: t.section_index or 0):
            entry = {
                "section_index": at.section_index,
                "keyframe_paths": at.context.get("frame_paths", []),
                "analysis": at.context.get("analysis"),
                "summary": at.context.get("summary"),
                "annotations": at.result,
            }
            if at.section_index in source_refs_by_index:
                entry["source_ref"] = source_refs_by_index[at.section_index]
            if include_timestamp:
                summary = at.context.get("summary")
                if isinstance(summary, dict):
                    entry["timestamp_range"] = summary.get("timestamp_range")
            sections.append(entry)
        return sections

    def _enrich_sections(self, sections_data: list[dict], tasks: list[Task]) -> list[dict]:
        """Merge node_graph, variant, and section_operations digests into sections."""
        node_graphs: dict[int, dict] = {}
        variants_by_section: dict[int, list[dict]] = {}
        section_ops: dict[int, dict] = {}
        code_blocks: dict[int, dict] = {}
        equations = equations_by_section(tasks)

        for t in tasks:
            if t.status != TaskStatus.COMPLETED or not t.result:
                continue
            si = t.section_index
            if si is None:
                continue
            if t.type == TaskType.ANALYZE_NODE_GRAPH:
                node_graphs[si] = t.result
            elif t.type == TaskType.ANALYZE_VARIANT:
                findings = t.result.get("findings", {})
                variants_by_section.setdefault(si, []).append({
                    "variant_type": t.context.get("variant_type", ""),
                    "variant_path": t.context.get("variant_path", ""),
                    "description": t.result.get("description", findings.get("detail_notes", "")),
                    "key_observations": t.result.get("key_observations", findings.get("techniques_observed", [])),
                    "importance": t.result.get("importance", 3),
                    "ui_elements": findings.get("ui_elements", []),
                })
            elif t.type == TaskType.EXTRACT_SECTION_OPERATIONS:
                ops = t.result.get("operations", [])
                seq = t.result.get("sequence", {})
                section_ops[si] = {
                    "operation_count": len(ops),
                    "operation_names": [o.get("name", "") for o in ops[:10]],
                    "sequence_name": seq.get("name", ""),
                    "step_count": len(seq.get("steps", [])),
                }
            elif t.type == TaskType.EXTRACT_CODE_BLOCKS:
                code_blocks[si] = t.result

        enriched = []
        for s in sections_data:
            si = s.get("section_index")
            entry = dict(s)
            if si in node_graphs:
                entry["node_graph"] = node_graphs[si]
            if si in variants_by_section:
                entry["variant_findings"] = variants_by_section[si]
            if si in section_ops:
                entry["operations_digest"] = section_ops[si]
            if si in code_blocks:
                entry["code_blocks"] = code_blocks[si]
            if si in equations:
                entry["equations"] = equations[si]
            enriched.append(entry)
        return enriched

    def _update_topic_index(self, job_id: str, completed_task: Task) -> None:
        """Update the per-job topic index with techniques from the completed task."""
        if completed_task.type not in (
            TaskType.ANALYZE_FRAMES,
            TaskType.SUMMARIZE_TRANSCRIPT,
            TaskType.ANNOTATE_SECTION,
            TaskType.ANALYZE_VARIANT,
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

    def spawn_initial_tasks(
        self, job_id: str, sections: list[dict], *, text_only: bool = False,
    ) -> list[Task]:
        """Create initial per-section tasks.

        When *text_only* is True (progressive pipeline Phase 1), only
        SUMMARIZE_TRANSCRIPT tasks are created — ANALYZE_FRAMES is deferred
        until high-res keyframes are available in Phase 2.
        """
        created = []
        for section in sections:
            idx = section["index"]
            if not text_only:
                t_analyze = self._queue.create_task(
                    job_id, TaskType.ANALYZE_FRAMES,
                    section_index=idx,
                    context={
                        "frame_paths": section["frame_paths"],
                        "transcript": section["transcript"],
                        "section_index": idx,
                        "timestamp_range": section["timestamp_range"],
                    },
                    agent_model=self._get_model_for_type(job_id, TaskType.ANALYZE_FRAMES),
                )
                created.append(t_analyze)
            t_summarize = self._queue.create_task(
                job_id, TaskType.SUMMARIZE_TRANSCRIPT,
                section_index=idx,
                context={
                    "transcript": section["transcript"],
                    "section_index": idx,
                    "timestamp_range": section["timestamp_range"],
                },
                agent_model=self._get_model_for_type(job_id, TaskType.SUMMARIZE_TRANSCRIPT),
            )
            created.append(t_summarize)
        return created

    def spawn_visual_tasks(self, job_id: str, sections: list[dict]) -> list[Task]:
        """Spawn ANALYZE_FRAMES tasks for sections that have keyframe_paths.

        Used by the progressive pipeline Phase 2 to unlock visual analysis
        as high-res chunks become available.
        """
        analyzed = {
            t.section_index for t in self._storage.load_tasks(job_id)
            if t.type == TaskType.ANALYZE_FRAMES
        }
        created = []
        for section in sections:
            kf = section.get("keyframe_paths", [])
            idx = section["index"]
            if not kf or idx in analyzed:  # analyzed: spawned before an interrupted run resumed
                continue
            t = self._queue.create_task(
                job_id, TaskType.ANALYZE_FRAMES,
                section_index=idx,
                context={
                    "frame_paths": kf,
                    "transcript": section.get("transcript", ""),
                    "section_index": idx,
                    "timestamp_range": section.get("timestamp_range", []),
                },
                agent_model=self._get_model_for_type(job_id, TaskType.ANALYZE_FRAMES),
            )
            created.append(t)
        return created

    def _frames_pending(self, job_id: str, section_index: int | None = None) -> bool:
        """Whether the download pipeline still owes frames to this section (or to any)."""
        job = self._storage.load_job(job_id)
        if job is None or job.status == JobStatus.READY or not job.highres_chunks:
            return False
        waiting = set(range(job.highres_chunks.get("total", 0))) - set(job.highres_chunks.get("ready") or [])
        return bool(waiting) if section_index is None else section_index in waiting

    def release_sections(self, job_id: str, section_indices: list[int]) -> list[Task]:
        """Continue sections whose frame extraction has just been marked done.

        A section that got no frames has no analyze_frames task to trigger its
        annotation, so a summary that completed earlier is picked up here.
        """
        spawned: list[Task] = []
        with self._storage.job_lock(job_id):
            for idx in section_indices:
                spawned.extend(self._try_spawn_annotate(job_id, self._storage.load_tasks(job_id), idx))
            spawned.extend(self._try_spawn_compile(job_id, self._storage.load_tasks(job_id)))
        return spawned

    def respawn_lost_section_tasks(self, job_id: str) -> list[Task]:
        """Create the per-section tasks that are missing although their inputs exist.

        Covers an analyzed section without a summary task, a section with both
        results but no annotation, and an annotation without its operations. The
        caller removes the job-wide stages first; they cascade again at the end.
        """
        tasks = self._storage.load_tasks(job_id)
        summarized = {t.section_index for t in tasks if t.type == TaskType.SUMMARIZE_TRANSCRIPT}
        spawned: list[Task] = []
        for t in tasks:
            if t.type == TaskType.ANALYZE_FRAMES and t.section_index not in summarized:
                summarized.add(t.section_index)
                spawned.extend(self.spawn_initial_tasks(job_id, [{
                    "index": t.section_index,
                    "transcript": t.context.get("transcript", ""),
                    "timestamp_range": t.context.get("timestamp_range", []),
                }], text_only=True))
        known = tasks + spawned  # kept up to date here: a long job's work log takes seconds to load
        for t in tasks:
            if t.status != TaskStatus.COMPLETED:
                continue
            if t.type == TaskType.SUMMARIZE_TRANSCRIPT:
                new = self._try_spawn_annotate(job_id, known, t.section_index)
            elif t.type == TaskType.ANNOTATE_SECTION:
                new = self._try_spawn_extract_section_operations(job_id, known, t)
            else:
                continue
            spawned.extend(new)
            known.extend(new)
        if spawned:
            self._rebuild_topic_index(job_id, known)
            # Only operations were missing: no annotation is left to start the job-wide stages.
            spawned.extend(self._try_spawn_compile(job_id, known))
        return spawned

    def _spawn_from_refined(self, job_id: str, refine_task: Task) -> list[Task]:
        """Spawn analyze + summarize pairs from REFINE_SCENES result.

        Handles two common agent issues:
        - Empty frame_paths in sub-sections: redistributes the parent chunk's
          keyframes evenly across sub-sections.
        - Empty transcript sub-sections: skips them entirely to avoid
          wasted downstream work.
        """
        result = refine_task.result or {}
        sub_sections = result.get("sections", [])
        if not sub_sections:
            return []

        chunk_index = refine_task.context.get("chunk_index", refine_task.section_index or 0)
        parent_frames = refine_task.context.get("frame_paths", [])

        # Filter out empty sub-sections (no transcript = pipeline artifact)
        non_empty = [s for s in sub_sections if s.get("transcript", "").strip()]
        if not non_empty:
            non_empty = sub_sections  # Keep all if everything is empty

        # Auto-redistribute parent frames when agents don't propagate them
        _redistribute_frames(non_empty, parent_frames)

        # Materialize sub-section directories on disk
        job_dir = self._storage.get_job_dir(job_id)
        video_path = self._storage.get_video_path(job_id)

        created = []
        for i, sub in enumerate(non_empty):
            section_index = chunk_index * 100 + i
            sub_frames = sub.get("frame_paths", [])
            ts_range = sub.get("timestamp_range", [])

            # Try to materialize physical sub-section directory
            try:
                from visulize.pipeline.materialize import materialize_subsection
                mat = materialize_subsection(
                    job_dir, chunk_index, i, sub_frames, ts_range, video_path,
                )
                sub_frames = mat["frame_paths"]
            except Exception as exc:
                logger.warning(
                    "Materialization failed for chunk %d sub %d, using parent frames: %s",
                    chunk_index, i, exc,
                )

            t_analyze = self._queue.create_task(
                job_id, TaskType.ANALYZE_FRAMES,
                section_index=section_index,
                depends_on=[refine_task.id],
                context={
                    "frame_paths": sub_frames,
                    "transcript": sub.get("transcript", ""),
                    "section_index": section_index,
                    "timestamp_range": ts_range,
                },
                agent_model=self._get_model_for_type(job_id, TaskType.ANALYZE_FRAMES),
            )
            t_summarize = self._queue.create_task(
                job_id, TaskType.SUMMARIZE_TRANSCRIPT,
                section_index=section_index,
                depends_on=[refine_task.id],
                context={
                    "transcript": sub.get("transcript", ""),
                    "section_index": section_index,
                    "timestamp_range": ts_range,
                },
                agent_model=self._get_model_for_type(job_id, TaskType.SUMMARIZE_TRANSCRIPT),
            )
            created.extend([t_analyze, t_summarize])

        # Update manifest immediately so it reflects the refined section
        # structure even if the job is interrupted before compile stage.
        if created:
            self._update_manifest_after_refine(job_id, non_empty, chunk_index)

        return created

    def _update_manifest_after_refine(
        self, job_id: str, sub_sections: list[dict], chunk_index: int
    ) -> None:
        """Patch manifest.json to include sub-sections from a refined chunk."""
        manifest = self._storage.load_manifest(job_id)
        if manifest is None:
            return

        existing = manifest.get("sections", [])
        job_dir = self._storage.get_job_dir(job_id)

        for i, sub in enumerate(sub_sections):
            section_index = chunk_index * 100 + i
            frame_paths = sub.get("frame_paths", [])
            entry = {
                "section_index": section_index,
                "keyframe_paths": [
                    self._storage._make_relative(p, job_dir) for p in frame_paths
                ],
                "timestamp_range": sub.get("timestamp_range", []),
                "transcript_preview": (sub.get("transcript", "") or "")[:200],
            }
            # Replace existing entry for this section_index, or append
            replaced = False
            for j, sec in enumerate(existing):
                if sec.get("section_index") == section_index:
                    existing[j] = entry
                    replaced = True
                    break
            if not replaced:
                existing.append(entry)

        manifest["sections"] = sorted(existing, key=lambda s: s.get("section_index", 0))
        self._storage._atomic_write(
            job_dir / "manifest.json",
            json.dumps(manifest, indent=2),
        )

    def evaluate(self, job_id: str, completed_task: Task) -> list[Task]:
        """Check if completing this task unblocks new downstream tasks."""
        tasks = self._storage.load_tasks(job_id)
        # Reload completed_task from storage so we have the latest result/status
        fresh = next((t for t in tasks if t.id == completed_task.id), completed_task)
        if fresh.status == TaskStatus.FAILED:
            # Nothing is built on a failed task, but the job-wide stages wait
            # for every section task to finish one way or the other.
            if fresh.type in _SECTION_SIDE_STAGES | _SECTION_INPUT_STAGES:
                return self._try_spawn_compile(job_id, tasks)
            return []
        self._update_topic_index(job_id, fresh)
        spawned = []

        if fresh.type == TaskType.REFINE_SCENES:
            spawned.extend(self._spawn_from_refined(job_id, fresh))
        elif fresh.type in (TaskType.ANALYZE_FRAMES, TaskType.SUMMARIZE_TRANSCRIPT):
            spawned.extend(self._try_spawn_annotate(job_id, tasks, fresh.section_index))
            if fresh.type == TaskType.ANALYZE_FRAMES:
                spawned.extend(self._try_spawn_node_graph_analysis(job_id, tasks, fresh))
                spawned.extend(self._try_spawn_code_block_analysis(job_id, tasks, fresh))
                spawned.extend(self._try_spawn_equation_extraction(job_id, tasks, fresh))
                # The transcript extraction runs beside the on-screen one. It is
                # normally spawned when the summary completes; this covers a
                # summary that completed before a frame rerun removed it.
                summary = next(
                    (t for t in tasks
                     if t.type == TaskType.SUMMARIZE_TRANSCRIPT
                     and t.section_index == fresh.section_index
                     and t.status == TaskStatus.COMPLETED),
                    None,
                )
                if summary is not None:
                    spawned.extend(self._try_spawn_text_equation_extraction(job_id, tasks, summary))
            elif fresh.type == TaskType.SUMMARIZE_TRANSCRIPT:
                spawned.extend(self._try_spawn_text_equation_extraction(job_id, tasks, fresh))
        elif fresh.type == TaskType.ANNOTATE_SECTION:
            spawned.extend(self._try_spawn_generate_variants(job_id, tasks, fresh))
            spawned.extend(self._try_spawn_extract_section_operations(job_id, tasks, fresh))
            spawned.extend(self._try_spawn_compile(job_id, tasks))
        elif fresh.type == TaskType.ANALYZE_NODE_GRAPH:
            derived = self._try_spawn_derive_shader_math(job_id, tasks, fresh)
            spawned.extend(derived)
            if not derived:  # last side task done: the job-wide stages may start
                spawned.extend(self._try_spawn_compile(job_id, tasks))
        elif fresh.type in (
            TaskType.EXTRACT_EQUATIONS, TaskType.EXTRACT_CODE_BLOCKS, TaskType.DERIVE_SHADER_MATH,
        ):
            spawned.extend(self._try_spawn_compile(job_id, tasks))
        elif fresh.type == TaskType.GENERATE_VARIANTS:
            spawned.extend(self._try_spawn_analyze_variants(job_id, tasks, fresh))
        elif fresh.type == TaskType.ANALYZE_VARIANT:
            # Variant analyses feed into topic index; compile gate handles the rest
            pass
        elif fresh.type == TaskType.CONSOLIDATE_TOPICS:
            spawned.extend(self._try_spawn_compile_from_consolidation(job_id, tasks))
        elif fresh.type == TaskType.DISTILL_CHUNK:
            spawned.extend(self._try_spawn_compile_from_distilled(job_id, tasks))
        elif fresh.type == TaskType.COMPILE_SUMMARY:
            spawned.extend(self._try_spawn_extract_knowledge(job_id, tasks))
        elif fresh.type == TaskType.EXTRACT_SECTION_OPERATIONS:
            self._update_operation_index(job_id, fresh)
            spawned.extend(self._try_spawn_consolidate_operations(job_id, tasks))
        elif fresh.type == TaskType.EXTRACT_KNOWLEDGE:
            spawned.extend(self._try_spawn_extract_operations(job_id, tasks))
            spawned.extend(self._try_spawn_consolidate_operations(job_id, tasks))
        elif fresh.type == TaskType.CONSOLIDATE_OPERATIONS:
            self._fill_consolidated_steps(job_id, fresh, tasks)
            spawned.extend(self._try_spawn_compile_documents_from_consolidated_ops(job_id, tasks))
        elif fresh.type == TaskType.EXTRACT_OPERATIONS:
            spawned.extend(self._try_spawn_compile_documents_from_operations(job_id, tasks))
        elif fresh.type == TaskType.SEARCH_SOURCES:
            spawned.extend(self._try_spawn_triage(job_id, tasks, fresh))
        elif fresh.type == TaskType.TRIAGE_SOURCES:
            spawned.extend(self._apply_triage_results(job_id, fresh))
        # Legacy paths for old work_logs
        elif fresh.type == TaskType.EXTRACT_SKILL:
            spawned.extend(self._try_spawn_abstract(job_id, tasks))
        elif fresh.type == TaskType.ABSTRACT_KNOWLEDGE:
            spawned.extend(self._try_spawn_compile_documents(job_id, tasks))

        return spawned

    def _try_spawn_annotate(self, job_id: str, tasks: list[Task], section_index: int) -> list[Task]:
        """Spawn annotate_section when ready for a section.

        For video sources: requires both analyze_frames + summarize_transcript.
        For text-only sources (research): summarize_transcript alone is sufficient
        when no analyze_frames task exists for the section and none is coming
        from a download that is still running.
        """
        section_tasks = [t for t in tasks if t.section_index == section_index]
        has_analyze_task = any(
            t.type == TaskType.ANALYZE_FRAMES for t in section_tasks
        )
        analyze_done = any(
            t.type == TaskType.ANALYZE_FRAMES and t.status == TaskStatus.COMPLETED
            for t in section_tasks
        )
        summarize_done = any(
            t.type == TaskType.SUMMARIZE_TRANSCRIPT and t.status == TaskStatus.COMPLETED
            for t in section_tasks
        )
        already_exists = any(
            t.type == TaskType.ANNOTATE_SECTION and t.section_index == section_index
            for t in tasks
        )
        # Text-only: summarize alone is enough; video: need both
        ready = summarize_done and (analyze_done or not has_analyze_task)
        if ready and not already_exists and not analyze_done and self._frames_pending(job_id, section_index):
            return []  # release_sections or the frame analysis spawns it
        if ready and not already_exists:
            summarize_result = next(
                t.result for t in section_tasks
                if t.type == TaskType.SUMMARIZE_TRANSCRIPT and t.status == TaskStatus.COMPLETED
            )
            if analyze_done:
                analyze_result = next(
                    t.result for t in section_tasks
                    if t.type == TaskType.ANALYZE_FRAMES and t.status == TaskStatus.COMPLETED
                )
                frame_paths = next(
                    t.context.get("frame_paths", []) for t in section_tasks
                    if t.type == TaskType.ANALYZE_FRAMES
                )
                # Apply smart frame selection from analyze result
                analysis_data = analyze_result.get("analysis", analyze_result) if isinstance(analyze_result, dict) else {}
                if isinstance(analysis_data, dict) and "analysis" in analysis_data and isinstance(analysis_data["analysis"], dict):
                    analysis_data = analysis_data["analysis"]
                selected_frames = analysis_data.get("selected_frames", []) if isinstance(analysis_data, dict) else []
                section_for_pruning = {"keyframe_paths": frame_paths}
                pruned_section = _apply_frame_selection(section_for_pruning, selected_frames)
                frame_paths = pruned_section["keyframe_paths"]
            else:
                # Text-only source: no frames or analysis
                analyze_result = {}
                frame_paths = []

            dep_ids = [
                t.id for t in section_tasks
                if t.type in (TaskType.ANALYZE_FRAMES, TaskType.SUMMARIZE_TRANSCRIPT)
                and t.status == TaskStatus.COMPLETED
            ]
            topic_idx = self._storage.load_topic_index(job_id)
            known_topics = topic_idx.to_compact_list() if topic_idx else []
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
                agent_model=self._get_model_for_type(job_id, TaskType.ANNOTATE_SECTION),
            )
            return [task]
        return []

    def _try_spawn_node_graph_analysis(
        self, job_id: str, tasks: list[Task], completed_task: Task
    ) -> list[Task]:
        """Spawn analyze_node_graph for frames flagged as containing node graphs."""
        if self._should_skip_stage(job_id, "analyze_node_graph"):
            return []
        result = completed_task.result or {}
        analysis = result.get("analysis", result)
        if isinstance(analysis, dict) and "analysis" in analysis and isinstance(analysis["analysis"], dict):
            analysis = analysis["analysis"]

        frame_descriptions = analysis.get("frame_descriptions", []) if isinstance(analysis, dict) else []
        frame_paths = completed_task.context.get("frame_paths", [])

        flagged_frames = []
        for i, desc in enumerate(frame_descriptions):
            if isinstance(desc, dict) and desc.get("contains_node_graph"):
                if i < len(frame_paths):
                    flagged_frames.append({
                        "frame_path": frame_paths[i],
                        "frame_index": i,
                        "node_graph_type": desc.get("node_graph_type"),
                        "node_graph_software": desc.get("node_graph_software"),
                        "description": desc.get("description", ""),
                    })

        if not flagged_frames:
            return []

        # Pre-split dense frames into 2x2 tiles for detailed inspection
        for ff in flagged_frames:
            frame_path = ff["frame_path"]
            try:
                from visulize.pipeline.density import should_presplit
                from visulize.pipeline.frame_ops import grid_split
                from pathlib import Path
                if should_presplit(frame_path):
                    out_dir = Path(frame_path).parent / "variants"
                    tiles = grid_split(frame_path, rows=2, cols=2, output_dir=out_dir)
                    ff["tiles"] = [t["path"] for t in tiles]
            except Exception:
                pass  # Pre-split is best-effort; don't block task creation

        # Idempotent: skip if already spawned for this section
        already_exists = any(
            t.type == TaskType.ANALYZE_NODE_GRAPH
            and t.section_index == completed_task.section_index
            for t in tasks
        )
        if already_exists:
            return []

        task = self._queue.create_task(
            job_id, TaskType.ANALYZE_NODE_GRAPH,
            section_index=completed_task.section_index,
            depends_on=[completed_task.id],
            context={
                "flagged_frames": flagged_frames,
                "section_index": completed_task.section_index,
                "transcript": completed_task.context.get("transcript", ""),
                "section_topic": analysis.get("section_topic", "") if isinstance(analysis, dict) else "",
            },
            agent_model=self._get_model_for_type(job_id, TaskType.ANALYZE_NODE_GRAPH),
        )
        return [task]

    def _try_spawn_code_block_analysis(
        self, job_id: str, tasks: list[Task], completed_task: Task
    ) -> list[Task]:
        """Spawn extract_code_blocks for frames flagged as containing code."""
        if self._should_skip_stage(job_id, "extract_code_blocks"):
            return []
        result = completed_task.result or {}
        analysis = result.get("analysis", result)
        if isinstance(analysis, dict) and "analysis" in analysis and isinstance(analysis["analysis"], dict):
            analysis = analysis["analysis"]

        frame_descriptions = analysis.get("frame_descriptions", []) if isinstance(analysis, dict) else []
        frame_paths = completed_task.context.get("frame_paths", [])

        flagged_frames = []
        for i, desc in enumerate(frame_descriptions):
            if isinstance(desc, dict) and desc.get("contains_code_block"):
                if i < len(frame_paths):
                    flagged_frames.append({
                        "frame_path": frame_paths[i],
                        "frame_index": i,
                        "code_language": desc.get("code_language"),
                        "code_context": desc.get("code_context"),
                        "description": desc.get("description", ""),
                    })

        if not flagged_frames:
            return []

        already_exists = any(
            t.type == TaskType.EXTRACT_CODE_BLOCKS
            and t.section_index == completed_task.section_index
            for t in tasks
        )
        if already_exists:
            return []

        task = self._queue.create_task(
            job_id, TaskType.EXTRACT_CODE_BLOCKS,
            section_index=completed_task.section_index,
            depends_on=[completed_task.id],
            context={
                "flagged_frames": flagged_frames,
                "section_index": completed_task.section_index,
                "transcript": completed_task.context.get("transcript", ""),
                "section_topic": analysis.get("section_topic", "") if isinstance(analysis, dict) else "",
            },
            agent_model=self._get_model_for_type(job_id, TaskType.EXTRACT_CODE_BLOCKS),
        )
        return [task]

    def _try_spawn_equation_extraction(
        self, job_id: str, tasks: list[Task], completed_task: Task
    ) -> list[Task]:
        """Spawn extract_equations for frames flagged as containing equations."""
        if self._should_skip_stage(job_id, "extract_equations"):
            return []
        result = completed_task.result or {}
        analysis = result.get("analysis", result)
        if isinstance(analysis, dict) and "analysis" in analysis and isinstance(analysis["analysis"], dict):
            analysis = analysis["analysis"]

        frame_descriptions = analysis.get("frame_descriptions", []) if isinstance(analysis, dict) else []
        frame_paths = completed_task.context.get("frame_paths", [])

        flagged_frames = []
        for i, desc in enumerate(frame_descriptions):
            if isinstance(desc, dict) and desc.get("contains_equation"):
                if i < len(frame_paths):
                    flagged_frames.append({
                        "frame_path": frame_paths[i],
                        "frame_index": i,
                        "equation_topic": desc.get("equation_topic"),
                        "description": desc.get("description", ""),
                    })

        if not flagged_frames:
            return []

        already_exists = any(
            t.type == TaskType.EXTRACT_EQUATIONS
            and t.section_index == completed_task.section_index
            and not _is_text_equation_task(t)
            for t in tasks
        )
        if already_exists:
            return []

        task = self._queue.create_task(
            job_id, TaskType.EXTRACT_EQUATIONS,
            section_index=completed_task.section_index,
            depends_on=[completed_task.id],
            context={
                "flagged_frames": flagged_frames,
                "section_index": completed_task.section_index,
                "transcript": completed_task.context.get("transcript", ""),
                "section_topic": analysis.get("section_topic", "") if isinstance(analysis, dict) else "",
            },
            agent_model=self._get_model_for_type(job_id, TaskType.EXTRACT_EQUATIONS),
        )
        return [task]

    def _try_spawn_text_equation_extraction(
        self, job_id: str, tasks: list[Task], completed_task: Task
    ) -> list[Task]:
        """Spawn extract_equations when summarize_transcript flags equations in text."""
        if self._should_skip_stage(job_id, "extract_equations"):
            return []
        result = completed_task.result or {}
        if not result.get("contains_equations"):
            return []

        already_exists = any(
            t.type == TaskType.EXTRACT_EQUATIONS
            and t.section_index == completed_task.section_index
            and _is_text_equation_task(t)
            for t in tasks
        )
        if already_exists:
            return []

        equation_topics = result.get("equation_topics", [])
        task = self._queue.create_task(
            job_id, TaskType.EXTRACT_EQUATIONS,
            section_index=completed_task.section_index,
            depends_on=[completed_task.id],
            context={
                "flagged_frames": [],
                "section_index": completed_task.section_index,
                "transcript": completed_task.context.get("transcript", ""),
                "section_topic": ", ".join(equation_topics) if equation_topics else "",
                "source": "text",
            },
            agent_model=self._get_model_for_type(job_id, TaskType.EXTRACT_EQUATIONS),
        )
        return [task]

    def _try_spawn_generate_variants(
        self, job_id: str, tasks: list[Task], completed_annotate: Task
    ) -> list[Task]:
        """Spawn generate_variants for a section after annotate_section completes."""
        if self._should_skip_stage(job_id, "generate_variants"):
            return []
        section_index = completed_annotate.section_index
        already_exists = any(
            t.type == TaskType.GENERATE_VARIANTS
            and t.section_index == section_index
            for t in tasks
        )
        if already_exists:
            return []

        frame_paths = completed_annotate.context.get("frame_paths", [])
        if not frame_paths:
            return []

        annotations = completed_annotate.result or {}
        task = self._queue.create_task(
            job_id, TaskType.GENERATE_VARIANTS,
            section_index=section_index,
            depends_on=[completed_annotate.id],
            context={
                "frame_paths": frame_paths,
                "annotations": annotations,
                "section_index": section_index,
            },
            agent_model=self._get_model_for_type(job_id, TaskType.GENERATE_VARIANTS),
        )
        return [task]

    def _get_job_option(self, job_id: str, key: str, default=None):
        """Read an option from the job's options dict."""
        job = self._storage.load_job(job_id)
        if job is None:
            return default
        return job.options.get(key, default)

    def _get_model_for_type(self, job_id: str, task_type: TaskType) -> str | None:
        """Look up model override for a task type from job options."""
        models = self._get_job_option(job_id, "models", {})
        if not isinstance(models, dict):
            return None
        return models.get(task_type.value)

    _SKIPPABLE_STAGES = frozenset({
        "analyze_node_graph", "extract_code_blocks", "extract_equations",
        "generate_variants", "derive_shader_math",
    })

    def _should_skip_stage(self, job_id: str, task_type_value: str) -> bool:
        """Check if a task type should be skipped per job options."""
        if task_type_value not in self._SKIPPABLE_STAGES:
            return False
        skip = self._get_job_option(job_id, "skip_stages", [])
        if not isinstance(skip, list):
            return False
        return task_type_value in skip

    def _try_spawn_analyze_variants(
        self, job_id: str, tasks: list[Task], completed_gen: Task
    ) -> list[Task]:
        """Spawn one analyze_variant per variant from generate_variants result."""
        result = completed_gen.result or {}
        variants = result.get("variants", [])
        if not variants:
            return []

        # Apply variant cap: sort by importance, keep top N
        max_v = self._get_job_option(job_id, "max_variants_per_section")
        if max_v is not None:
            variants = sorted(
                variants, key=lambda v: v.get("importance", 0), reverse=True
            )[:max_v]

        created = []
        for i, variant in enumerate(variants):
            variant_path = variant.get("variant_path", "")
            if not variant_path:
                continue
            task = self._queue.create_task(
                job_id, TaskType.ANALYZE_VARIANT,
                section_index=completed_gen.section_index,
                depends_on=[completed_gen.id],
                context={
                    "variant_path": variant_path,
                    "variant_type": variant.get("variant_type", ""),
                    "source_frame": variant.get("source_frame", ""),
                    "description": variant.get("description", ""),
                    "section_index": completed_gen.section_index,
                    "variant_index": i,
                },
                agent_model=self._get_model_for_type(job_id, TaskType.ANALYZE_VARIANT),
            )
            created.append(task)
        return created

    def _try_spawn_derive_shader_math(
        self, job_id: str, tasks: list[Task], completed_node_graph: Task
    ) -> list[Task]:
        """Spawn derive_shader_math after analyze_node_graph completes."""
        if self._should_skip_stage(job_id, "derive_shader_math"):
            return []

        already_exists = any(
            t.type == TaskType.DERIVE_SHADER_MATH
            and t.section_index == completed_node_graph.section_index
            for t in tasks
        )
        if already_exists:
            return []

        result = completed_node_graph.result or {}
        if not is_shader_graph(result):
            return []
        task = self._queue.create_task(
            job_id, TaskType.DERIVE_SHADER_MATH,
            section_index=completed_node_graph.section_index,
            depends_on=[completed_node_graph.id],
            context={
                "nodes": result.get("nodes", []),
                "connections": result.get("connections", []),
                "graph_title": result.get("graph_title", ""),
                "data_flow_description": result.get("data_flow_description", ""),
                "section_index": completed_node_graph.section_index,
            },
            agent_model=self._get_model_for_type(job_id, TaskType.DERIVE_SHADER_MATH),
        )
        return [task]

    def _try_spawn_compile(self, job_id: str, tasks: list[Task]) -> list[Task]:
        """Spawn consolidate_topics after ALL annotate_section tasks complete."""
        # Guard: if any refine_scenes tasks exist and aren't all completed,
        # more annotate_sections may still appear.
        refine_tasks = [t for t in tasks if t.type == TaskType.REFINE_SCENES]
        if refine_tasks and not all(t.status == TaskStatus.COMPLETED for t in refine_tasks):
            return []

        annotate_tasks = [t for t in tasks if t.type == TaskType.ANNOTATE_SECTION]
        if not annotate_tasks:
            return []
        section_running = any(
            t.type in _SECTION_SIDE_STAGES | _SECTION_INPUT_STAGES
            and t.status in (TaskStatus.PENDING, TaskStatus.CLAIMED)
            for t in tasks
        )
        if section_running or self._frames_pending(job_id):
            return []  # spawned again when the last section task completes
        all_done = all(t.status == TaskStatus.COMPLETED for t in annotate_tasks)
        already_consolidating = any(t.type == TaskType.CONSOLIDATE_TOPICS for t in tasks)
        already_compiling = any(t.type == TaskType.COMPILE_SUMMARY for t in tasks)

        if all_done and not already_consolidating and not already_compiling:
            sections_data = self._build_sections_data(annotate_tasks, job_id=job_id)

            # Update manifest with enriched section data now that all
            # sections have been analyzed, summarized, and annotated.
            self._storage.update_manifest_sections(job_id, sections_data)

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
            topic_clusters = topic_idx.pre_cluster()
            task = self._queue.create_task(
                job_id, TaskType.CONSOLIDATE_TOPICS,
                depends_on=dep_ids,
                context={
                    "auto_matched_index": topic_idx.to_consolidation_dict(),
                    "all_sections": section_summaries,
                    "topic_clusters": topic_clusters,
                },
                agent_model=self._get_model_for_type(job_id, TaskType.CONSOLIDATE_TOPICS),
            )
            return [task]
        return []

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

        # Save consolidated index back to storage if provided
        ct_result = ct_task.result or {}
        consolidated = ct_result.get("consolidated_index", {})
        if consolidated:
            idx = TopicIndex()
            for canonical, entry in consolidated.items():
                normalized = canonical.strip().lower()
                sections = entry.get("sections", [0])
                variants = entry.get("variants", [canonical])
                idx._entries[normalized] = {
                    "id": f"t_{idx._counter + 1:03d}",
                    "canonical": canonical,
                    "variants": list(variants),
                    "first_seen": {"task_id": ct_task.id, "section_index": sections[0] if sections else 0},
                    "sections": list(sections),
                    "category": entry.get("category"),
                }
                idx._counter += 1
            self._storage.save_topic_index(job_id, idx)

        annotate_tasks = [
            t for t in tasks
            if t.type == TaskType.ANNOTATE_SECTION and t.status == TaskStatus.COMPLETED
        ]

        # Pyramid path: for >20 sections, spawn distill_chunk tasks
        # instead of feeding all sections directly to compile_summary.
        already_distilling = any(t.type == TaskType.DISTILL_CHUNK for t in tasks)
        if len(annotate_tasks) > 20 and not already_distilling:
            return self._spawn_distill_chunks(job_id, tasks, annotate_tasks, ct_task)

        sections_data = self._build_sections_data(annotate_tasks, job_id=job_id)
        sections_data = self._enrich_sections(sections_data, tasks)
        sections_data = [_trim_section(s, TaskType.COMPILE_SUMMARY) for s in sections_data]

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
            agent_model=self._get_model_for_type(job_id, TaskType.COMPILE_SUMMARY),
        )
        return [task]

    def _compute_pyramid_groups(self, total_sections: int, chunk_size: int = 10) -> list[tuple[int, int]]:
        """Compute (start, end) index pairs for pyramid distillation chunks."""
        groups = []
        for start in range(0, total_sections, chunk_size):
            end = min(start + chunk_size - 1, total_sections - 1)
            groups.append((start, end))
        return groups

    def _spawn_distill_chunks(
        self, job_id: str, tasks: list[Task],
        annotate_tasks: list[Task], ct_task: Task,
    ) -> list[Task]:
        """Spawn distill_chunk tasks for groups of ~10 sections."""
        sorted_annotate = sorted(annotate_tasks, key=lambda t: t.section_index or 0)
        groups = self._compute_pyramid_groups(len(sorted_annotate))

        topic_idx = self._storage.load_topic_index(job_id)
        known_topics = topic_idx.to_compact_list() if topic_idx else []

        created = []
        for chunk_idx, (start, end) in enumerate(groups):
            chunk_tasks = sorted_annotate[start:end + 1]
            sections_data = self._build_sections_data(chunk_tasks, job_id=job_id)
            sections_data = self._enrich_sections(sections_data, tasks)
            sections_data = [_trim_section(s, TaskType.DISTILL_CHUNK) for s in sections_data]

            dep_ids = [ct_task.id]
            task = self._queue.create_task(
                job_id, TaskType.DISTILL_CHUNK,
                depends_on=dep_ids,
                context={
                    "chunk_index": chunk_idx,
                    "sections": sections_data,
                    "known_topics": known_topics,
                },
                agent_model=self._get_model_for_type(job_id, TaskType.DISTILL_CHUNK),
            )
            created.append(task)
        return created

    def _try_spawn_compile_from_distilled(self, job_id: str, tasks: list[Task]) -> list[Task]:
        """Spawn compile_summary after ALL distill_chunk tasks complete."""
        already_exists = any(t.type == TaskType.COMPILE_SUMMARY for t in tasks)
        if already_exists:
            return []

        distill_tasks = [t for t in tasks if t.type == TaskType.DISTILL_CHUNK]
        if not distill_tasks:
            return []
        if not all(t.status == TaskStatus.COMPLETED for t in distill_tasks):
            return []

        distilled_chunks = []
        for dt in sorted(distill_tasks, key=lambda t: (t.context.get("chunk_index", 0))):
            distilled_chunks.append(dt.result)

        topic_idx = self._storage.load_topic_index(job_id)
        known_topics = topic_idx.to_compact_list() if topic_idx else []

        dep_ids = [t.id for t in distill_tasks]
        task = self._queue.create_task(
            job_id, TaskType.COMPILE_SUMMARY,
            depends_on=dep_ids,
            context={
                "distilled_chunks": distilled_chunks,
                "known_topics": known_topics,
            },
            agent_model=self._get_model_for_type(job_id, TaskType.COMPILE_SUMMARY),
        )
        return [task]

    def _try_spawn_extract(self, job_id: str, tasks: list[Task]) -> list[Task]:
        """Spawn extract_skill after compile_summary is done."""
        already_exists = any(t.type == TaskType.EXTRACT_SKILL for t in tasks)
        if already_exists:
            return []
        compile_task = next(
            (t for t in tasks if t.type == TaskType.COMPILE_SUMMARY and t.status == TaskStatus.COMPLETED),
            None,
        )
        if compile_task:
            manifest = self._storage.load_manifest(job_id) or {}
            task = self._queue.create_task(
                job_id, TaskType.EXTRACT_SKILL,
                depends_on=[compile_task.id],
                context={
                    "summary": compile_task.result,
                    "video_meta": manifest.get("video_meta", {}),
                },
                agent_model=self._get_model_for_type(job_id, TaskType.EXTRACT_SKILL),
            )
            return [task]
        return []

    def _try_spawn_extract_knowledge(self, job_id: str, tasks: list[Task]) -> list[Task]:
        """Spawn extract_knowledge (merged skill+abstract) after compile_summary is done."""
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

        # Use distilled chunks if available (pyramid path)
        distill_tasks = [
            t for t in tasks
            if t.type == TaskType.DISTILL_CHUNK and t.status == TaskStatus.COMPLETED
        ]
        context: dict = {
            "summary": compile_task.result,
            "video_meta": (self._storage.load_manifest(job_id) or {}).get("video_meta", {}),
        }
        if distill_tasks:
            context["distilled_chunks"] = [
                dt.result for dt in sorted(distill_tasks, key=lambda t: t.context.get("chunk_index", 0))
            ]
        else:
            annotate_tasks = [
                t for t in tasks
                if t.type == TaskType.ANNOTATE_SECTION and t.status == TaskStatus.COMPLETED
            ]
            sections_data = self._build_sections_data(annotate_tasks, include_timestamp=True, job_id=job_id)
            sections_data = self._enrich_sections(sections_data, tasks)
            sections_data = [_trim_section(s, TaskType.EXTRACT_KNOWLEDGE) for s in sections_data]
            context["sections"] = sections_data

        task = self._queue.create_task(
            job_id, TaskType.EXTRACT_KNOWLEDGE,
            depends_on=[compile_task.id],
            context=context,
            agent_model=self._get_model_for_type(job_id, TaskType.EXTRACT_KNOWLEDGE),
        )
        return [task]

    def _try_spawn_extract_operations(self, job_id: str, tasks: list[Task]) -> list[Task]:
        """Spawn extract_operations after extract_knowledge completes.

        Skipped when per-section operations path produced real data
        (CONSOLIDATE_OPERATIONS will handle it). If section ops exist but
        accumulated zero operations, fall through to global extraction.
        """
        already_exists = any(t.type == TaskType.EXTRACT_OPERATIONS for t in tasks)
        if already_exists:
            return []
        # Skip if per-section path has real data
        section_op_tasks = [t for t in tasks if t.type == TaskType.EXTRACT_SECTION_OPERATIONS]
        if section_op_tasks:
            op_idx = self._storage.load_operation_index(job_id)
            if op_idx and op_idx.to_consolidation_context()["stats"]["unique_ops"] > 0:
                return []  # Per-section path has real data, skip global
        ek_task = next(
            (t for t in tasks if t.type == TaskType.EXTRACT_KNOWLEDGE and t.status == TaskStatus.COMPLETED),
            None,
        )
        if not ek_task:
            return []

        ek_result = ek_task.result or {}
        annotate_tasks = [
            t for t in tasks
            if t.type == TaskType.ANNOTATE_SECTION and t.status == TaskStatus.COMPLETED
        ]
        sections_data = self._build_sections_data(annotate_tasks, job_id=job_id)

        task = self._queue.create_task(
            job_id, TaskType.EXTRACT_OPERATIONS,
            depends_on=[ek_task.id],
            context={
                "skill": ek_result.get("skill", {}),
                "abstract": ek_result.get("abstract", {}),
                "sections": sections_data,
            },
            agent_model=self._get_model_for_type(job_id, TaskType.EXTRACT_OPERATIONS),
        )
        return [task]

    def _try_spawn_compile_documents_from_operations(self, job_id: str, tasks: list[Task]) -> list[Task]:
        """Spawn compile_documents after extract_operations completes."""
        already_exists = any(t.type == TaskType.COMPILE_DOCUMENTS for t in tasks)
        if already_exists:
            return []
        eo_task = next(
            (t for t in tasks if t.type == TaskType.EXTRACT_OPERATIONS and t.status == TaskStatus.COMPLETED),
            None,
        )
        if not eo_task:
            return []

        compile_task = next(
            (t for t in tasks if t.type == TaskType.COMPILE_SUMMARY and t.status == TaskStatus.COMPLETED),
            None,
        )
        ek_task = next(
            (t for t in tasks if t.type == TaskType.EXTRACT_KNOWLEDGE and t.status == TaskStatus.COMPLETED),
            None,
        )
        ek_result = ek_task.result or {} if ek_task else {}

        context: dict = {
            "abstract": ek_result.get("abstract", {}),
            "skill": ek_result.get("skill", {}),
            "operations": eo_task.result or {},
            "summary": compile_task.result if compile_task else {},
            "video_meta": (self._storage.load_manifest(job_id) or {}).get("video_meta", {}),
        }

        # Use distilled chunks if available (pyramid path)
        distill_tasks = [
            t for t in tasks
            if t.type == TaskType.DISTILL_CHUNK and t.status == TaskStatus.COMPLETED
        ]
        if distill_tasks:
            context["distilled_chunks"] = [
                dt.result for dt in sorted(distill_tasks, key=lambda t: t.context.get("chunk_index", 0))
            ]
        else:
            annotate_tasks = [
                t for t in tasks
                if t.type == TaskType.ANNOTATE_SECTION and t.status == TaskStatus.COMPLETED
            ]
            sections_data = self._build_sections_data(annotate_tasks, job_id=job_id)
            sections_data = self._enrich_sections(sections_data, tasks)
            sections_data = [_trim_section(s, TaskType.COMPILE_DOCUMENTS) for s in sections_data]
            context["sections"] = sections_data

        task = self._queue.create_task(
            job_id, TaskType.COMPILE_DOCUMENTS,
            depends_on=[eo_task.id],
            context=context,
            agent_model=self._get_model_for_type(job_id, TaskType.COMPILE_DOCUMENTS),
        )
        return [task]

    def _try_spawn_extract_section_operations(
        self, job_id: str, tasks: list[Task], completed_annotate: Task
    ) -> list[Task]:
        """Spawn extract_section_operations for a section after annotate_section completes."""
        section_index = completed_annotate.section_index
        already_exists = any(
            t.type == TaskType.EXTRACT_SECTION_OPERATIONS
            and t.section_index == section_index
            for t in tasks
        )
        if already_exists:
            return []

        frame_paths = completed_annotate.context.get("frame_paths", [])
        op_idx = self._storage.load_operation_index(job_id)
        known_operations = op_idx.to_compact_list() if op_idx else []
        task = self._queue.create_task(
            job_id, TaskType.EXTRACT_SECTION_OPERATIONS,
            section_index=section_index,
            depends_on=[completed_annotate.id],
            context={
                "frame_paths": frame_paths,
                "analysis": completed_annotate.context.get("analysis"),
                "summary": completed_annotate.context.get("summary"),
                "annotations": completed_annotate.result,
                "section_index": section_index,
                "known_operations": known_operations,
            },
            agent_model=self._get_model_for_type(job_id, TaskType.EXTRACT_SECTION_OPERATIONS),
        )
        return [task]

    def _update_operation_index(self, job_id: str, completed_task: Task) -> None:
        """Accumulate operations from a completed EXTRACT_SECTION_OPERATIONS task."""
        result = completed_task.result
        if not result:
            return
        idx = self._storage.load_operation_index(job_id) or OperationIndex()
        idx.add_section_result(
            completed_task.section_index or 0,
            result,
        )
        self._storage.save_operation_index(job_id, idx)

    def _rebuild_operation_index(self, job_id: str, section_op_tasks: list[Task]) -> OperationIndex:
        """Rebuild the operation index from the section results now in the work log.

        The incrementally kept index also holds the results of section tasks a rerun
        has since replaced, and one written by older code lacks the section-local id
        map that fill_sequence_steps needs. Completion order keeps the merged ids the
        same as when the index was built incrementally.
        """
        idx = OperationIndex()
        for t in sorted(section_op_tasks, key=lambda t: (t.completed_at or "", t.section_index or 0)):
            if t.status == TaskStatus.COMPLETED and t.result:
                idx.add_section_result(t.section_index or 0, t.result)
        self._storage.save_operation_index(job_id, idx)
        return idx

    def _try_spawn_consolidate_operations(self, job_id: str, tasks: list[Task]) -> list[Task]:
        """Spawn consolidate_operations when ALL section ops + extract_knowledge are done.

        If all section ops completed but produced zero operations (empty index),
        skip consolidation and let the global extract_operations path handle it.
        """
        already_exists = any(t.type == TaskType.CONSOLIDATE_OPERATIONS for t in tasks)
        if already_exists:
            return []

        section_op_tasks = [t for t in tasks if t.type == TaskType.EXTRACT_SECTION_OPERATIONS]
        if not section_op_tasks:
            return []
        if not all(t.status == TaskStatus.COMPLETED for t in section_op_tasks):
            return []

        ek_task = next(
            (t for t in tasks if t.type == TaskType.EXTRACT_KNOWLEDGE and t.status == TaskStatus.COMPLETED),
            None,
        )
        if not ek_task:
            return []

        op_idx = self._rebuild_operation_index(job_id, section_op_tasks)

        # If section ops produced nothing useful, let global fallback handle it
        if op_idx.to_consolidation_context()["stats"]["unique_ops"] == 0:
            return []

        ek_result = ek_task.result or {}

        dep_ids = [t.id for t in section_op_tasks] + [ek_task.id]
        task = self._queue.create_task(
            job_id, TaskType.CONSOLIDATE_OPERATIONS,
            depends_on=dep_ids,
            context={
                **op_idx.to_consolidation_context(),
                "operation_clusters": op_idx.pre_cluster(),
                "skill": ek_result.get("skill", {}),
                "abstract": ek_result.get("abstract", {}),
            },
            agent_model=self._get_model_for_type(job_id, TaskType.CONSOLIDATE_OPERATIONS),
        )
        return [task]

    def _fill_consolidated_steps(self, job_id: str, task: Task, tasks: list[Task]) -> None:
        """Copy the section steps into the sequences the consolidation named, and save."""
        op_idx = self._storage.load_operation_index(job_id)
        if op_idx is None or not isinstance(task.result, dict):
            return
        stats = op_idx.fill_sequence_steps(task.result)
        if stats["filled"]:
            self._storage.save_tasks(job_id, tasks)
        logger.info(
            "[%s] consolidate_operations: filled %d sequences with %d steps "
            "(%d steps of dropped operations left out, %d steps of other sequences' "
            "operations left out, %d binding keys renamed, sections in no sequence: %s)",
            job_id, stats["filled"], stats["steps"], stats["dropped"], stats["off_sequence"],
            stats["renamed_bindings"], stats["uncovered_sections"],
        )

    def _try_spawn_compile_documents_from_consolidated_ops(
        self, job_id: str, tasks: list[Task]
    ) -> list[Task]:
        """Spawn compile_documents after consolidate_operations completes."""
        already_exists = any(t.type == TaskType.COMPILE_DOCUMENTS for t in tasks)
        if already_exists:
            return []
        co_task = next(
            (t for t in tasks if t.type == TaskType.CONSOLIDATE_OPERATIONS and t.status == TaskStatus.COMPLETED),
            None,
        )
        if not co_task:
            return []

        compile_task = next(
            (t for t in tasks if t.type == TaskType.COMPILE_SUMMARY and t.status == TaskStatus.COMPLETED),
            None,
        )
        ek_task = next(
            (t for t in tasks if t.type == TaskType.EXTRACT_KNOWLEDGE and t.status == TaskStatus.COMPLETED),
            None,
        )
        ek_result = ek_task.result or {} if ek_task else {}

        # The documents read sequence names and flat bindings, never the steps;
        # operations.json is written from the consolidation result itself.
        ops_result = dict(co_task.result or {})
        ops_result["sequences"] = [
            {k: v for k, v in seq.items() if k != "steps"} | {"step_count": len(seq.get("steps") or [])}
            if isinstance(seq, dict) else seq
            for seq in ops_result.get("sequences") or []
        ]
        context: dict = {
            "abstract": ek_result.get("abstract", {}),
            "skill": ek_result.get("skill", {}),
            "operations": ops_result,
            "summary": compile_task.result if compile_task else {},
            "video_meta": (self._storage.load_manifest(job_id) or {}).get("video_meta", {}),
        }

        # Use distilled chunks if available (pyramid path)
        distill_tasks = [
            t for t in tasks
            if t.type == TaskType.DISTILL_CHUNK and t.status == TaskStatus.COMPLETED
        ]
        if distill_tasks:
            context["distilled_chunks"] = [
                dt.result for dt in sorted(distill_tasks, key=lambda t: t.context.get("chunk_index", 0))
            ]
        else:
            annotate_tasks = [
                t for t in tasks
                if t.type == TaskType.ANNOTATE_SECTION and t.status == TaskStatus.COMPLETED
            ]
            sections_data = self._build_sections_data(annotate_tasks, job_id=job_id)
            sections_data = self._enrich_sections(sections_data, tasks)
            sections_data = [_trim_section(s, TaskType.COMPILE_DOCUMENTS) for s in sections_data]
            context["sections"] = sections_data

        task = self._queue.create_task(
            job_id, TaskType.COMPILE_DOCUMENTS,
            depends_on=[co_task.id],
            context=context,
            agent_model=self._get_model_for_type(job_id, TaskType.COMPILE_DOCUMENTS),
        )
        return [task]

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
        annotate_tasks = [
            t for t in tasks
            if t.type == TaskType.ANNOTATE_SECTION and t.status == TaskStatus.COMPLETED
        ]
        sections_data = self._build_sections_data(annotate_tasks, include_timestamp=True, job_id=job_id)

        manifest = self._storage.load_manifest(job_id) or {}
        task = self._queue.create_task(
            job_id, TaskType.ABSTRACT_KNOWLEDGE,
            depends_on=[extract_task.id],
            context={
                "skill": extract_task.result,
                "sections": sections_data,
                "video_meta": manifest.get("video_meta", {}),
            },
            agent_model=self._get_model_for_type(job_id, TaskType.ABSTRACT_KNOWLEDGE),
        )
        return [task]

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

        annotate_tasks = [
            t for t in tasks
            if t.type == TaskType.ANNOTATE_SECTION and t.status == TaskStatus.COMPLETED
        ]
        sections_data = self._build_sections_data(annotate_tasks, job_id=job_id)
        sections_data = self._enrich_sections(sections_data, tasks)
        sections_data = [_trim_section(s, TaskType.COMPILE_DOCUMENTS) for s in sections_data]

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
            agent_model=self._get_model_for_type(job_id, TaskType.COMPILE_DOCUMENTS),
        )
        return [task]

    def _try_spawn_triage(self, job_id: str, tasks: list[Task], search_task: Task) -> list[Task]:
        """Spawn TRIAGE_SOURCES after SEARCH_SOURCES completes."""
        already_exists = any(t.type == TaskType.TRIAGE_SOURCES for t in tasks)
        if already_exists:
            return []
        result = search_task.result or {}
        candidates = result.get("candidates", [])
        if not candidates:
            return []
        search_ctx = search_task.context or {}
        task = self._queue.create_task(
            job_id, TaskType.TRIAGE_SOURCES,
            depends_on=[search_task.id],
            context={
                "candidates": candidates,
                "topic": search_ctx.get("topic", ""),
                "budget": search_ctx.get("budget", 10),
                "existing_topics": search_ctx.get("existing_topics", []),
                "knowledge_base_overlap": result.get("knowledge_base_overlap", []),
            },
            agent_model=self._get_model_for_type(job_id, TaskType.TRIAGE_SOURCES),
        )
        return [task]

    def _apply_triage_results(self, job_id: str, triage_task: Task) -> list[Task]:
        """Fetch, normalize, and spawn pipeline tasks for triaged sources.

        Delegates to research_runner.process_triaged_sources which:
        1. Downloads each prioritized URL (PDF or web)
        2. Normalizes into real sections with actual content
        3. Spawns SUMMARIZE_TRANSCRIPT (+ ANALYZE_FRAMES) tasks
        """
        from visulize.pipeline.research_runner import process_triaged_sources

        result = triage_task.result or {}
        prioritized = result.get("prioritized", [])
        deferred = result.get("deferred", [])

        if not prioritized:
            return []

        count = process_triaged_sources(
            job_id, self._storage, prioritized, deferred,
        )

        # Return the newly created tasks so the caller knows what was spawned
        tasks = self._storage.load_tasks(job_id)
        return [
            t for t in tasks
            if t.type in (TaskType.SUMMARIZE_TRANSCRIPT, TaskType.ANALYZE_FRAMES)
            and t.status.value == "pending"
        ]
