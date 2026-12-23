"""Flat file storage for jobs, tasks, manifests, and transcripts."""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path

from visulize.work.models import Job, Task, Section, JobStatus

logger = logging.getLogger("visulize.storage")


# One re-entrant lock per job, shared by every Storage on the same data directory.
_job_locks: dict[tuple[str, str], threading.RLock] = {}
_job_locks_guard = threading.Lock()


def _slugify(text: str, max_len: int = 50) -> str:
    """Convert text to a filesystem-safe slug."""
    s = text.lower().strip()
    s = re.sub(r"[^\w\s-]", "", s)
    s = re.sub(r"[\s_]+", "-", s)
    s = re.sub(r"-+", "-", s).strip("-")
    return s[:max_len].rstrip("-")


class Storage:
    def __init__(self, data_dir: Path | str):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)

    def job_lock(self, job_id: str) -> threading.RLock:
        """The lock that every read-modify-write of this job's files must hold.

        The download pipeline creates tasks while the executor claims and submits
        them; without one shared lock the later save drops the other's tasks.
        """
        key = (str(self.data_dir.resolve()), job_id)
        with _job_locks_guard:
            return _job_locks.setdefault(key, threading.RLock())

    # --- Shared reference assets ---

    @property
    def ref_assets_dir(self) -> Path:
        d = self.data_dir / "ref_assets"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def get_ref_dir(self, video_id: str) -> Path:
        """Return (and create) the shared asset directory for *video_id*."""
        d = self.ref_assets_dir / video_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    def has_ref_video(self, video_id: str) -> bool:
        """Check if a full-resolution video exists in ref_assets."""
        ref_dir = self.ref_assets_dir / video_id
        if not ref_dir.is_dir():
            return False
        return any(ref_dir.glob("*.mp4"))

    def get_ref_video_path(self, video_id: str) -> Path | None:
        """Return the path to the shared video file, or None."""
        ref_dir = self.ref_assets_dir / video_id
        if not ref_dir.is_dir():
            return None
        for mp4 in ref_dir.glob("*.mp4"):
            if "_lowres" not in mp4.stem:
                return mp4
        return None

    def get_ref_info(self, video_id: str) -> dict | None:
        """Load yt-dlp info.json from ref_assets."""
        ref_dir = self.ref_assets_dir / video_id
        if not ref_dir.is_dir():
            return None
        for info_file in ref_dir.glob("*.info.json"):
            try:
                return json.loads(info_file.read_text())
            except (json.JSONDecodeError, FileNotFoundError):
                pass
        return None

    def save_ref_info(self, video_id: str, info: dict) -> None:
        """Store yt-dlp info next to the cached transcript so a cache hit keeps the title."""
        ref_dir = self.get_ref_dir(video_id)
        self._atomic_write(ref_dir / f"{video_id}.info.json", json.dumps(info))

    def save_ref_transcript(self, video_id: str, transcript: dict) -> None:
        ref_dir = self.get_ref_dir(video_id)
        self._atomic_write(ref_dir / "transcript.json", json.dumps(transcript, indent=2))

    def load_ref_transcript(self, video_id: str) -> dict | None:
        ref_dir = self.ref_assets_dir / video_id
        path = ref_dir / "transcript.json"
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text())
        except (json.JSONDecodeError, FileNotFoundError) as exc:
            logger.warning("Failed to read ref transcript %s: %s", path, exc)
            return None

    # --- Video resolution ---

    def get_video_path(self, job_id: str) -> Path | None:
        """Resolve the video file for a job.

        Tries three strategies in order:
        1. YouTube: extract video_id from job source → get_ref_video_path
        2. Local file: check if job.source is an existing .mp4
        3. Job directory: scan for .mp4 files in the job dir
        """
        job = self.load_job(job_id)
        if job is None:
            return None

        source = job.source or ""

        # Strategy 1: YouTube / URL — look in ref_assets
        if source.startswith("http"):
            from visulize.pipeline.acquire import extract_video_id
            video_id = extract_video_id(source)
            if video_id is not None:
                path = self.get_ref_video_path(video_id)
                if path is not None:
                    return path

        # Strategy 2: Local file path
        if not source.startswith("http"):
            # A research topic can be longer than a file name may be: Path.exists
            # raises on that, os.path.exists returns False.
            local = Path(source)
            if local.suffix == ".mp4" and os.path.exists(local):
                return local

        # Strategy 3: Scan job directory for .mp4 files
        job_dir = self._resolve_job_dir(job_id)
        if job_dir is not None:
            for mp4 in job_dir.glob("*.mp4"):
                if "_lowres" not in mp4.stem:
                    return mp4

        return None

    # --- Atomic write helper ---

    def _atomic_write(self, path: Path, content: str) -> None:
        """Write *content* to *path* atomically via temp-file + rename."""
        tmp_path: str | None = None
        try:
            fd = tempfile.NamedTemporaryFile(
                mode="w", dir=path.parent, suffix=".tmp", delete=False
            )
            tmp_path = fd.name
            with fd:
                fd.write(content)
                fd.flush()
                os.fsync(fd.fileno())
            os.replace(tmp_path, path)
        except BaseException:
            if tmp_path is not None:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
            raise

    def _resolve_job_dir(self, job_id: str) -> Path | None:
        """Find an existing directory for *job_id* (with optional slug suffix)."""
        exact = self.data_dir / job_id
        if exact.is_dir():
            return exact
        prefix = job_id + "-"
        for d in self.data_dir.iterdir():
            if d.is_dir() and d.name.startswith(prefix):
                return d
        return None

    def get_job_dir(self, job_id: str) -> Path:
        resolved = self._resolve_job_dir(job_id)
        if resolved is not None:
            return resolved
        d = self.data_dir / job_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    def set_job_label(self, job_id: str, label: str) -> Path:
        """Rename the job directory to ``{job_id}-{slug}`` for readability.

        No-op if the directory already has a slug suffix.
        Returns the (possibly renamed) directory path.
        """
        current = self._resolve_job_dir(job_id) or (self.data_dir / job_id)
        if "-" in current.name[len(job_id):]:
            return current  # already labelled
        slug = _slugify(label)
        if not slug:
            return current
        target = self.data_dir / f"{job_id}-{slug}"
        if current.exists() and not target.exists():
            current.rename(target)
        return target

    # --- Jobs ---

    def save_job(self, job: Job) -> None:
        job_dir = self.get_job_dir(job.id)
        self._atomic_write(job_dir / "job.json", json.dumps(job.to_dict(), indent=2))

    def load_job(self, job_id: str) -> Job | None:
        resolved = self._resolve_job_dir(job_id)
        if resolved is None:
            return None
        path = resolved / "job.json"
        if not path.exists():
            return None
        try:
            return Job.from_dict(json.loads(path.read_text()))
        except (json.JSONDecodeError, FileNotFoundError) as exc:
            logger.warning("Failed to read %s: %s", path, exc)
            return None

    def list_jobs(self) -> list[Job]:
        jobs = []
        for d in self.data_dir.iterdir():
            if d.is_dir() and (d / "job.json").exists():
                path = d / "job.json"
                try:
                    jobs.append(Job.from_dict(json.loads(path.read_text())))
                except (json.JSONDecodeError, FileNotFoundError) as exc:
                    logger.warning("Skipping corrupt job file %s: %s", path, exc)
        return jobs

    def delete_job(self, job_id: str) -> bool:
        """Delete a job directory and all its contents. Returns True if deleted."""
        import shutil
        resolved = self._resolve_job_dir(job_id)
        if resolved is None:
            return False
        shutil.rmtree(resolved)
        return True

    def cleanup_stale_jobs(self, max_age_days: int = 30) -> list[str]:
        """Delete ERROR jobs older than max_age_days. Returns list of deleted job IDs."""
        from datetime import datetime, timezone, timedelta
        cutoff = datetime.now(timezone.utc) - timedelta(days=max_age_days)
        deleted = []
        for job in self.list_jobs():
            if job.status == JobStatus.ERROR:
                try:
                    updated = datetime.fromisoformat(job.updated_at)
                    if updated < cutoff:
                        if self.delete_job(job.id):
                            deleted.append(job.id)
                except (ValueError, TypeError):
                    pass
        return deleted

    # --- Tasks ---

    def save_tasks(self, job_id: str, tasks: list[Task]) -> None:
        job_dir = self.get_job_dir(job_id)
        data = [t.to_dict() for t in tasks]
        self._atomic_write(job_dir / "work_log.json", json.dumps(data, indent=2))

    def load_tasks(self, job_id: str) -> list[Task]:
        resolved = self._resolve_job_dir(job_id)
        if resolved is None:
            return []
        path = resolved / "work_log.json"
        if not path.exists():
            return []
        try:
            return [Task.from_dict(d) for d in json.loads(path.read_text())]
        except (json.JSONDecodeError, FileNotFoundError) as exc:
            logger.warning("Failed to read %s: %s", path, exc)
            return []

    def archive_tasks(self, job_id: str, tasks: list[Task], reason: str) -> None:
        """Append replaced tasks to superseded_tasks.json so a rerun never loses results."""
        path = self.get_job_dir(job_id) / "superseded_tasks.json"
        entries: list = []
        if path.exists():
            try:
                entries = json.loads(path.read_text())
            except json.JSONDecodeError as exc:
                logger.warning("Resetting unreadable %s: %s", path, exc)
        entries.append({
            "archived_at": datetime.now(timezone.utc).isoformat(),
            "reason": reason,
            "tasks": [t.to_dict() for t in tasks],
        })
        self._atomic_write(path, json.dumps(entries, indent=2))

    def update_task(self, job_id: str, task: Task) -> None:
        tasks = self.load_tasks(job_id)
        for i, t in enumerate(tasks):
            if t.id == task.id:
                tasks[i] = task
                break
        self.save_tasks(job_id, tasks)

    # --- Manifest ---

    def save_manifest(self, job_id: str, sections: list[Section], video_meta: dict) -> None:
        job_dir = self.get_job_dir(job_id)
        data = {
            "video_meta": video_meta,
            "sections": [s.to_dict() for s in sections],
        }
        self._atomic_write(job_dir / "manifest.json", json.dumps(data, indent=2))

    def update_manifest_sections(self, job_id: str, sections: list[dict]) -> None:
        """Replace the manifest's sections with enriched data from the cascade.

        Called after annotate tasks complete so the manifest reflects the refined
        section structure (section_index, titles, analysis, etc.) rather than the
        original pre-refinement chunks.
        """
        manifest = self.load_manifest(job_id)
        if manifest is None:
            return
        job_dir = self._resolve_job_dir(job_id) or self.get_job_dir(job_id)

        # Preserve source_ref from the prior manifest when the caller did not
        # supply one — the enrichment pipeline strips it otherwise, which
        # breaks per-source-type reference labeling at export time.
        prior_refs: dict[int, dict] = {}
        for sec in manifest.get("sections", []) or []:
            idx = sec.get("index", sec.get("section_index"))
            ref = sec.get("source_ref")
            if idx is not None and ref:
                prior_refs[idx] = ref

        # Convert absolute keyframe paths to job-dir-relative for portability
        for sec in sections:
            paths = sec.get("keyframe_paths", [])
            sec["keyframe_paths"] = [
                self._make_relative(p, job_dir) for p in paths
            ]
            if not sec.get("source_ref"):
                idx = sec.get("section_index", sec.get("index"))
                if idx in prior_refs:
                    sec["source_ref"] = prior_refs[idx]

        manifest["sections"] = sections
        self._atomic_write(job_dir / "manifest.json", json.dumps(manifest, indent=2))

    def _make_relative(self, path_str: str, job_dir: Path) -> str:
        """Convert an absolute path to relative from job_dir if it's inside it."""
        try:
            rel = Path(path_str).relative_to(job_dir)
            return str(rel)
        except ValueError:
            # Path might reference the old (pre-rename) job directory;
            # extract the portion after /sections/ and keep it relative.
            marker = "/sections/"
            idx = path_str.find(marker)
            if idx != -1:
                return path_str[idx + 1:]  # "sections/000/keyframes/..."
            return path_str

    def load_manifest(self, job_id: str) -> dict | None:
        resolved = self._resolve_job_dir(job_id)
        if resolved is None:
            return None
        path = resolved / "manifest.json"
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text())
        except (json.JSONDecodeError, FileNotFoundError) as exc:
            logger.warning("Failed to read %s: %s", path, exc)
            return None

    # --- Transcript ---

    def save_transcript(self, job_id: str, transcript: dict) -> None:
        job_dir = self.get_job_dir(job_id)
        self._atomic_write(job_dir / "transcript.json", json.dumps(transcript, indent=2))

    def load_transcript(self, job_id: str) -> dict | None:
        resolved = self._resolve_job_dir(job_id)
        if resolved is None:
            return None
        path = resolved / "transcript.json"
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text())
        except (json.JSONDecodeError, FileNotFoundError) as exc:
            logger.warning("Failed to read %s: %s", path, exc)
            return None

    # --- Topic Index ---

    def save_topic_index(self, job_id: str, index) -> None:
        from visulize.topic_index import TopicIndex
        job_dir = self.get_job_dir(job_id)
        self._atomic_write(
            job_dir / "topic_index.json", json.dumps(index.to_dict(), indent=2)
        )

    def load_topic_index(self, job_id: str):
        from visulize.topic_index import TopicIndex
        resolved = self._resolve_job_dir(job_id)
        if resolved is None:
            return None
        path = resolved / "topic_index.json"
        if not path.exists():
            return None
        try:
            return TopicIndex.from_dict(json.loads(path.read_text()))
        except (json.JSONDecodeError, FileNotFoundError) as exc:
            logger.warning("Failed to read %s: %s", path, exc)
            return None

    # --- Operation Index ---

    def save_operation_index(self, job_id: str, index) -> None:
        from visulize.operation_index import OperationIndex
        job_dir = self.get_job_dir(job_id)
        self._atomic_write(
            job_dir / "operation_index.json", json.dumps(index.to_dict(), indent=2)
        )

    def load_operation_index(self, job_id: str):
        from visulize.operation_index import OperationIndex
        resolved = self._resolve_job_dir(job_id)
        if resolved is None:
            return None
        path = resolved / "operation_index.json"
        if not path.exists():
            return None
        try:
            return OperationIndex.from_dict(json.loads(path.read_text()))
        except (json.JSONDecodeError, FileNotFoundError) as exc:
            logger.warning("Failed to read %s: %s", path, exc)
            return None

    # --- Search Index ---

    def save_search_index(self, job_id: str, index: dict) -> None:
        """Write search_index.json to the job's output directory."""
        job_dir = self.get_job_dir(job_id)
        output_dir = job_dir / "output"
        output_dir.mkdir(parents=True, exist_ok=True)
        self._atomic_write(output_dir / "search_index.json", json.dumps(index, indent=2))

    def load_search_index(self, job_id: str) -> dict | None:
        """Load search_index.json from job output directory."""
        resolved = self._resolve_job_dir(job_id)
        if resolved is None:
            return None
        path = resolved / "output" / "search_index.json"
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text())
        except (json.JSONDecodeError, FileNotFoundError) as exc:
            logger.warning("Failed to read %s: %s", path, exc)
            return None

    def list_completed_job_dirs(self) -> list[Path]:
        """Return job directories that have exported artifacts (output/knowledge.md)."""
        result = []
        for d in sorted(self.data_dir.iterdir()):
            if not d.is_dir() or d.name == "ref_assets":
                continue
            if (d / "output" / "knowledge.md").exists():
                result.append(d)
        return result

    # --- Synthesis ---

    @property
    def synthesis_dir(self) -> Path:
        d = self.data_dir / "synthesis"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _synthesis_topic_dir(self, slug: str) -> Path:
        d = self.synthesis_dir / slug
        d.mkdir(parents=True, exist_ok=True)
        return d

    def save_synthesis_meta(self, slug: str, meta: dict) -> None:
        topic_dir = self._synthesis_topic_dir(slug)
        self._atomic_write(topic_dir / "meta.json", json.dumps(meta, indent=2))

    def load_synthesis_meta(self, slug: str) -> dict | None:
        path = self.synthesis_dir / slug / "meta.json"
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text())
        except (json.JSONDecodeError, FileNotFoundError) as exc:
            logger.warning("Failed to read %s: %s", path, exc)
            return None

    def save_synthesis_doc(self, slug: str, content: str) -> None:
        topic_dir = self._synthesis_topic_dir(slug)
        self._atomic_write(topic_dir / "synthesis.md", content)

    def load_synthesis_doc(self, slug: str) -> str | None:
        path = self.synthesis_dir / slug / "synthesis.md"
        if not path.exists():
            return None
        try:
            return path.read_text()
        except FileNotFoundError:
            return None

    def append_synthesis_feedback(self, slug: str, feedback: dict) -> None:
        topic_dir = self._synthesis_topic_dir(slug)
        path = topic_dir / "feedback.jsonl"
        with open(path, "a") as f:
            f.write(json.dumps(feedback) + "\n")

    def load_synthesis_feedback(
        self, slug: str, *, unprocessed_only: bool = False
    ) -> list[dict]:
        path = self.synthesis_dir / slug / "feedback.jsonl"
        if not path.exists():
            return []
        entries = []
        for line in path.read_text().splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if unprocessed_only and entry.get("processed", False):
                continue
            entries.append(entry)
        return entries

    def mark_synthesis_feedback_processed(self, slug: str) -> None:
        entries = self.load_synthesis_feedback(slug)
        if not entries:
            return
        topic_dir = self._synthesis_topic_dir(slug)
        path = topic_dir / "feedback.jsonl"
        lines = []
        for entry in entries:
            entry["processed"] = True
            lines.append(json.dumps(entry))
        self._atomic_write(path, "\n".join(lines) + "\n")

    def list_synthesis_topics(self) -> list[dict]:
        synth_dir = self.data_dir / "synthesis"
        if not synth_dir.is_dir():
            return []
        topics = []
        for d in sorted(synth_dir.iterdir()):
            if not d.is_dir():
                continue
            meta_path = d / "meta.json"
            if not meta_path.exists():
                continue
            try:
                topics.append(json.loads(meta_path.read_text()))
            except (json.JSONDecodeError, FileNotFoundError) as exc:
                logger.warning("Skipping corrupt synthesis meta %s: %s", meta_path, exc)
        return topics

    # --- Frame Variants ---

    def _variant_manifest_path(self, job_id: str, section_index: int) -> Path:
        job_dir = self.get_job_dir(job_id)
        return job_dir / "sections" / f"{section_index:03d}" / "keyframes" / "variants" / "manifest.json"

    def save_variant(
        self,
        job_id: str,
        section_index: int,
        source_frame: str,
        variant_path: str,
        metadata: dict,
    ) -> None:
        """Record a generated frame variant in the section's variant manifest."""
        manifest_path = self._variant_manifest_path(job_id, section_index)
        manifest_path.parent.mkdir(parents=True, exist_ok=True)

        manifest: dict = {}
        if manifest_path.exists():
            try:
                manifest = json.loads(manifest_path.read_text())
            except (json.JSONDecodeError, FileNotFoundError):
                pass

        entry = dict(metadata)
        entry["variant"] = Path(variant_path).name

        manifest.setdefault(source_frame, []).append(entry)
        self._atomic_write(manifest_path, json.dumps(manifest, indent=2))

    def load_variants(
        self, job_id: str, section_index: int, source_frame: str
    ) -> list[dict]:
        """Load all variant entries for a source frame."""
        manifest_path = self._variant_manifest_path(job_id, section_index)
        if not manifest_path.exists():
            return []
        try:
            manifest = json.loads(manifest_path.read_text())
        except (json.JSONDecodeError, FileNotFoundError):
            return []
        return manifest.get(source_frame, [])

    def get_best_variant(
        self, job_id: str, section_index: int, source_frame: str, purpose: str
    ) -> Path | None:
        """Return the path to a variant matching the given purpose, or None."""
        variants = self.load_variants(job_id, section_index, source_frame)
        for v in variants:
            if v.get("purpose") == purpose:
                manifest_dir = self._variant_manifest_path(job_id, section_index).parent
                candidate = manifest_dir / v["variant"]
                if candidate.exists():
                    return candidate
        return None
