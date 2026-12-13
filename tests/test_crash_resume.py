"""Mid-run crash + checkpoint resume — each step executes at most once."""

from __future__ import annotations

from pathlib import Path

import pytest

from procurement_agent.exceptions import SimulatedCrashError
from procurement_agent.models import RunStatus, SpanStatus, WorkflowStep
from procurement_agent.orchestrator import ProcurementOrchestrator
from tests.conftest import assert_no_raw_secrets


def test_crash_and_resume_skips_completed_steps(
    orch: ProcurementOrchestrator, tmp_services, secrets_file: Path
) -> None:
    known = list(tmp_services.secrets._secrets.values())  # noqa: SLF001

    with pytest.raises(SimulatedCrashError) as crashed:
        orch.start(
            "SKU-WIDGET-100",
            run_id="run-crash-1",
            crash_after=WorkflowStep.GRAPH_SOURCING.value,
        )
    assert crashed.value.step == WorkflowStep.GRAPH_SOURCING.value

    state = orch.get_state("run-crash-1")
    assert state.status == RunStatus.CRASHED
    assert WorkflowStep.DETECT_LOW_STOCK.value in state.completed_steps
    assert WorkflowStep.GRAPH_SOURCING.value in state.completed_steps
    assert WorkflowStep.DRAFT_PO.value not in state.completed_steps

    resumed = orch.resume("run-crash-1")
    assert resumed.status == RunStatus.WAITING_APPROVAL
    assert WorkflowStep.DRAFT_PO.value in resumed.completed_steps

    spans = orch.get_trace("run-crash-1")
    completed = [s for s in spans if s.status == SpanStatus.COMPLETED]
    skipped = [s for s in spans if s.status == SpanStatus.SKIPPED_FROM_CHECKPOINT]
    crashed_spans = [s for s in spans if s.status == SpanStatus.CRASHED]

    assert crashed_spans
    assert {s.step_name for s in skipped} == {
        WorkflowStep.DETECT_LOW_STOCK.value,
        WorkflowStep.GRAPH_SOURCING.value,
    }
    assert all(s.tokens_used == 0 for s in skipped)

    # Each business step completed at most once.
    completed_names = [s.step_name for s in completed]
    for step in (
        WorkflowStep.DETECT_LOW_STOCK.value,
        WorkflowStep.GRAPH_SOURCING.value,
        WorkflowStep.DRAFT_PO.value,
    ):
        assert completed_names.count(step) == 1

    summary = orch.recovery_summary("run-crash-1")
    assert summary.duplicate_step_executions == 0
    assert summary.duplicate_tokens_on_resumed_steps == 0
    assert WorkflowStep.DETECT_LOW_STOCK.value in summary.skipped_from_checkpoint
    assert WorkflowStep.GRAPH_SOURCING.value in summary.skipped_from_checkpoint

    # No raw secrets in checkpoints or traces.
    for path in tmp_services.settings.state_dir.glob("*.json"):
        assert_no_raw_secrets(path, known)
    for path in tmp_services.settings.trace_dir.glob("*"):
        assert_no_raw_secrets(path, known)


def test_demo_crash_recovery_end_to_end(orch: ProcurementOrchestrator) -> None:
    state, summary = orch.demo_crash_recovery(
        "SKU-WIDGET-100",
        crash_after=WorkflowStep.GRAPH_SOURCING.value,
        approver="Test Approver",
    )
    assert state.status == RunStatus.COMPLETED
    assert state.receipt is not None
    assert state.draft is not None and state.draft.approved
    assert summary.duplicate_step_executions == 0
    assert summary.duplicate_tokens_on_resumed_steps == 0
    assert summary.skipped_from_checkpoint
