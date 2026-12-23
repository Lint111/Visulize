# API Reference

Complete reference for all Visulize MCP tools.

## Pipeline Management

### submit_video

Start background video processing.

**Parameters:**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| `url_or_path` | string | yes | YouTube URL or local video file path |
| `options` | dict | no | Override defaults (whisper_model, max_frames, chunk_seconds, etc.) |
| `preset` | string | no | Named preset: "fast", "default", "detailed", "ultra" |
| `force_new` | bool | no | Process the video again in a new job although one exists (default false) |

**Returns:** `{"job_id": "abc123def456", "status": "downloading", "existing_job": false}`

If the video already has a job, nothing is started and that job's status is returned with
`"existing_job": true`, also when it failed or is half done. Videos are matched by video id, so
`youtu.be/ID`, `watch?v=ID` and URLs with extra parameters are the same video. Continue a failed
job with `resume_job`. `submit_job` follows the same rule for video sources.

**Options dict keys:**
- `whisper_model` (str): Whisper model size — "tiny", "base", "small", "medium", "large"
- `max_frames` (int): Maximum keyframes extracted per section
- `chunk_seconds` (float): Target section duration in seconds
- `frame_quality` (int): JPEG quality for extracted frames (1-100)
- `scene_threshold` (float): Scene detection sensitivity (lower = more cuts)
- `max_retries` (int): Retry attempts for failed tasks (default 2)
- `strict_validation` (bool): Reject results with missing required fields
- `export_format` (str): Output format — "full", "compact", "json"

### get_job_status

Check video processing progress.

**Parameters:**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| `job_id` | string | yes | The job ID returned by submit_video |

**Returns:**
```json
{
  "job_id": "abc123def456",
  "status": "ready",
  "progress": 1.0,
  "error": null,
  "tasks": {
    "total": 150, "pending": 0, "claimed": 0, "completed": 150, "failed": 0,
    "by_type": {"analyze_frames": {"total": 46, "pending": 0, ...}}
  }
}
```

**Job statuses:** `downloading` → `transcribing` → `segmenting` → `extracting` → `partial_ready` → `downloading_chunks` → `ready` | `error`

### list_jobs

List all tracked video processing jobs with status.

**Returns:** Array of `{"job_id", "source", "status", "progress"}`

### cancel_job

Cancel a running pipeline and kill its child processes.

**Parameters:**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| `job_id` | string | yes | The job ID to cancel |

### server_health

Check server health: active pipelines, tracked child processes, uptime.

---

## Task Management

### poll_work

Get pending tasks ready for the agent to work on. Does NOT auto-claim.

**Parameters:**
| Name | Type | Required | Default | Description |
|------|------|----------|---------|-------------|
| `job_id` | string | yes | | The job ID |
| `limit` | int | no | 5 | Max tasks to return |
| `compact` | bool | no | false | Return minimal fields only |
| `claim_timeout_minutes` | float | no | 30 | Auto-expire stale claims (0 to disable) |

### poll_and_claim

Atomically poll for ready tasks and claim them in one call. **Recommended over poll_work + claim_task.**

**Parameters:**
| Name | Type | Required | Default | Description |
|------|------|----------|---------|-------------|
| `job_id` | string | yes | | The job ID |
| `limit` | int | no | 5 | Max tasks to poll and claim |
| `compact` | bool | no | false | Return minimal fields only |
| `claim_timeout_minutes` | float | no | 30 | Auto-expire stale claims |
| `agent_model` | string | no | "" | Model identifier for tracking |

**Returns:**
```json
{
  "tasks": [{"id": "...", "type": "analyze_frames", "section_index": 0, "status": "claimed"}],
  "groups": {"0": ["task_id_1"], "1": ["task_id_2"]}
}
```

### claim_task

Claim a single pending task. Returns full task payload.

**Parameters:**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| `task_id` | string | yes | Task to claim |
| `job_id` | string | yes | Job it belongs to |
| `compact` | bool | no | Return minimal fields |
| `agent_model` | string | no | Model identifier |

### batch_claim_tasks

Claim multiple pending tasks atomically.

**Parameters:**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| `task_ids` | string[] | yes | Tasks to claim |
| `job_id` | string | yes | Job they belong to |
| `compact` | bool | no | Return minimal fields |
| `agent_model` | string | no | Model identifier |

### submit_result

Submit completed work for a claimed task. Triggers cascade scheduling.

**Parameters:**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| `task_id` | string | yes | The completed task |
| `job_id` | string | yes | The job ID |
| `result` | dict | yes | Agent output (structure depends on task type) |

