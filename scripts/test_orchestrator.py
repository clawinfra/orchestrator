#!/usr/bin/env python3
"""Comprehensive tests for PBR orchestrator."""

import json
import sys
from pathlib import Path

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

import pytest
from pbr.state import (
    load_state, save_state, init_state,
    advance_phase, detect_stale, start_new_iteration, STATE_FILENAME,
)
from pbr.phases import PHASE_ORDER, get_model_for_phase, get_default_template, get_context_files
from pbr.pipeline import determine_next_phase, build_phase_prompt, collect_artifacts, generate_report
from pbr.spawner import SpawnInstruction, DoneResult, create_spawn_instruction
from pbr import init_pipeline, next_phase, complete_phase, run_pipeline, PipelineResult
from pbr.cli import main as cli_main


# ============ state.py tests ============

class TestInitState:
    def test_creates_state_file(self, tmp_path):
        state = init_state(tmp_path, "test task", models={"plan": "m1"})
        assert (tmp_path / STATE_FILENAME).exists()
        assert state.task == "test task"
        assert len(state.phases) == 3
        for name in PHASE_ORDER:
            assert state.phases[name].status == "pending"
            assert state.phases[name].attempt == 0

    def test_config_stored(self, tmp_path):
        state = init_state(tmp_path, "t", models={"plan": "x"}, timeout=300)
        assert state.config["models"]["plan"] == "x"
        assert state.config["timeout"] == 300


class TestAdvancePhase:
    def test_pending_to_running(self, tmp_path):
        state = init_state(tmp_path, "t")
        state = advance_phase(state, "plan", "running")
        assert state.phases["plan"].status == "running"
        assert state.phases["plan"].attempt == 1
        assert state.current_phase == "plan"

    def test_running_to_completed(self, tmp_path):
        state = init_state(tmp_path, "t")
        state = advance_phase(state, "plan", "running")
        state = advance_phase(state, "plan", "completed", artifacts=["PLAN.md"])
        assert state.phases["plan"].status == "completed"
        assert state.phases["plan"].artifacts == ["PLAN.md"]
        assert state.current_phase is None
        assert state.phases["plan"].duration_seconds is not None

    def test_running_to_failed(self, tmp_path):
        state = init_state(tmp_path, "t")
        state = advance_phase(state, "plan", "running")
        state = advance_phase(state, "plan", "failed", error="boom")
        assert state.phases["plan"].status == "failed"
        assert state.phases["plan"].error == "boom"
        assert state.current_phase is None

    def test_skip_phase(self, tmp_path):
        state = init_state(tmp_path, "t")
        state = advance_phase(state, "plan", "skipped")
        assert state.phases["plan"].status == "skipped"


class TestAtomicWrite:
    def test_save_and_load_roundtrip(self, tmp_path):
        state = init_state(tmp_path, "roundtrip test")
        state = advance_phase(state, "plan", "running")
        save_state(tmp_path, state)
        loaded = load_state(tmp_path)
        assert loaded is not None
        assert loaded.task == "roundtrip test"
        assert loaded.current_phase == "plan"
        assert loaded.phases["plan"].status == "running"

    def test_no_tmp_file_remains(self, tmp_path):
        init_state(tmp_path, "t")
        assert not (tmp_path / f"{STATE_FILENAME}.tmp").exists()

    def test_load_missing(self, tmp_path):
        assert load_state(tmp_path) is None

    def test_load_corrupt(self, tmp_path):
        (tmp_path / STATE_FILENAME).write_text("not json{{{")
        assert load_state(tmp_path) is None


class TestStaleDetection:
    def test_not_stale(self, tmp_path):
        state = init_state(tmp_path, "t", timeout=600)
        state = advance_phase(state, "plan", "running")
        assert detect_stale(state) is None

    def test_stale_detected(self, tmp_path):
        from datetime import datetime, timezone, timedelta
        state = init_state(tmp_path, "t", timeout=10)
        state = advance_phase(state, "plan", "running")
        # Backdate start
        state.phases["plan"].started_at = (datetime.now(timezone.utc) - timedelta(seconds=30)).isoformat()
        assert detect_stale(state) == "plan"

    def test_no_current_phase(self, tmp_path):
        state = init_state(tmp_path, "t")
        assert detect_stale(state) is None


# ============ phases.py tests ============

