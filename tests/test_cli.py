"""CLI smoke tests via Typer's CliRunner."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from procurement_agent.cli import app
from procurement_agent.config import get_settings

runner = CliRunner()


@pytest.fixture(autouse=True)
def _isolate_cli_dirs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = tmp_path / "runs"
    traces = tmp_path / "traces"
    state.mkdir()
    traces.mkdir()
    monkeypatch.setenv("PROCUREMENT_STATE_DIR", str(state))
    monkeypatch.setenv("PROCUREMENT_TRACE_DIR", str(traces))
    monkeypatch.setenv("GRAPH_BACKEND", "local")
    monkeypatch.setenv("LLM_MODE", "local")
    monkeypatch.setenv("DIAGRID_BACKEND", "local")
    monkeypatch.setenv("NASIKO_BACKEND", "local")
    monkeypatch.setenv("ONEPASSWORD_BACKEND", "local")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_cli_demo_crash_recovery() -> None:
    result = runner.invoke(app, ["demo-crash-recovery", "--sku", "SKU-WIDGET-100"])
    assert result.exit_code == 0, result.output
    assert "Recovery proof PASSED" in result.output
    assert "zero re-execution" in result.output.lower() or "PASSED" in result.output


def test_cli_run_resume_approve_trace() -> None:
    crashed = runner.invoke(
        app,
        ["run", "--sku", "SKU-FILTER-HEPA", "--crash-after", "detect_low_stock"],
    )
    assert crashed.exit_code == 2
    assert "Simulated crash" in crashed.output

    # Extract run id from output.
    run_id = None
    for line in crashed.output.splitlines():
        if "Run ID:" in line:
            # rich may include markup artifacts; grab last token-looking id
            parts = line.replace("[/]", " ").replace("[yellow]", " ").split()
            for part in parts:
                if part.startswith("run-") or part.startswith("demo-"):
                    run_id = part.strip()
            if run_id is None:
                # fallback: look for run- hex
                import re

                match = re.search(r"(run-[a-f0-9]+)", crashed.output)
                if match:
                    run_id = match.group(1)
            break

    assert run_id, f"Could not parse run id from:\n{crashed.output}"

    resumed = runner.invoke(app, ["resume", run_id])
    assert resumed.exit_code == 0, resumed.output
    out = resumed.output
    assert (
        "WAITING_APPROVAL" in out
        or "Waiting" in out
        or "Paused" in out
        or "await_approval" in out.lower()
        or "WAITING" in out
    )

    approved = runner.invoke(app, ["approve", run_id, "--approver", "CLI Tester"])
    assert approved.exit_code == 0, approved.output
    assert "COMPLETED" in approved.output or "submitted" in approved.output.lower()

    traced = runner.invoke(app, ["trace", run_id])
    assert traced.exit_code == 0, traced.output
    assert "skipped_from_checkpoint" in traced.output or "Recovery" in traced.output
