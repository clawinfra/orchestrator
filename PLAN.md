# PBR Orchestrator Skill — Technical Spec

## 1. Architecture Overview

The PBR orchestrator automates the Plan → Build → Review pipeline by generating structured instructions that the hosting OpenClaw agent executes. It does **not** call `sessions_spawn` directly — instead it operates as a **state machine** that:

1. Reads current state from `.pbr-state.json`
2. Determines the next phase to run
3. Outputs a spawn instruction (task prompt + model + label) for the agent to execute
4. Waits for the agent to report completion, then advances state

### Data Flow

```
User/Agent
  │
  ▼
pbr.py run --task "..." --workspace skills/foo/
  │
  ├─► Phase 1: PLAN
  │     Input:  task description
  │     Output: workspace/PLAN.md
  │     Agent:  sessions_spawn(planner prompt, opus model)
  │
  ├─► Phase 2: BUILD
  │     Input:  workspace/PLAN.md
  │     Output: workspace/**/*.py, tests/, etc.
  │     Agent:  sessions_spawn(builder prompt + PLAN.md, sonnet model)
  │
  ├─► Phase 3: REVIEW
  │     Input:  workspace/PLAN.md + all code files
  │     Output: workspace/REVIEW.md, test results, patches
  │     Agent:  sessions_spawn(reviewer prompt + PLAN.md + code, sonnet model)
  │
  └─► Report: workspace/.pbr-state.json (final), stdout summary
```

### Execution Model: Agent-Driven Loop

The CLI is invoked repeatedly by the agent (or once in `--auto` mode where the agent loops internally). Each invocation:

```
pbr.py next --workspace skills/foo/
```

Returns a JSON instruction:

```json
{
  "action": "spawn",
  "label": "pbr-build-hybrid-memory",
  "model": "anthropic/claude-sonnet-4-6",
  "task": "... full prompt with context ...",
  "timeout_seconds": 600
}
```

Or `{"action": "done", "summary": "..."}` when all phases complete.

The agent reads this JSON, calls `sessions_spawn`, waits for completion, then calls `pbr.py next` again. This keeps the orchestrator pure Python with no OpenClaw API dependency.

**Alternative (API mode):** If `OPENCLAW_API_URL` and `OPENCLAW_API_TOKEN` env vars are set, the orchestrator can directly POST to `/api/sessions/spawn` and poll for completion. This enables fully autonomous execution without agent involvement. Document both paths; implement API mode as optional.

---

## 2. File Structure

```
skills/orchestrator/
├── SKILL.md                 # Skill documentation for the agent
├── PLAN.md                  # This file
├── pyproject.toml           # uv project config
├── scripts/
│   └── pbr.py               # CLI entry point
├── src/
│   └── pbr/
│       ├── __init__.py      # Public API: run_pipeline(), next_phase()
│       ├── cli.py           # Click CLI
│       ├── pipeline.py      # Core orchestration logic
│       ├── state.py         # .pbr-state.json management
│       ├── phases.py        # Phase definitions + prompt templates
│       ├── spawner.py       # Spawn instruction generation + optional API mode
│       └── templates/
│           ├── planner.md   # Default planner prompt template
│           ├── builder.md   # Default builder prompt template
│           └── reviewer.md  # Default reviewer prompt template
└── tests/
    ├── test_state.py
    ├── test_phases.py
    ├── test_pipeline.py
    └── test_spawner.py
```

### Function Signatures

#### `src/pbr/__init__.py`
```python
def run_pipeline(
    task: str,
    workspace: str | Path,
    *,
    planner_model: str = "anthropic/claude-opus-4-6",
    builder_model: str = "anthropic/claude-sonnet-4-6",
    reviewer_model: str = "anthropic/claude-sonnet-4-6",
    skip_phases: list[str] | None = None,       # ["plan"] to skip planning
    custom_prompts: dict[str, str] | None = None, # {"plan": "custom prompt..."}
    create_repo: str | None = None,               # "clawinfra/repo-name"
    timeout: int = 600,                            # per-phase timeout seconds
    retries: int = 1,                              # retry count per phase
    api_mode: bool = False,                        # use OpenClaw API directly
) -> PipelineResult: ...

def next_phase(workspace: str | Path) -> SpawnInstruction | DoneResult: ...
```