class TestPhases:
    def test_phase_order(self):
        assert PHASE_ORDER == ["plan", "build", "review"]

    def test_get_model_defaults(self):
        assert get_model_for_phase("plan", {}) == "anthropic/claude-opus-4-6"
        assert get_model_for_phase("build", {}) == "anthropic/claude-sonnet-4-6"

    def test_get_model_custom(self):
        config = {"models": {"plan": "custom/model"}}
        assert get_model_for_phase("plan", config) == "custom/model"

    def test_get_default_template(self):
        for phase in PHASE_ORDER:
            t = get_default_template(phase)
            assert "{{task}}" in t
            assert len(t) > 50

    def test_context_files_plan(self, tmp_path):
        ctx = get_context_files("plan", tmp_path)
        assert ctx == {}

    def test_context_files_build(self, tmp_path):
        (tmp_path / "PLAN.md").write_text("the plan")
        ctx = get_context_files("build", tmp_path)
        assert ctx["PLAN.md"] == "the plan"

    def test_context_files_review(self, tmp_path):
        (tmp_path / "PLAN.md").write_text("plan")
        (tmp_path / "foo.py").write_text("code")
        ctx = get_context_files("review", tmp_path)
        assert "PLAN.md" in ctx
        assert "foo.py" in ctx

    def test_context_skips_hidden(self, tmp_path):
        hidden = tmp_path / ".hidden"
        hidden.mkdir()
        (hidden / "secret.py").write_text("x")
        ctx = get_context_files("review", tmp_path)
        assert ".hidden/secret.py" not in ctx


# ============ pipeline.py tests ============

class TestDetermineNextPhase:
    def test_fresh_starts_with_plan(self, tmp_path):
        state = init_state(tmp_path, "t")
        assert determine_next_phase(state) == "plan"

    def test_after_plan_goes_to_build(self, tmp_path):
        state = init_state(tmp_path, "t")
        state = advance_phase(state, "plan", "running")
        state = advance_phase(state, "plan", "completed")
        assert determine_next_phase(state) == "build"

    def test_after_build_goes_to_review(self, tmp_path):
        state = init_state(tmp_path, "t")
        for p in ["plan", "build"]:
            state = advance_phase(state, p, "running")
            state = advance_phase(state, p, "completed")
        assert determine_next_phase(state) == "review"

    def test_all_done(self, tmp_path):
        state = init_state(tmp_path, "t")
        for p in PHASE_ORDER:
            state = advance_phase(state, p, "running")
            state = advance_phase(state, p, "completed")
        assert determine_next_phase(state) is None

    def test_skip_phase(self, tmp_path):
        state = init_state(tmp_path, "t")
        state = advance_phase(state, "plan", "skipped")
        assert determine_next_phase(state) == "build"

    def test_failed_with_retries(self, tmp_path):
        state = init_state(tmp_path, "t", retries=2)
        state = advance_phase(state, "plan", "running")
        state = advance_phase(state, "plan", "failed", error="err")
        assert determine_next_phase(state) == "plan"  # can retry

    def test_failed_no_retries(self, tmp_path):
        state = init_state(tmp_path, "t", retries=0)
        state = advance_phase(state, "plan", "running")
        state = advance_phase(state, "plan", "failed", error="err")
        assert determine_next_phase(state) is None  # retries=0, attempt=1 > 0

    def test_running_returns_current(self, tmp_path):
        state = init_state(tmp_path, "t")
        state = advance_phase(state, "plan", "running")
        assert determine_next_phase(state) == "plan"


class TestBuildPhasePrompt:
    def test_plan_prompt_has_task(self, tmp_path):
        state = init_state(tmp_path, "Build a widget")
        prompt = build_phase_prompt(state, "plan", tmp_path)
        assert "Build a widget" in prompt

    def test_build_prompt_includes_plan(self, tmp_path):
        state = init_state(tmp_path, "Build a widget")
        (tmp_path / "PLAN.md").write_text("My detailed plan")
        prompt = build_phase_prompt(state, "build", tmp_path)
        assert "My detailed plan" in prompt

    def test_custom_prompt(self, tmp_path):
        state = init_state(tmp_path, "task")
        prompt = build_phase_prompt(state, "plan", tmp_path, custom_prompt="Custom: {{task}}")
        assert prompt == "Custom: task"


