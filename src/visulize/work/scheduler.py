"""Dependency graph — spawns downstream tasks when dependencies complete."""

from __future__ import annotations

from visulize.storage import Storage
from visulize.topic_index import TopicIndex
from visulize.work.queue import WorkQueue
from visulize.work.models import Task, TaskType, TaskStatus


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


class Scheduler:
    def __init__(self, queue: WorkQueue, storage: Storage):
        self._queue = queue
        self._storage = storage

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

    def spawn_initial_tasks(self, job_id: str, sections: list[dict]) -> list[Task]:
        """Create analyze_frames + summarize_transcript tasks for each section."""
        created = []
        for section in sections:
            idx = section["index"]
            t_analyze = self._queue.create_task(
                job_id, TaskType.ANALYZE_FRAMES,
                section_index=idx,
                context={
                    "frame_paths": section["frame_paths"],
                    "transcript": section["transcript"],
                    "section_index": idx,
                    "timestamp_range": section["timestamp_range"],
                },
            )
            t_summarize = self._queue.create_task(
                job_id, TaskType.SUMMARIZE_TRANSCRIPT,
                section_index=idx,
                context={
                    "transcript": section["transcript"],
                    "section_index": idx,
                    "timestamp_range": section["timestamp_range"],
                },
            )
            created.extend([t_analyze, t_summarize])
        return created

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

        created = []
        for i, sub in enumerate(non_empty):
            section_index = chunk_index * 100 + i
            t_analyze = self._queue.create_task(
                job_id, TaskType.ANALYZE_FRAMES,
                section_index=section_index,
                depends_on=[refine_task.id],
                context={
                    "frame_paths": sub.get("frame_paths", []),
                    "transcript": sub.get("transcript", ""),
                    "section_index": section_index,
                    "timestamp_range": sub.get("timestamp_range", []),
                },
            )
            t_summarize = self._queue.create_task(
                job_id, TaskType.SUMMARIZE_TRANSCRIPT,
                section_index=section_index,
                depends_on=[refine_task.id],
                context={
                    "transcript": sub.get("transcript", ""),
                    "section_index": section_index,
                    "timestamp_range": sub.get("timestamp_range", []),
                },
            )
            created.extend([t_analyze, t_summarize])
        return created

    def evaluate(self, job_id: str, completed_task: Task) -> list[Task]:
        """Check if completing this task unblocks new downstream tasks."""
        tasks = self._storage.load_tasks(job_id)
        # Reload completed_task from storage so we have the latest result/status
        fresh = next((t for t in tasks if t.id == completed_task.id), completed_task)
        self._update_topic_index(job_id, fresh)
        spawned = []

        if fresh.type == TaskType.REFINE_SCENES:
            spawned.extend(self._spawn_from_refined(job_id, fresh))
        elif fresh.type in (TaskType.ANALYZE_FRAMES, TaskType.SUMMARIZE_TRANSCRIPT):
            spawned.extend(self._try_spawn_annotate(job_id, tasks, fresh.section_index))
            if fresh.type == TaskType.ANALYZE_FRAMES:
                spawned.extend(self._try_spawn_node_graph_analysis(job_id, tasks, fresh))
        elif fresh.type == TaskType.ANNOTATE_SECTION:
            spawned.extend(self._try_spawn_compile(job_id, tasks))
        elif fresh.type == TaskType.CONSOLIDATE_TOPICS:
            spawned.extend(self._try_spawn_compile_from_consolidation(job_id, tasks))
        elif fresh.type == TaskType.COMPILE_SUMMARY:
            spawned.extend(self._try_spawn_extract_knowledge(job_id, tasks))
        elif fresh.type == TaskType.EXTRACT_KNOWLEDGE:
            spawned.extend(self._try_spawn_extract_operations(job_id, tasks))
        elif fresh.type == TaskType.EXTRACT_OPERATIONS:
            spawned.extend(self._try_spawn_compile_documents_from_operations(job_id, tasks))
        # Legacy paths for old work_logs
        elif fresh.type == TaskType.EXTRACT_SKILL:
            spawned.extend(self._try_spawn_abstract(job_id, tasks))
        elif fresh.type == TaskType.ABSTRACT_KNOWLEDGE:
            spawned.extend(self._try_spawn_compile_documents(job_id, tasks))

        return spawned

    def _try_spawn_annotate(self, job_id: str, tasks: list[Task], section_index: int) -> list[Task]:
        """Spawn annotate_section if both analyze + summarize are done for a section."""
        section_tasks = [t for t in tasks if t.section_index == section_index]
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
        if analyze_done and summarize_done and not already_exists:
            analyze_result = next(
                t.result for t in section_tasks
                if t.type == TaskType.ANALYZE_FRAMES and t.status == TaskStatus.COMPLETED
            )
            summarize_result = next(
                t.result for t in section_tasks
                if t.type == TaskType.SUMMARIZE_TRANSCRIPT and t.status == TaskStatus.COMPLETED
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
            )
            return [task]
        return []

    def _try_spawn_node_graph_analysis(
        self, job_id: str, tasks: list[Task], completed_task: Task
    ) -> list[Task]:
        """Spawn analyze_node_graph for frames flagged as containing node graphs."""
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
        all_done = all(t.status == TaskStatus.COMPLETED for t in annotate_tasks)
        already_consolidating = any(t.type == TaskType.CONSOLIDATE_TOPICS for t in tasks)
        already_compiling = any(t.type == TaskType.COMPILE_SUMMARY for t in tasks)

        if all_done and not already_consolidating and not already_compiling:
            sections_data = []
            for at in sorted(annotate_tasks, key=lambda t: t.section_index or 0):
                sections_data.append({
                    "section_index": at.section_index,
                    "keyframe_paths": at.context.get("frame_paths", []),
                    "analysis": at.context.get("analysis"),
                    "summary": at.context.get("summary"),
                    "annotations": at.result,
                })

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

    def _try_spawn_extract_operations(self, job_id: str, tasks: list[Task]) -> list[Task]:
        """Spawn extract_operations after extract_knowledge completes."""
        already_exists = any(t.type == TaskType.EXTRACT_OPERATIONS for t in tasks)
        if already_exists:
            return []
        ek_task = next(
            (t for t in tasks if t.type == TaskType.EXTRACT_KNOWLEDGE and t.status == TaskStatus.COMPLETED),
            None,
        )
        if not ek_task:
            return []

        ek_result = ek_task.result or {}
        annotate_tasks = sorted(
            [t for t in tasks if t.type == TaskType.ANNOTATE_SECTION and t.status == TaskStatus.COMPLETED],
            key=lambda t: t.section_index or 0,
        )
        sections_with_evidence = []
        for at in annotate_tasks:
            sections_with_evidence.append({
                "section_index": at.section_index,
                "keyframe_paths": at.context.get("frame_paths", []),
                "annotations": at.result,
                "analysis": at.context.get("analysis"),
                "summary": at.context.get("summary"),
            })

        task = self._queue.create_task(
            job_id, TaskType.EXTRACT_OPERATIONS,
            depends_on=[ek_task.id],
            context={
                "skill": ek_result.get("skill", {}),
                "abstract": ek_result.get("abstract", {}),
                "sections": sections_with_evidence,
            },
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
            depends_on=[eo_task.id],
            context={
                "abstract": ek_result.get("abstract", {}),
                "skill": ek_result.get("skill", {}),
                "operations": eo_task.result or {},
                "summary": compile_task.result if compile_task else {},
                "sections": sections_data,
                "video_meta": manifest.get("video_meta", {}),
            },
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