#### `src/pbr/state.py`
```python
@dataclass
class PhaseRecord:
    name: str                    # "plan" | "build" | "review"
    status: str                  # "pending" | "running" | "completed" | "failed" | "skipped"
    started_at: str | None       # ISO timestamp
    completed_at: str | None
    duration_seconds: float | None
    artifacts: list[str]         # relative file paths produced
    attempt: int                 # current attempt number
    error: str | None

@dataclass
class PBRState:
    task: str
    workspace: str
    created_at: str
    phases: dict[str, PhaseRecord]  # keyed by phase name
    current_phase: str | None
    config: dict                    # models, timeouts, etc.

def load_state(workspace: Path) -> PBRState | None: ...
def save_state(workspace: Path, state: PBRState) -> None: ...
def init_state(workspace: Path, task: str, **config) -> PBRState: ...
def advance_phase(state: PBRState, phase: str, status: str, artifacts: list[str] = None, error: str = None) -> PBRState: ...
```

#### `src/pbr/pipeline.py`
```python
def determine_next_phase(state: PBRState) -> str | None: ...
    # Returns "plan", "build", "review", or None if done

def build_phase_prompt(state: PBRState, phase: str, workspace: Path, custom_prompt: str | None = None) -> str: ...
    # Assembles full prompt with context files injected

def collect_artifacts(workspace: Path, phase: str) -> list[str]: ...
    # Scans workspace for files created/modified during phase

def generate_report(state: PBRState, workspace: Path) -> str: ...
    # Final summary of all phases
```

#### `src/pbr/spawner.py`
```python
@dataclass
class SpawnInstruction:
    action: str = "spawn"         # always "spawn"
    label: str = ""
    model: str = ""
    task: str = ""
    timeout_seconds: int = 600

@dataclass
class DoneResult:
    action: str = "done"          # always "done"
    summary: str = ""
    state: PBRState = None

def create_spawn_instruction(state: PBRState, phase: str, prompt: str) -> SpawnInstruction: ...

# Optional API mode
async def spawn_and_wait(instruction: SpawnInstruction) -> dict: ...
    # POST to OpenClaw API, poll until complete. Requires OPENCLAW_API_URL env.
```

#### `src/pbr/phases.py`
```python
PHASE_ORDER: list[str] = ["plan", "build", "review"]

def get_model_for_phase(phase: str, config: dict) -> str: ...
def get_default_template(phase: str) -> str: ...
    # Reads from templates/ directory
def get_context_files(phase: str, workspace: Path) -> dict[str, str]: ...
    # Returns {filename: content} to inject into prompt
```

---

## 3. Phase Templates

### Default Planner Prompt (`templates/planner.md`)

```markdown
## Planner: {{task}}

You are the Planner. Produce a detailed technical spec. Do NOT write code.

### Task
{{task}}

### Deliver
Write the plan to `{{workspace}}/PLAN.md` containing:
1. Architecture overview + data flow
2. File structure with exact function signatures
3. Interface definitions (API, CLI, config)
4. Data models and schemas
5. Error handling strategy
6. Test plan
7. Constraints and assumptions

Be specific. The Builder will implement exactly what you specify.
Working directory: {{cwd}}
```

### Default Builder Prompt (`templates/builder.md`)

```markdown
## Builder: {{task}}

You are the Builder. Implement the plan below. Write production-quality code.

### Task
{{task}}

### Plan
{{plan_content}}

### Rules
- Follow the plan exactly — file structure, function signatures, types
- Write tests alongside implementation
- All code must be type-annotated
- Create pyproject.toml if needed
- Run tests before declaring done

Working directory: {{workspace}}
```

### Default Reviewer Prompt (`templates/reviewer.md`)

