"""Data models for jobs, tasks, and sections."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import StrEnum


class JobStatus(StrEnum):
    DOWNLOADING = "downloading"
    TRANSCRIBING = "transcribing"
    SEGMENTING = "segmenting"
    EXTRACTING = "extracting"
    PARTIAL_READY = "partial_ready"
    DOWNLOADING_CHUNKS = "downloading_chunks"
    READY = "ready"
    ERROR = "error"


class TaskType(StrEnum):
    REFINE_SCENES = "refine_scenes"
    ANALYZE_FRAMES = "analyze_frames"
    SUMMARIZE_TRANSCRIPT = "summarize_transcript"
    OCR_REVIEW = "ocr_review"
    ANNOTATE_SECTION = "annotate_section"
    COMPILE_SUMMARY = "compile_summary"
    EXTRACT_SKILL = "extract_skill"
    ABSTRACT_KNOWLEDGE = "abstract_knowledge"
    EXTRACT_KNOWLEDGE = "extract_knowledge"
    EXTRACT_OPERATIONS = "extract_operations"
    EXTRACT_SECTION_OPERATIONS = "extract_section_operations"
    CONSOLIDATE_OPERATIONS = "consolidate_operations"
    ANALYZE_NODE_GRAPH = "analyze_node_graph"
    GENERATE_VARIANTS = "generate_variants"
    ANALYZE_VARIANT = "analyze_variant"
    CONSOLIDATE_TOPICS = "consolidate_topics"
    COMPILE_DOCUMENTS = "compile_documents"
    DISTILL_CHUNK = "distill_chunk"
    EXTRACT_CODE_BLOCKS = "extract_code_blocks"
    EXTRACT_EQUATIONS = "extract_equations"
    DERIVE_SHADER_MATH = "derive_shader_math"
    SEARCH_SOURCES = "search_sources"
    TRIAGE_SOURCES = "triage_sources"


class TaskStatus(StrEnum):
    PENDING = "pending"
    CLAIMED = "claimed"
    COMPLETED = "completed"
    FAILED = "failed"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class Job:
    id: str
    source: str
    status: JobStatus
    progress: float
    options: dict
    created_at: str
    updated_at: str
    error: str | None = None
    highres_chunks: dict | None = None
    deferred_sources: list[dict] | None = None
    title: str | None = None

    @classmethod
    def create(cls, source: str, options: dict | None = None, title: str | None = None) -> Job:
        now = _now_iso()
        return cls(
            id=uuid.uuid4().hex[:12],
            source=source,
            status=JobStatus.DOWNLOADING,
            progress=0.0,
            options=options or {},
            created_at=now,
            updated_at=now,
            title=title,
        )

    def update_status(self, status: JobStatus, progress: float | None = None) -> None:
        self.status = status
        if progress is not None:
            self.progress = progress
        self.updated_at = _now_iso()

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "source": self.source,
            "status": str(self.status),
            "progress": self.progress,
            "options": self.options,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "error": self.error,
            "highres_chunks": self.highres_chunks,
            "deferred_sources": self.deferred_sources,
            "title": self.title,
        }

    @classmethod
    def from_dict(cls, d: dict) -> Job:
        return cls(
            id=d["id"],
            source=d["source"],
            status=JobStatus(d["status"]),
            progress=d["progress"],
            options=d["options"],
            created_at=d["created_at"],
            updated_at=d["updated_at"],
            error=d.get("error"),
            highres_chunks=d.get("highres_chunks"),
            deferred_sources=d.get("deferred_sources"),
            title=d.get("title"),
        )


@dataclass
class SourceRef:
    source_id: str
    source_type: str  # "video" | "pdf" | "web" | "text"
    title: str
    url: str | None
    location: str  # "pages 12-15" | "0:23:45-0:27:30" | "section 3"

    def to_dict(self) -> dict:
        return {
            "source_id": self.source_id,
            "source_type": self.source_type,
            "title": self.title,
            "url": self.url,
            "location": self.location,
        }

    @classmethod
    def from_dict(cls, d: dict) -> SourceRef:
        return cls(
            source_id=d["source_id"],
            source_type=d["source_type"],
            title=d["title"],
            url=d.get("url"),
            location=d.get("location", ""),
        )


@dataclass
class Reference:
    title: str
    url: str | None
    doi: str | None
    context: str
    relevance: float

    def to_dict(self) -> dict:
        return {
            "title": self.title,
            "url": self.url,
            "doi": self.doi,
            "context": self.context,
            "relevance": self.relevance,
        }

    @classmethod
    def from_dict(cls, d: dict) -> Reference:
        return cls(
            title=d["title"],
            url=d.get("url"),
            doi=d.get("doi"),
            context=d.get("context", ""),
            relevance=d.get("relevance", 0.0),
        )


@dataclass
class Section:
    index: int
    start: float
    end: float
    transcript: str
    keyframe_paths: list[str] = field(default_factory=list)
    source_ref: SourceRef | None = None

    @property
    def duration(self) -> float:
        return self.end - self.start

    def to_dict(self) -> dict:
        return {
            "index": self.index,
            "start": self.start,
            "end": self.end,
            "transcript": self.transcript,
            "keyframe_paths": self.keyframe_paths,
            "source_ref": self.source_ref.to_dict() if self.source_ref else None,
        }

    @classmethod
    def from_dict(cls, d: dict) -> Section:
        return cls(
            index=d["index"],
            start=d["start"],
            end=d["end"],
            transcript=d["transcript"],
            keyframe_paths=d.get("keyframe_paths", []),
            source_ref=SourceRef.from_dict(d["source_ref"]) if d.get("source_ref") else None,
        )


@dataclass
class Task:
    id: str
    job_id: str
    type: TaskType
    status: TaskStatus
    section_index: int | None
    depends_on: list[str]
    context: dict
    result: dict | None = None
    claimed_at: str | None = None
    completed_at: str | None = None
    error: str | None = None
    agent_model: str | None = None
    retry_count: int = 0
    max_retries: int = 2

    @property
    def duration_seconds(self) -> float | None:
        """Seconds from claim to completion. None if timestamps missing."""
        if not self.claimed_at or not self.completed_at:
            return None
        try:
            claimed = datetime.fromisoformat(self.claimed_at)
            completed = datetime.fromisoformat(self.completed_at)
            return (completed - claimed).total_seconds()
        except (ValueError, TypeError):
            return None

    @classmethod
    def create(
        cls,
        job_id: str,
        task_type: TaskType,
        context: dict,
        section_index: int | None = None,
        depends_on: list[str] | None = None,
        agent_model: str | None = None,
        max_retries: int = 2,
    ) -> Task:
        return cls(
            id=uuid.uuid4().hex[:12],
            job_id=job_id,
            type=task_type,
            status=TaskStatus.PENDING,
            section_index=section_index,
            depends_on=depends_on or [],
            context=context,
            agent_model=agent_model,
            max_retries=max_retries,
        )

    def claim(self, agent_model: str | None = None) -> None:
        self.status = TaskStatus.CLAIMED
        self.claimed_at = _now_iso()
        if agent_model:
            self.agent_model = agent_model

    def complete(self, result: dict) -> None:
        self.status = TaskStatus.COMPLETED
        self.result = result
        self.completed_at = _now_iso()

    def fail(self, reason: str, *, permanent: bool = False) -> None:
        if not permanent and self.retry_count < self.max_retries:
            self.retry_count += 1
            self.status = TaskStatus.PENDING
            self.error = None
            self.claimed_at = None
        else:
            self.status = TaskStatus.FAILED
            self.error = reason

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "job_id": self.job_id,
            "type": str(self.type),
            "status": str(self.status),
            "section_index": self.section_index,
            "depends_on": self.depends_on,
            "context": self.context,
            "result": self.result,
            "claimed_at": self.claimed_at,
            "completed_at": self.completed_at,
            "error": self.error,
            "agent_model": self.agent_model,
            "retry_count": self.retry_count,
            "max_retries": self.max_retries,
        }

    @classmethod
    def from_dict(cls, d: dict) -> Task:
        try:
            status = TaskStatus(d["status"])
        except ValueError:
            import logging
            logging.getLogger(__name__).warning(
                "Unknown task status '%s' for task %s, defaulting to PENDING",
                d["status"], d.get("id"),
            )
            status = TaskStatus.PENDING

        return cls(
            id=d["id"],
            job_id=d["job_id"],
            type=TaskType(d["type"]),
            status=status,
            section_index=d.get("section_index"),
            depends_on=d.get("depends_on", []),
            context=d.get("context", {}),
            result=d.get("result"),
            claimed_at=d.get("claimed_at"),
            completed_at=d.get("completed_at"),
            error=d.get("error"),
            agent_model=d.get("agent_model"),
            retry_count=d.get("retry_count", 0),
            max_retries=d.get("max_retries", 2),
        )
