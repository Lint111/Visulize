# Agent Documentation Design

**Date:** 2026-02-27
**Status:** Implemented

## Problem

Agents connecting to the Visulize MCP server had no structured guidance on how to interact with the 18-tool API, manage the 10-stage cascading pipeline, dispatch sub-agents for parallel processing, or avoid common pitfalls (malformed schemas, stale claims, frame path loss).

## Decision

Three files following the AGENT.md + skills pattern used by Claude Code:

### AGENT.md (repo root)

The contract. Auto-loaded by Claude Code when the project is opened. Contains:
- Pipeline overview with wave-based parallelization diagram
- MCP tool quick reference (18 tools, grouped by role)
- Task lifecycle state machine
- Result schema contract
- Rules and anti-patterns checklist
- Configuration reference

### .claude/skills/visulize-orchestrator.md

Skill for the lead agent managing the full pipeline. Contains:
- Phase 1-3 workflow (submit, parallel waves, export)
- Sub-agent dispatch patterns using Task tool
- Optimal batch sizes by video length
- Progress monitoring via get_job_status by_type breakdown
- Recovery after session crash
- Pre/during/post checklist

### .claude/skills/visulize-worker.md

Skill for sub-agents processing individual tasks. Contains:
- Per-task-type guide with exact input/output shapes for all 10 task types
- Common mistakes table with consequences and fixes
- Submission pattern

## Alternatives Considered

1. **Single AGENT.md** -- Too long, mixes orchestration with worker concerns
2. **AGENT.md + single skill** -- One skill can't serve both orchestrator and worker roles well

## Key Design Decisions

- Orchestrator processes serial tasks (wave 4) itself rather than dispatching, because they need full pipeline context
- Worker skill includes exact JSON examples per task type, not just schema references, because agents produce better output with concrete examples
- Anti-patterns table derived from 3 stress test experience reports