```markdown
## Reviewer: {{task}}

You are the Reviewer. QA the implementation against the plan.

### Task
{{task}}

### Plan
{{plan_content}}

### Implementation Files
{{file_listing}}

### Review Checklist
1. Does the implementation match the plan? (completeness check)
2. Are all function signatures correct?
3. Are there tests? Do they pass? (`uv run pytest`)
4. Type annotations present and correct?
5. Edge cases handled?
6. Security issues?
7. Documentation present?

### Deliver
1. Run all tests, report results
2. Fix any bugs you find (edit files directly)
3. Write `{{workspace}}/REVIEW.md` with:
   - Pass/fail status
   - Issues found and fixed
   - Issues found but NOT fixed (with justification)
   - Test results
   - Coverage report if available

Working directory: {{workspace}}
```

---

## 4. State Management

### `.pbr-state.json` Schema

```json
{
  "version": 1,
  "task": "Build hybrid memory skill with SQLite FTS5",
  "workspace": "skills/hybrid-memory/",
  "created_at": "2026-02-22T12:00:00Z",
  "current_phase": "build",
  "config": {
    "models": {
      "plan": "anthropic/claude-opus-4-6",
      "build": "anthropic/claude-sonnet-4-6",
      "review": "anthropic/claude-sonnet-4-6"
    },
    "timeout": 600,
    "retries": 1,
    "create_repo": null
  },
  "phases": {
    "plan": {
      "status": "completed",
      "started_at": "2026-02-22T12:00:00Z",
      "completed_at": "2026-02-22T12:03:42Z",
      "duration_seconds": 222,
      "artifacts": ["PLAN.md"],
      "attempt": 1,
      "error": null
    },
    "build": {
      "status": "running",
      "started_at": "2026-02-22T12:03:43Z",
      "completed_at": null,
      "duration_seconds": null,
      "artifacts": [],
      "attempt": 1,
      "error": null
    },
    "review": {
      "status": "pending",
      "started_at": null,
      "completed_at": null,
      "duration_seconds": null,
      "artifacts": [],
      "attempt": 0,
      "error": null
    }
  }
}
```

### State Transitions

```
pending → running → completed
                  → failed → running (retry, attempt++)
pending → skipped (if --skip-phase)
```

### Rules
- State file is written atomically (write to `.pbr-state.json.tmp`, rename)
- State is loaded fresh on every `next` call (no in-memory caching)
- If state file is missing, `next` returns error instruction
- If a phase is "running" but stale (>2× timeout), mark as failed and allow retry

---

## 5. CLI Interface

Entry point: `scripts/pbr.py` (thin wrapper) or `uv run python -m pbr`

### Commands

#### `pbr run` — Initialize and run full pipeline

```
uv run python scripts/pbr.py run \
  --task "Build hybrid memory skill with SQLite FTS5" \
  --workspace skills/hybrid-memory/ \
  [--planner-model MODEL]        # default: anthropic/claude-opus-4-6
  [--builder-model MODEL]        # default: anthropic/claude-sonnet-4-6
  [--reviewer-model MODEL]       # default: anthropic/claude-sonnet-4-6
  [--skip-plan]                  # skip plan phase (PLAN.md must exist)
  [--skip-review]                # skip review phase
  [--plan-prompt FILE]           # custom planner prompt template
  [--build-prompt FILE]          # custom builder prompt template
  [--review-prompt FILE]         # custom reviewer prompt template
  [--timeout SECONDS]            # per-phase timeout (default: 600)
  [--retries N]                  # retries per phase (default: 1)
  [--create-repo ORG/NAME]       # create GitHub repo and push
  [--api]                        # use OpenClaw API mode (requires env vars)
```

In **instruction mode** (default): initializes state, then outputs the first spawn instruction as JSON.

In **API mode** (`--api`): runs all phases autonomously via HTTP, prints progress, exits with report.

#### `pbr next` — Get next spawn instruction

```
uv run python scripts/pbr.py next --workspace skills/hybrid-memory/
```