class TestCollectArtifacts:
    def test_plan_artifacts(self, tmp_path):
        (tmp_path / "PLAN.md").write_text("plan")
        assert collect_artifacts(tmp_path, "plan") == ["PLAN.md"]

    def test_build_artifacts(self, tmp_path):
        (tmp_path / "foo.py").write_text("code")
        result = collect_artifacts(tmp_path, "build")
        assert "foo.py" in result

    def test_review_artifacts(self, tmp_path):
        (tmp_path / "REVIEW.md").write_text("review")
        assert collect_artifacts(tmp_path, "review") == ["REVIEW.md"]

    def test_no_artifacts(self, tmp_path):
        assert collect_artifacts(tmp_path, "plan") == []


class TestGenerateReport:
    def test_report_content(self, tmp_path):
        state = init_state(tmp_path, "Test task")
        for p in PHASE_ORDER:
            state = advance_phase(state, p, "running")
            state = advance_phase(state, p, "completed")
        report = generate_report(state, tmp_path)
        assert "Test task" in report
        assert "✅" in report
        assert "Success" in report

    def test_report_with_failure(self, tmp_path):
        state = init_state(tmp_path, "t")
        state = advance_phase(state, "plan", "running")
        state = advance_phase(state, "plan", "failed", error="oops")
        report = generate_report(state, tmp_path)
        assert "❌" in report
        assert "oops" in report


# ============ spawner.py tests ============

class TestSpawner:
    def test_instruction_format(self, tmp_path):
        state = init_state(tmp_path, "Build thing", models={"plan": "model/a"}, timeout=300)
        inst = create_spawn_instruction(state, "plan", "do stuff")
        assert inst.action == "spawn"
        assert inst.model == "model/a"
        assert inst.task == "do stuff"
        assert inst.timeout_seconds == 300
        assert "pbr-plan-" in inst.label

    def test_done_result(self):
        d = DoneResult(summary="all done")
        assert d.action == "done"
        assert d.summary == "all done"


# ============ Integration / API tests ============

class TestInitPipeline:
    def test_returns_spawn_instruction(self, tmp_path):
        result = init_pipeline(task="build it", workspace=tmp_path)
        assert isinstance(result, SpawnInstruction)
        assert result.action == "spawn"

    def test_skip_all_returns_done(self, tmp_path):
        result = init_pipeline(task="t", workspace=tmp_path, skip_phases=["plan", "build", "review"])
        assert isinstance(result, DoneResult)


class TestNextPhase:
    def test_returns_instruction(self, tmp_path):
        init_state(tmp_path, "t", models={"plan": "m", "build": "m", "review": "m"}, timeout=600, retries=1)
        result = next_phase(tmp_path)
        assert isinstance(result, SpawnInstruction)

    def test_no_state(self, tmp_path):
        result = next_phase(tmp_path)
        assert isinstance(result, DoneResult)
        assert "No pipeline" in result.summary


class TestCompletePhase:
    def test_complete(self, tmp_path):
        init_pipeline(task="t", workspace=tmp_path)
        complete_phase(tmp_path, artifacts=["PLAN.md"])
        state = load_state(tmp_path)
        assert state.phases["plan"].status == "completed"

    def test_complete_with_error(self, tmp_path):
        init_pipeline(task="t", workspace=tmp_path)
        complete_phase(tmp_path, error="failed")
        state = load_state(tmp_path)
        assert state.phases["plan"].status == "failed"

    def test_no_state_raises(self, tmp_path):
        with pytest.raises(ValueError, match="No pipeline"):
            complete_phase(tmp_path)

    def test_no_running_raises(self, tmp_path):
        init_state(tmp_path, "t")  # no phase running
        with pytest.raises(ValueError, match="No phase"):
            complete_phase(tmp_path)


class TestRunPipeline:
    def test_returns_result(self, tmp_path):
        result = run_pipeline(task="t", workspace=tmp_path)
        assert isinstance(result, PipelineResult)
        assert not result.success  # not done yet, just initialized


class TestFullLoop:
    def test_plan_build_review_cycle(self, tmp_path):
        """Full run→complete→next→complete→next→complete→next cycle."""
        inst = init_pipeline(task="build widget", workspace=tmp_path)
        assert isinstance(inst, SpawnInstruction)
        assert "plan" in inst.label

        complete_phase(tmp_path, artifacts=["PLAN.md"])
        inst = next_phase(tmp_path)
        assert isinstance(inst, SpawnInstruction)
        assert "build" in inst.label

        complete_phase(tmp_path, artifacts=["widget.py"])
        inst = next_phase(tmp_path)
        assert isinstance(inst, SpawnInstruction)
        assert "review" in inst.label

        complete_phase(tmp_path, artifacts=["REVIEW.md"])
        result = next_phase(tmp_path)
        assert isinstance(result, DoneResult)
        assert "Success" in result.summary


