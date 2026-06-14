# pbr-orchestrator

**Plan → Build → Review** pipeline for AI agent sub-tasks. A small state machine
that sequences Planner, Builder, and Reviewer phases — and iteratively loops
back through Plan → Build → Review when the reviewer reports blockers, until
the work is clean or the iteration cap is reached.

The orchestrator is deliberately transport-agnostic: it does not call any
agent-spawning API directly. Instead, each `pbr next` invocation returns a
JSON **spawn instruction** (label, model, prompt, timeout) that the hosting
agent executes. State lives in a per-workspace `.pbr-state.json` file, written
atomically.

## Install

```bash
pip install pbr-orchestrator
# or, in a uv project:
uv add pbr-orchestrator
```

## Quick start

```bash
# Start a new PBR run (up to 3 iterations)
pbr run --task "Add X to Y" --workspace /path/to/project/ --max-iterations 3

# Show current phase and iteration
pbr status --workspace /path/to/project/

# Mark the current phase complete (auto-detects pass/fail from REVIEW.md)
pbr complete --workspace /path/to/project/

# Get the next spawn instruction (JSON)
pbr next --workspace /path/to/project/

# Reset everything
pbr reset --workspace /path/to/project/ --all
```

## State machine

```
PLAN → BUILD → REVIEW → DONE                     (review passes, or cap hit)
                  │
                  └─ fail + iterations remaining ─┐
                                                  ▼
                                       PLAN → BUILD → REVIEW → ...
```

On iteration 2+, the Planner receives the previous `REVIEW.md` and produces a
focused patch plan rather than starting from scratch.

## Phase defaults

| Phase  | Default model         | Prompt source                                |
|--------|-----------------------|----------------------------------------------|
| PLAN   | claude-opus-4-6       | task description (+ prior REVIEW.md if any)  |
| BUILD  | claude-sonnet-4-6     | `PLAN.md`                                    |
| REVIEW | claude-sonnet-4-6     | `PLAN.md` + built files                      |

Models, timeouts, retries, and prompt templates are all overridable via CLI
flags. See `pbr run --help`.

## Verdict detection

1. **Explicit:** `pbr complete --review-verdict pass|fail`
2. **Auto:** scans `REVIEW.md` for ❌ or "blocker" keywords → fail; otherwise → pass

## License

Apache-2.0
