# Changelog

All notable changes to Visulize are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/).

## [1.0.0] - 2026-03-02

### Added
- **Task retry logic**: Failed tasks automatically retry up to `max_retries` times (default 2) before permanently failing
- **Strict validation mode**: `strict_validation` job option rejects results with missing required fields
- **Pipeline recovery**: `resume_pipeline()` detects where a failed pipeline stopped and resumes from that point
- **Job cleanup**: `delete_job()` and `cleanup_stale_jobs()` for managing old/failed jobs
- **Cleanup MCP tools**: `cleanup_jobs` and `delete_job` exposed as MCP tools
- **Whisper model presets**: Each preset maps to an appropriate whisper model size (fast->tiny, default->base, detailed->small, ultra->medium)
- **Frame quality option**: `frame_quality` controls JPEG quality of extracted keyframes (default 85)
- **Scene threshold presets**: Each preset has tuned scene detection thresholds
- **Export format options**: "full" (default), "compact" (summaries only), "json" (structured data)
- **Complete environment variable configuration**: All options overridable via `VISULIZE_*` env vars
- **GitHub Actions CI**: Automated tests on push/PR with Python 3.11 and 3.12
- **Test coverage tracking**: pytest-cov integration with 85%+ target
- **Ruff linting**: Code quality enforcement in CI
- **Integration test suite**: End-to-end pipeline test with mocked external tools
- **PyPI-ready packaging**: Complete metadata, classifiers, entry points
- **API documentation**: MCP tool reference, pipeline stages, schema reference
- **Architecture documentation**: Pipeline flow diagrams, storage layout, threading model
- **Orchestrator guide**: Worker dispatch patterns, recovery procedures

### Changed
- Version bumped from 0.5.0 to 1.0.0
- `validate_result()` now distinguishes between warnings and errors via `validate_result_strict()`
- Validation warnings in orchestrator submit results include separate error/warning classification

### Removed
- Deprecated `run_pipeline()` function (use `run_progressive_pipeline()`)
- Deprecated `run_streaming_pipeline()` function (use `run_progressive_pipeline()`)

### Fixed
- Tasks with missing required result fields no longer silently accepted in strict mode

## [0.5.0] - 2026-03-02

### Added
- Code block extraction from video frames (language-aware)
- Equation extraction with LaTeX rendering
- How-to skill extraction
- Task timing and agent_model tracking
- Progressive two-phase pipeline (default)
- Shared ref_assets for video/transcript reuse
- GPU-accelerated whisper transcription
- Frame variant generation and analysis
- Topic index with heuristic deduplication
- Operation index for per-section operation tracking
- Pyramid distillation for long videos (>20 sections)
- Node graph detection and mermaid diagram generation
- Batch task operations (claim, unclaim, submit)
- Stale claim auto-expiry

### Initial Release Features
- 20-stage task cascade engine (submit -> transcribe -> segment -> analyze -> annotate -> compile -> export)
- MCP server with 24 tools
- Flat-file JSON storage with atomic writes
- Work queue with dependency graph scheduling
- Export pipeline: knowledge.md, skill.md, operations.json
- Frame annotation, OCR, cropping, grid splitting
- Named presets (fast, default, detailed, ultra)
- Process registry with crash recovery