# ============ CLI tests ============

class TestCLI:
    def test_run_outputs_json(self, tmp_path, capsys):
        cli_main(["run", "--task", "test", "--workspace", str(tmp_path)])
        out = capsys.readouterr().out
        data = json.loads(out)
        assert data["action"] == "spawn"

    def test_next(self, tmp_path, capsys):
        init_pipeline(task="t", workspace=tmp_path)
        complete_phase(tmp_path, artifacts=["PLAN.md"])
        cli_main(["next", "--workspace", str(tmp_path)])
        out = capsys.readouterr().out
        data = json.loads(out)
        assert data["action"] == "spawn"

    def test_complete_cli(self, tmp_path, capsys):
        init_pipeline(task="t", workspace=tmp_path)
        cli_main(["complete", "--workspace", str(tmp_path), "--artifacts", "PLAN.md"])
        out = capsys.readouterr().out
        assert json.loads(out)["status"] == "ok"

    def test_status(self, tmp_path, capsys):
        init_state(tmp_path, "my task")
        cli_main(["status", "--workspace", str(tmp_path)])
        out = capsys.readouterr().out
        assert "my task" in out

    def test_status_no_state(self, tmp_path, capsys):
        cli_main(["status", "--workspace", str(tmp_path)])
        out = capsys.readouterr().out
        assert "No pipeline" in out

    def test_reset_phase(self, tmp_path, capsys):
        init_pipeline(task="t", workspace=tmp_path)
        complete_phase(tmp_path, artifacts=["PLAN.md"])
        cli_main(["reset", "--workspace", str(tmp_path), "--phase", "plan"])
        state = load_state(tmp_path)
        assert state.phases["plan"].status == "pending"

    def test_reset_all(self, tmp_path, capsys):
        init_pipeline(task="t", workspace=tmp_path)
        complete_phase(tmp_path, artifacts=["PLAN.md"])
        cli_main(["reset", "--workspace", str(tmp_path), "--all"])
        state = load_state(tmp_path)
        for p in PHASE_ORDER:
            assert state.phases[p].status == "pending"

    def test_no_command(self, capsys):
        with pytest.raises(SystemExit):
            cli_main([])


# ── Iteration Loop Tests ────────────────────────────────────────────