**Returns:**
```json
{
  "status": "completed",
  "task_id": "abc123",
  "spawned_tasks": ["def456", "ghi789"],
  "unlocked": [{"id": "def456", "type": "annotate_section", "section_index": 0}],
  "validation_warnings": []
}
```

### batch_submit

Submit results for multiple tasks in one call. Order matters for dependency chains.

**Parameters:**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| `submissions` | dict[] | yes | List of `{"task_id": str, "result": dict}` |
| `job_id` | string | yes | The job ID |

### batch_submit_from_file

Submit multiple task results from a local JSON file.

**Parameters:**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| `file_path` | string | yes | Path to JSON file |
| `job_id` | string | yes | The job ID |

File format: either `{"task_id": result, ...}` dict or `[{"task_id": str, "result": dict}, ...]` array.

### fail_task

Report that a claimed task could not be completed. Triggers auto-retry if retries remain.

**Parameters:**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| `task_id` | string | yes | The failed task |
| `job_id` | string | yes | The job ID |
| `reason` | string | yes | Why the task failed |

### release_task

Release a task you can't complete. Reverts to pending or marks as permanently failed.

**Parameters:**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| `task_id` | string | yes | The task ID |
| `job_id` | string | yes | The job ID |
| `permanent` | bool | no | If true, mark as failed (default: false, revert to pending) |
| `reason` | string | no | Why the task is being released |

### unclaim_task / batch_unclaim_tasks

Manually revert claimed tasks back to pending.

### revert_task

Revert a completed/failed task to pending, clearing its result and retry count.

**Parameters:**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| `task_id` | string | yes | Task to revert |
| `job_id` | string | yes | The job ID |
| `cascade` | bool | no | Also fail downstream tasks |

### get_task

Get full details of a specific task.

**Parameters:**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| `task_id` | string | yes | The task ID |
| `job_id` | string | yes | The job ID |
| `compact` | bool | no | Minimal fields only |
| `fields` | string | no | Comma-separated context field names for selective retrieval |

### search_tasks

Search/filter tasks by type, status, section.

**Parameters:**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| `job_id` | string | yes | The job ID |
| `status` | string | no | Filter: "pending", "claimed", "completed", "failed" |
| `task_type` | string | no | Filter by task type |
| `section_index` | int | no | Filter by section |
| `compact` | bool | no | Minimal fields only |
| `task_id` | string | no | Filter by exact task ID |

---

## Visual Tools

### annotate_frame

Draw bounding boxes, arrows, highlights, and labels on a frame.

### crop_frame

Crop a rectangular region from a frame at full resolution.

### grid_split_frame

Split a frame into a grid of tiles for detailed inspection.

### composite_frame

Apply a chain of visual operations (crop → annotate → callout) to a frame.

### run_ocr

Run OCR on a video frame to extract visible text.

---

## Export

### get_manifest

Get the video manifest with sections, timestamps, and frame paths.

### export_artifacts

Compile all completed results into final documents. Produces:
- `knowledge.md` — Structured tutorial knowledge
- `skill.md` — Actionable skill tree
- `operations.json` — Atomic operations catalog

---

## Maintenance

### delete_job

Delete a job and all its data (job directory, tasks, manifest, frames).

**Parameters:**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| `job_id` | string | yes | Job to delete |

### cleanup_jobs

Delete old ERROR jobs automatically.

**Parameters:**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| `max_age_days` | int | no | Delete ERROR jobs older than this (default 30) |

---

## Task Type Schemas

Each task type has an expected result schema. The schema is injected into the task context under `result_schema` when the task is created. Agents should return results matching the schema structure.

### analyze_frames
```json
{
  "section_topic": "5-8 word technique name",
  "techniques_observed": ["Technique A", "Technique B"],
  "frame_descriptions": [
    {
      "frame_index": 0,
      "description": "One sentence, max 20 words",
      "keep": true,
      "drop_reason": null,
      "contains_node_graph": false,
      "contains_code_block": false,
      "contains_equation": false
    }
  ],
  "region_annotations": [
    {
      "frame_index": 0,
      "type": "box",
      "x": 0.1, "y": 0.2, "w": 0.5, "h": 0.3,
      "label": "Node editor panel"
    }
  ]
}
```

### annotate_section
```json
{
  "title": "Section title",
  "key_techniques": ["Technique A"],
  "summary": "2-3 sentence summary",
  "annotations": [{"type": "box", "label": "..."}]
}
```

### compile_summary
```json
{
  "compiled_summary": "Full synthesized overview text"
}
```

### extract_knowledge
```json
{
  "skills": [{"name": "...", "steps": ["..."]}],
  "principles": ["..."],
  "patterns": ["..."]
}
```

For complete schemas, see `src/visulize/work/schemas.py`.