Called by the agent after a phase completes. Reads state, advances to next phase, outputs JSON instruction or done result.

#### `pbr complete` — Mark current phase as completed

```
uv run python scripts/pbr.py complete \
  --workspace skills/hybrid-memory/ \
  [--artifacts FILE1 FILE2 ...]  # files produced
  [--error "message"]            # mark as failed instead
```

Called by the agent after a spawn completes (or fails).

#### `pbr status` — Show current pipeline state

```
uv run python scripts/pbr.py status --workspace skills/hybrid-memory/
```

Human-readable summary of all phases.

#### `pbr reset` — Reset a phase or entire pipeline

```
uv run python scripts/pbr.py reset \
  --workspace skills/hybrid-memory/ \
  [--phase plan|build|review]    # reset specific phase
  [--all]                        # reset everything
```

---

## 6. Library API

```python
from pbr import run_pipeline, next_phase
from pbr.state import load_state, PBRState
from pbr.spawner import SpawnInstruction, DoneResult

# Full pipeline (API mode — blocks until done)
result = await run_pipeline(
    task="Build hybrid memory skill",
    workspace="skills/hybrid-memory/",
    api_mode=True,
)
print(result.summary)

# Step-by-step (instruction mode — for agent integration)
from pbr import init_pipeline, next_phase, complete_phase

init_pipeline(
    task="Build hybrid memory skill",
    workspace="skills/hybrid-memory/",
    planner_model="anthropic/claude-opus-4-6",
)

instruction = next_phase("skills/hybrid-memory/")
# → SpawnInstruction(action="spawn", label="pbr-plan-...", model="...", task="...")

# ... agent executes spawn, waits for completion ...

complete_phase("skills/hybrid-memory/", artifacts=["PLAN.md"])

instruction = next_phase("skills/hybrid-memory/")
# → SpawnInstruction for build phase

# ... and so on until DoneResult is returned
```

### Return Types

```python
@dataclass
class PipelineResult:
    success: bool
    phases: dict[str, PhaseRecord]
    summary: str
    total_duration_seconds: float
    artifacts: list[str]        # all files across all phases
```

---

## 7. Error Handling

### Timeouts
- Each phase has a configurable timeout (default 600s)
- In API mode: poll loop checks elapsed time, cancels spawn if exceeded
- In instruction mode: agent is responsible for timeout; `complete --error "timeout"` marks failure
- On timeout: retry once (if `attempt < retries + 1`), then fail permanently

### Retries
- Default: 1 retry per phase (so 2 total attempts)
- Retry reuses same prompt but increments `attempt` counter
- On retry, previous partial artifacts are preserved (builder may pick up where it left off)
- After all retries exhausted: phase marked "failed", pipeline halts