class TestIterationLoop:
    """Tests for the review→plan iteration loop."""

    def test_start_new_iteration_resets_phases(self, tmp_path):
        state = init_state(tmp_path, "test task")
        state = advance_phase(state, "plan", "running")
        state = advance_phase(state, "plan", "completed")
        state = advance_phase(state, "build", "running")
        state = advance_phase(state, "build", "completed")
        state = advance_phase(state, "review", "running")
        state = advance_phase(state, "review", "completed")
        state.review_verdict = "fail"
        state.max_iterations = 3

        state = start_new_iteration(state)
        assert state.iteration == 2
        assert state.review_verdict is None
        for phase in PHASE_ORDER:
            assert state.phases[phase].status == "pending"

    def test_iteration_loops_on_fail_verdict(self, tmp_path):
        """Full cycle: plan→build→review(fail) → should loop back to plan."""
        state = init_state(tmp_path, "test task", max_iterations=3)
        state.max_iterations = 3
        save_state(tmp_path, state)

        # Iteration 1: plan
        result = next_phase(tmp_path)
        assert isinstance(result, SpawnInstruction)
        assert "plan" in result.label
        complete_phase(tmp_path)

        # Iteration 1: build
        result = next_phase(tmp_path)
        assert isinstance(result, SpawnInstruction)
        assert "build" in result.label
        complete_phase(tmp_path)

        # Iteration 1: review with blocker
        result = next_phase(tmp_path)
        assert isinstance(result, SpawnInstruction)
        assert "review" in result.label
        # Write a REVIEW.md with a blocker
        (tmp_path / "REVIEW.md").write_text("## Review\n❌ Blocker: missing tests\n")
        complete_phase(tmp_path)  # auto-detect verdict = fail

        state = load_state(tmp_path)
        assert state.review_verdict == "fail"

        # Should loop back to plan (iteration 2)
        result = next_phase(tmp_path)
        assert isinstance(result, SpawnInstruction)
        assert "plan" in result.label

        state = load_state(tmp_path)
        assert state.iteration == 2

    def test_iteration_stops_on_pass_verdict(self, tmp_path):
        """plan→build→review(pass) → should be done."""
        init_pipeline(task="test", workspace=tmp_path, max_iterations=3)

        # plan
        complete_phase(tmp_path)
        next_phase(tmp_path)

        # build
        complete_phase(tmp_path)
        next_phase(tmp_path)

        # review - pass
        (tmp_path / "REVIEW.md").write_text("## Review\n✅ All good\n")
        complete_phase(tmp_path)

        state = load_state(tmp_path)
        assert state.review_verdict == "pass"

        result = next_phase(tmp_path)
        assert isinstance(result, DoneResult)

    def test_iteration_stops_at_max(self, tmp_path):
        """Should stop after max_iterations even if review keeps failing."""
        state = init_state(tmp_path, "test task", max_iterations=2)
        state.max_iterations = 2
        save_state(tmp_path, state)

        for iteration in range(2):
            # plan
            next_phase(tmp_path)
            complete_phase(tmp_path)
            # build
            next_phase(tmp_path)
            complete_phase(tmp_path)
            # review - fail
            next_phase(tmp_path)
            (tmp_path / "REVIEW.md").write_text("❌ Still broken\n")
            complete_phase(tmp_path)

        # Should be done now (iteration 2 = max)
        result = next_phase(tmp_path)
        # After iteration 2 review fails but we're at max, so done
        assert isinstance(result, DoneResult)

    def test_explicit_review_verdict(self, tmp_path):
        """Explicit verdict overrides auto-detection."""
        init_pipeline(task="test", workspace=tmp_path)

        complete_phase(tmp_path)  # plan
        next_phase(tmp_path)
        complete_phase(tmp_path)  # build
        next_phase(tmp_path)

        # Review with pass content but explicit fail
        (tmp_path / "REVIEW.md").write_text("✅ All looks good\n")
        complete_phase(tmp_path, review_verdict="fail")

        state = load_state(tmp_path)
        assert state.review_verdict == "fail"

    def test_replan_includes_review_content(self, tmp_path):
        """On iteration 2+, planner should get review findings."""
        state = init_state(tmp_path, "test task")
        state.max_iterations = 3
        state.iteration = 2
        (tmp_path / "REVIEW.md").write_text("❌ Missing error handling\n")
        save_state(tmp_path, state)

        # Reset phases for iteration 2
        for phase in PHASE_ORDER:
            state.phases[phase].status = "pending"
        state = advance_phase(state, "plan", "running")
        save_state(tmp_path, state)

        prompt = build_phase_prompt(state, "plan", tmp_path)
        assert "Missing error handling" in prompt

    def test_spawner_label_includes_iteration(self, tmp_path):
        """Labels should include iteration number for iteration 2+."""
        state = init_state(tmp_path, "test task")
        state.iteration = 2
        save_state(tmp_path, state)

        instruction = create_spawn_instruction(state, "plan", "test prompt")
        assert "-i2" in instruction.label

    def test_spawner_label_no_suffix_for_iteration_1(self, tmp_path):
        """Iteration 1 labels should not have -i1 suffix."""
        state = init_state(tmp_path, "test task")
        assert state.iteration == 1

        instruction = create_spawn_instruction(state, "plan", "test prompt")
        assert "-i" not in instruction.label

    def test_reset_all_resets_iteration(self, tmp_path):
        """Reset --all should also reset iteration state."""
        init_pipeline(task="t", workspace=tmp_path)
        state = load_state(tmp_path)
        state.iteration = 3
        state.review_verdict = "fail"
        save_state(tmp_path, state)

        cli_main(["reset", "--workspace", str(tmp_path), "--all"])
        state = load_state(tmp_path)
        assert state.iteration == 1
        assert state.review_verdict is None

    def test_status_shows_iteration(self, tmp_path, capsys):
        """Status should show iteration info."""
        init_pipeline(task="t", workspace=tmp_path, max_iterations=5)
        cli_main(["status", "--workspace", str(tmp_path)])
        out = capsys.readouterr().out
        assert "Iteration: 1/5" in out

    def test_cli_max_iterations(self, tmp_path, capsys):
        """CLI should accept --max-iterations."""
        cli_main(["run", "--task", "t", "--workspace", str(tmp_path), "--max-iterations", "5"])
        state = load_state(tmp_path)
        assert state.max_iterations == 5
