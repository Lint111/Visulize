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

    # Build lookup maps for validation
    op_by_id = {op["id"]: op for op in operations if isinstance(op, dict) and "id" in op}
    op_ids = set(op_by_id.keys())

    # Track which operations are actually referenced
    referenced_ops: set[str] = set()

    # Validate operation references in sequences + binding types
    for seq in sequences:
        if not isinstance(seq, dict):
            continue
        for step in seq.get("steps", []):
            # Handle both formats: inline dict {"op": "op_001", ...} and legacy string "op_001"
            step_id = step.get("op") if isinstance(step, dict) else step
            if step_id not in op_ids:
                logger.warning(
                    "Sequence %r references unknown operation %r",
                    seq.get("name", "?"),
                    step_id,
                )
            else:
                referenced_ops.add(step_id)

            # Validate inline bindings against parameter types
            if isinstance(step, dict):
                step_bindings = step.get("bindings", {})
                if isinstance(step_bindings, dict):
                    op = op_by_id.get(step_id, {})
                    params = op.get("parameters", {})
                    if isinstance(params, dict):
                        for param_name, value in step_bindings.items():
                            param_def = params.get(param_name, {})
                            if isinstance(param_def, dict):
                                ptype = param_def.get("type", "")
                                if ptype == "number" and isinstance(value, str):
                                    try:
                                        float(value)
                                    except ValueError:
                                        logger.warning(
                                            "Sequence %r step %r binding %r has string value %r but parameter type is 'number'",
                                            seq.get("name", "?"),
                                            step_id,
                                            param_name,
                                            value,
                                        )

        # Validate legacy flat binding values against parameter types
        bindings = seq.get("bindings", {})
        if not isinstance(bindings, dict):
            continue
        for binding_key, value in bindings.items():
            # binding_key format: "op_001.param_name" or "op_001[0].param_name"
            parts = binding_key.split(".", 1)
            if len(parts) != 2:
                continue
            op_ref = parts[0].split("[")[0]  # strip array index
            param_name = parts[1]
            op = op_by_id.get(op_ref, {})
            params = op.get("parameters", {})
            if not isinstance(params, dict):
                continue
            param_def = params.get(param_name, {})
            if not isinstance(param_def, dict):
                continue
            ptype = param_def.get("type", "")
            if ptype == "number" and isinstance(value, str):
                try:
                    float(value)
                except ValueError:
                    logger.warning(
                        "Sequence %r binding %r has string value %r but parameter type is 'number'",
                        seq.get("name", "?"),
                        binding_key,
                        value,
                    )

    # Validate that all required parameters have bindings in each sequence
    for seq in sequences:
        if not isinstance(seq, dict):
            continue

        # Collect bound params from both inline (per-step) and legacy (flat) formats
        bound_params: dict[str, set[str]] = {}

        # Inline format: each step carries its own bindings
        for step in seq.get("steps", []):
            if isinstance(step, dict):
                step_id = step.get("op", "")
                step_bindings = step.get("bindings", {})
                if isinstance(step_bindings, dict):
                    bound_params.setdefault(step_id, set()).update(step_bindings.keys())

        # Legacy flat format: "op_001.param_name" keys
        bindings = seq.get("bindings", {})
        if isinstance(bindings, dict):
            for binding_key in bindings:
                parts = binding_key.split(".", 1)
                if len(parts) != 2:
                    continue
                op_ref = parts[0].split("[")[0]
                bound_params.setdefault(op_ref, set()).add(parts[1])

        # Bound params are pooled per operation across the sequence, so each
        # (operation, parameter) gap is reported once, in one line per sequence.
        missing: list[str] = []
        for step in seq.get("steps", []):
            step_id = step.get("op") if isinstance(step, dict) else step
            op = op_by_id.get(step_id)
            if op is None:
                continue
            params = op.get("parameters", {})
            if not isinstance(params, dict):
                continue
            for param_name, param_def in params.items():
                if not isinstance(param_def, dict):
                    continue
                gap = f"{step_id}.{param_name}"
                if (param_def.get("required") and param_name not in bound_params.get(step_id, set())
                        and gap not in missing):
                    missing.append(gap)
        if missing:
            logger.warning(
                "Sequence %r has no binding for %d required parameters: %s",
                seq.get("name", "?"), len(missing), ", ".join(missing),
            )

    # Remove dead operations (defined but never referenced by any sequence)
    dead_ops = op_ids - referenced_ops
    if dead_ops:
        logger.info(
            "Pruning %d dead operations not referenced by any sequence",
            len(dead_ops),
        )
        operations = [op for op in operations if isinstance(op, dict) and op.get("id") not in dead_ops]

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
