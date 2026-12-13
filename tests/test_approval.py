"""Human-in-the-loop approval gating."""

from __future__ import annotations

from pathlib import Path

import pytest

from procurement_agent.exceptions import WorkflowStateError
from procurement_agent.models import RunStatus, SpanStatus, WorkflowStep
from procurement_agent.orchestrator import ProcurementOrchestrator


def test_cannot_execute_before_approval(orch: ProcurementOrchestrator) -> None:
    state = orch.start("SKU-WIDGET-100", run_id="run-approve-1")
    assert state.status == RunStatus.WAITING_APPROVAL
    assert state.draft is not None
    assert state.draft.approved is False
    assert WorkflowStep.EXECUTE_PO.value not in state.completed_steps
    assert state.receipt is None


def test_rejection_stops_without_secrets_or_vendor(
    orch: ProcurementOrchestrator, tmp_services
) -> None:
    state = orch.start("SKU-WIDGET-100", run_id="run-reject-1")
    assert state.status == RunStatus.WAITING_APPROVAL

    rejected = orch.reject("run-reject-1", reason="Price too high")
    assert rejected.status == RunStatus.REJECTED
    assert rejected.rejection_reason == "Price too high"
    assert rejected.receipt is None
    assert WorkflowStep.EXECUTE_PO.value not in rejected.completed_steps

    spans = orch.get_trace("run-reject-1")
    assert any(s.status == SpanStatus.REJECTED for s in spans)
    # No execute_po completed span.
    assert not any(
        s.step_name == WorkflowStep.EXECUTE_PO.value and s.status == SpanStatus.COMPLETED
        for s in spans
    )

    with pytest.raises(WorkflowStateError):
        orch.resume("run-reject-1")


def test_approval_completes_po_submission(orch: ProcurementOrchestrator) -> None:
    state = orch.start("SKU-MOTOR-3HP", run_id="run-approve-2")
    assert state.status == RunStatus.WAITING_APPROVAL

    completed = orch.approve("run-approve-2", approver="Ops Manager")
    assert completed.status == RunStatus.COMPLETED
    assert completed.draft is not None
    assert completed.draft.approved is True
    assert completed.draft.approver == "Ops Manager"
    assert completed.receipt is not None
    assert completed.receipt.status == "accepted"
    assert WorkflowStep.EXECUTE_PO.value in completed.completed_steps

    # Decision persisted to graph.
    decisions = orch.svc.graph.list_decisions("SKU-MOTOR-3HP")
    assert any(d.run_id == "run-approve-2" for d in decisions)


def test_approve_wrong_status_raises(orch: ProcurementOrchestrator) -> None:
    orch.start("SKU-WIDGET-100", run_id="run-approve-3")
    orch.approve("run-approve-3", approver="A")
    with pytest.raises(WorkflowStateError):
        orch.approve("run-approve-3", approver="B")
