---
name: orchestrator
description: "PBR (Plan-Build-Review) orchestrator for multi-phase agent pipelines. Use when: (1) executing a complex coding task that requires Planner → Builder → Reviewer phases, (2) running a structured Plan-Build-Review pipeline via sessions_spawn, (3) managing .pbr-state.json state machine for long-running builds, (4) any multi-agent workflow that needs Planner-first discipline."
---

# Orchestrator (PBR Pipeline)

Automates the **Plan → Build → Review** pipeline by driving a state machine that sequences `sessions_spawn` calls in the correct order.

## When to Use

- New feature spanning multiple files
- Any task where Planner-first discipline is mandatory
- Tasks that need a structured review pass before completion

## Quick Start

```bash
# Start a new PBR run
cd ~/clawd/skills/orchestrator
uv run python scripts/pbr.py run --task "Add X to Y" --workspace skills/foo/

# Check current phase
uv run python scripts/pbr.py status --workspace skills/foo/

# Advance to next phase manually
uv run python scripts/pbr.py advance --workspace skills/foo/
```

## State Machine

```
PLAN  →  BUILD  →  REVIEW  →  DONE
```

State is stored in `.pbr-state.json` inside the target workspace.

## Phase Agents

| Phase | Model | Prompt source |
|-------|-------|---------------|
| PLAN  | claude-opus-4-6 | task description |
| BUILD | claude-sonnet-4-6 | PLAN.md |
| REVIEW | claude-sonnet-4-6 | PLAN.md + built files |

## Files

- `scripts/pbr.py` — main CLI
- `scripts/test_orchestrator.py` — unit tests
- `.pbr-state.json` — per-workspace state (created at runtime)
