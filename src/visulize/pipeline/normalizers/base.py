"""Base types for source normalizers."""

from __future__ import annotations

from dataclasses import dataclass, field

from visulize.work.models import Reference, Section


@dataclass
class NormalizedSource:
    """Unified representation of any ingested source, ready for task scheduling."""

    sections: list[Section]
    metadata: dict = field(default_factory=dict)
    references: list[Reference] = field(default_factory=list)
