"""Compile EXTRACT_OPERATIONS results into operations.json."""

from __future__ import annotations

import json
import logging
from pathlib import Path

logger = logging.getLogger("visulize.export.operations")


def compile_operations(context: dict, output_dir: Path) -> Path:
    """Compile operations manifest from EXTRACT_OPERATIONS result.

    Reads operations and sequences from the task result, validates that
    operation references in sequences point to defined operations, and
    writes ``operations.json`` to *output_dir*.

    Returns the path to the written file.
    """
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    operations = context.get("operations", [])
    sequences = context.get("sequences", [])
    domain = context.get("domain", "")
    categories = context.get("operation_categories", [])

    # Build lookup set for validation
    op_ids = {op.get("id") for op in operations if isinstance(op, dict)}

    # Validate operation references in sequences
    for seq in sequences:
        if not isinstance(seq, dict):
            continue
        for step in seq.get("steps", []):
            if step not in op_ids:
                logger.warning(
                    "Sequence %r references unknown operation %r",
                    seq.get("name", "?"),
                    step,
                )

    abstract_categories = context.get("abstract_categories", [])

    manifest = {
        "domain": domain,
        "abstract_categories": abstract_categories,
        "operation_categories": categories,
        "operations": operations,
        "sequences": sequences,
    }

    output_path = output_dir / "operations.json"
    output_path.write_text(json.dumps(manifest, indent=2))
    return output_path
