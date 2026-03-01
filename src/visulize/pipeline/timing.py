"""Pipeline timing summary computation."""

from __future__ import annotations

import json
from datetime import datetime
from statistics import median

from visulize.work.models import Task, TaskStatus


def _payload_chars(obj: dict | list | None) -> int:
    """Return character count of JSON-serialized payload, 0 if None/empty."""
    if not obj:
        return 0
    try:
        return len(json.dumps(obj, default=str))
    except (TypeError, ValueError):
        return 0


def compute_pipeline_timing(tasks: list[Task]) -> dict:
    """Compute pipeline timing summary from completed tasks.

    Returns dict with total_wall_seconds, total_task_seconds,
    parallelism_factor, by_task_type, and by_model breakdowns.
    """
    # Filter to completed tasks with valid durations
    timed: list[tuple[Task, float]] = []
    for t in tasks:
        if t.status != TaskStatus.COMPLETED:
            continue
        dur = t.duration_seconds
        if dur is not None:
            timed.append((t, dur))

    if not timed:
        return {
            "total_wall_seconds": 0,
            "total_task_seconds": 0,
            "parallelism_factor": 0,
            "by_task_type": {},
            "by_model": {},
        }

    # Wall time: first claim to last completion
    claim_times = []
    complete_times = []
    for t, _ in timed:
        claim_times.append(datetime.fromisoformat(t.claimed_at))
        complete_times.append(datetime.fromisoformat(t.completed_at))

    wall_seconds = (max(complete_times) - min(claim_times)).total_seconds()
    task_seconds = sum(dur for _, dur in timed)
    parallelism = task_seconds / wall_seconds if wall_seconds > 0 else 0

    # By task type
    by_type: dict[str, dict] = {}
    for t, dur in timed:
        tt = t.type.value if hasattr(t.type, "value") else str(t.type)
        if tt not in by_type:
            by_type[tt] = {"durations": [], "models": {}, "context_chars": [], "result_chars": []}
        by_type[tt]["durations"].append(dur)
        by_type[tt]["context_chars"].append(_payload_chars(t.context))
        by_type[tt]["result_chars"].append(_payload_chars(t.result))
        model = t.agent_model or "unknown"
        by_type[tt]["models"][model] = by_type[tt]["models"].get(model, 0) + 1

    total_context_chars = 0
    total_result_chars = 0

    by_type_out = {}
    for tt, data in by_type.items():
        durs = sorted(data["durations"])
        ctx_chars = data["context_chars"]
        res_chars = data["result_chars"]
        total_ctx = sum(ctx_chars)
        total_res = sum(res_chars)
        total_context_chars += total_ctx
        total_result_chars += total_res
        by_type_out[tt] = {
            "count": len(durs),
            "min_seconds": durs[0],
            "median_seconds": median(durs),
            "max_seconds": durs[-1],
            "total_seconds": sum(durs),
            "models": data["models"],
            "context_chars": {
                "total": total_ctx,
                "median": median(sorted(ctx_chars)),
                "max": max(ctx_chars),
            },
            "result_chars": {
                "total": total_res,
                "median": median(sorted(res_chars)),
                "max": max(res_chars),
            },
        }

    # By model
    by_model: dict[str, dict] = {}
    for t, dur in timed:
        model = t.agent_model or "unknown"
        if model not in by_model:
            by_model[model] = {"task_count": 0, "total_seconds": 0.0}
        by_model[model]["task_count"] += 1
        by_model[model]["total_seconds"] += dur

    for model, data in by_model.items():
        data["avg_seconds"] = data["total_seconds"] / data["task_count"]

    return {
        "total_wall_seconds": wall_seconds,
        "total_task_seconds": task_seconds,
        "parallelism_factor": round(parallelism, 2),
        "total_context_chars": total_context_chars,
        "total_result_chars": total_result_chars,
        "by_task_type": by_type_out,
        "by_model": by_model,
    }
