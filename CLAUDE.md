# CLAUDE.md

## Project Overview

**Visulize** -- A local MCP server that transforms videos into structured knowledge for AI agents. No paid APIs, no subscriptions, all processing runs locally.

## Quick Start

```bash
cd ~/Github/Visulize
source .venv/bin/activate
pip install -e ".[dev]"
```

## Run Tests

```bash
python -m pytest tests/ -v
```

## Run Server

```bash
python -m visulize  # stdio transport
```

## Architecture

MCP server with async work queue. Background thread handles download/transcribe/segment/extract. Agent consumes tasks via poll/claim/submit cycle. Cascading dependencies auto-spawn downstream tasks.

## Key Files

- `src/visulize/server.py` -- MCP tool definitions (12 tools)
- `src/visulize/work/queue.py` -- Task CRUD and state transitions
- `src/visulize/work/scheduler.py` -- Dependency graph, downstream task spawning
- `src/visulize/work/models.py` -- Job, Task, Section dataclasses
- `src/visulize/pipeline/` -- acquire, segment, extract, ocr, annotate
- `src/visulize/export/` -- summary, instructions, skill file generators
- `src/visulize/storage.py` -- Flat file JSON storage

## Dependencies (all local, all free)

yt-dlp, faster-whisper, PySceneDetect, OpenCV, Pillow, EasyOCR, FFmpeg (system)
