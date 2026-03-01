"""Pipeline timing summary computation."""

from __future__ import annotations

from datetime import datetime
from statistics import median

from visulize.work.models import Task, TaskStatus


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
            by_type[tt] = {"durations": [], "models": {}}
        by_type[tt]["durations"].append(dur)
        model = t.agent_model or "unknown"
        by_type[tt]["models"][model] = by_type[tt]["models"].get(model, 0) + 1

    by_type_out = {}
    for tt, data in by_type.items():
        durs = sorted(data["durations"])
        by_type_out[tt] = {
            "count": len(durs),
            "min_seconds": durs[0],
            "median_seconds": median(durs),
            "max_seconds": durs[-1],
            "total_seconds": sum(durs),
            "models": data["models"],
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
        "by_task_type": by_type_out,
        "by_model": by_model,
    }
