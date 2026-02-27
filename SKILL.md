---
name: orchestrator
description: "PBR (Plan-Build-Review) orchestrator for multi-phase agent pipelines with iterative improvement loops. Use when: (1) executing a complex coding task that requires Planner → Builder → Reviewer phases, (2) running a structured Plan-Build-Review pipeline via sessions_spawn, (3) managing .pbr-state.json state machine for long-running builds, (4) any multi-agent workflow that needs Planner-first discipline."
---

# Orchestrator (PBR Pipeline)

Automates the **Plan → Build → Review** pipeline by driving a state machine that sequences `sessions_spawn` calls in the correct order. Supports **iterative improvement loops** — if the Reviewer finds blockers, the pipeline automatically loops back through Plan → Build → Review until clean or max iterations reached.

## When to Use

- New feature spanning multiple files
- Any task where Planner-first discipline is mandatory
- Tasks that need a structured review pass before completion
- Iterative refinement: Review finds issues → Re-plan → Re-build → Re-review

## Quick Start

```bash
# Start a new PBR run (with up to 3 iterations)
cd ~/.openclaw/workspace/skills/orchestrator
uv run python scripts/pbr.py run --task "Add X to Y" --workspace /path/to/project/ --max-iterations 3

# Check current phase and iteration
uv run python scripts/pbr.py status --workspace /path/to/project/

# Mark phase complete (auto-detects verdict from REVIEW.md)
uv run python scripts/pbr.py complete --workspace /path/to/project/

# Explicitly set review verdict
uv run python scripts/pbr.py complete --workspace /path/to/project/ --review-verdict fail

# Get next spawn instruction
uv run python scripts/pbr.py next --workspace /path/to/project/

# Reset everything
uv run python scripts/pbr.py reset --workspace /path/to/project/ --all
```

## State Machine

```
PLAN  →  BUILD  →  REVIEW  →  DONE (if pass or max iterations)
                      ↓
                   (if fail + iterations remaining)
                      ↓
                    PLAN  →  BUILD  →  REVIEW  → ...
```

### Iteration Logic
- Reviewer writes `REVIEW.md` with ❌ blockers → verdict = "fail"
- If `iteration < max_iterations`, pipeline resets all phases and loops back to Plan
- Planner on iteration 2+ receives previous `REVIEW.md` findings and produces a **focused patch plan**
- Converges when: no blockers found (pass) or max iterations reached

### Verdict Detection
1. **Explicit:** `--review-verdict pass|fail` on complete command
2. **Auto-detect:** Scans `REVIEW.md` for ❌ or "blocker" keywords → fail; otherwise → pass

## Phase Agents

| Phase | Model | Prompt source |
|-------|-------|---------------|
| PLAN  | claude-opus-4-6 | task description + review findings (iteration 2+) |
| BUILD | claude-sonnet-4-6 | PLAN.md |
| REVIEW | claude-sonnet-4-6 | PLAN.md + built files |

## Files

- `scripts/pbr.py` — main CLI
- `scripts/test_orchestrator.py` — unit tests
- `.pbr-state.json` — per-workspace state (created at runtime)