### Phase Failures
- If plan fails: pipeline halts (can't build without a plan)
- If build fails: pipeline halts (can't review without code)
- If review fails: pipeline reports partial success (code exists, just unreviewed)
- Agent can manually `pbr reset --phase X` and retry

### Stale State Detection
- If `current_phase` is "running" and `started_at` is older than `2 × timeout`, mark as failed
- This handles agent crashes mid-pipeline

### File System Errors
- Workspace directory created automatically if missing
- State file corruption: caught by JSON parse, logged, treated as fresh state (requires `--task` to reinit)

---

## 8. Integration with OpenClaw

### Recommended Approach: Instruction Mode (Primary)

The orchestrator generates spawn instructions; the agent executes them. This is the simplest, most reliable approach.

**Agent workflow (in SKILL.md):**

```
1. Agent receives user request: "PBR: build hybrid memory skill"
2. Agent runs: uv run python scripts/pbr.py run --task "..." --workspace skills/hybrid-memory/
3. Agent parses JSON output → SpawnInstruction
4. Agent calls sessions_spawn(task=instruction.task, model=instruction.model, label=instruction.label)
5. Sub-agent completes (auto-announced)
6. Agent runs: uv run python scripts/pbr.py complete --workspace skills/hybrid-memory/ --artifacts PLAN.md
7. Agent runs: uv run python scripts/pbr.py next --workspace skills/hybrid-memory/
8. Repeat 4-7 until DoneResult
9. Agent reports summary to user
```

This loop can be codified in SKILL.md as a procedure the agent follows.

### Alternative: API Mode (Optional)

If `OPENCLAW_API_URL` and `OPENCLAW_API_TOKEN` are set, the orchestrator can drive the pipeline autonomously:

```python
# spawner.py — API mode
async def spawn_and_wait(instruction: SpawnInstruction) -> dict:
    url = os.environ["OPENCLAW_API_URL"]
    token = os.environ["OPENCLAW_API_TOKEN"]
    
    # POST /api/sessions/spawn
    resp = httpx.post(f"{url}/api/sessions/spawn", json={
        "task": instruction.task,
        "model": instruction.model,
        "label": instruction.label,
    }, headers={"Authorization": f"Bearer {token}"})
    
    session_id = resp.json()["sessionId"]
    
    # Poll until complete
    while True:
        status = httpx.get(f"{url}/api/sessions/{session_id}")
        if status.json()["state"] in ("completed", "failed"):
            return status.json()
        await asyncio.sleep(10)
```

**Note:** API mode requires OpenClaw to expose a sessions API. If this doesn't exist yet, instruction mode is the only path. Document API mode as future-ready.

### Repo Creation Integration

When `--create-repo clawinfra/repo-name` is specified:
- Before plan phase: generate a spawn instruction to create the repo via `gh repo create`
- After all phases: generate a spawn instruction to commit and push all workspace files
- State tracks repo URL in `config.create_repo_url`

---

## 9. Test Plan

### Unit Tests

| Test | What it validates |
|------|-------------------|
| `test_state.py::test_init_state` | Creates fresh state with correct defaults |
| `test_state.py::test_advance_phase` | Phase transitions: pending→running→completed |
| `test_state.py::test_atomic_write` | State survives crash (tmp+rename) |
| `test_state.py::test_stale_detection` | Running phase older than 2×timeout → failed |
| `test_phases.py::test_prompt_rendering` | Templates render with correct variables |
| `test_phases.py::test_context_injection` | Builder prompt includes PLAN.md content |
| `test_phases.py::test_custom_prompts` | Custom prompt overrides default template |
| `test_pipeline.py::test_phase_ordering` | plan→build→review sequence |
| `test_pipeline.py::test_skip_phase` | Skipped phase marked as "skipped", next phase runs |
| `test_pipeline.py::test_retry_on_failure` | Failed phase retries once, then halts |
| `test_pipeline.py::test_done_detection` | Returns DoneResult after all phases complete |
| `test_spawner.py::test_instruction_format` | JSON output matches expected schema |

### Integration Tests

| Test | What it validates |
|------|-------------------|
| `test_cli_run` | `pbr run` creates state file, outputs valid JSON |
| `test_cli_loop` | Full run→complete→next→complete→next→complete→next cycle |
| `test_cli_status` | Human-readable output |
| `test_cli_reset` | Resets phase, allows re-run |

### Coverage Target
≥ 90% line coverage. All branches in state transitions covered.

---

## 10. Constraints

1. **Python 3.11+** — uses modern typing features
2. **No OpenClaw SDK dependency** — pure Python + standard library + `click` for CLI
3. **Optional `httpx`** — only needed for API mode
4. **Workspace isolation** — all artifacts scoped to workspace directory
5. **Idempotent** — running `next` multiple times without `complete` returns same instruction
6. **No secrets in state** — `.pbr-state.json` contains no API keys or tokens
7. **Agent-agnostic prompts** — templates work with any LLM, not hardcoded to Claude behaviors
8. **Atomic state writes** — crash-safe via tmp+rename pattern
9. **JSON output only** — CLI outputs parseable JSON (except `status` which is human-readable)
10. **Single-threaded** — no concurrent phases; strictly sequential plan→build→review
