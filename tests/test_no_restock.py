"""Healthy-stock early exit and related regression coverage."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from procurement_agent.adapters.onepassword import LocalOnePasswordAdapter
from procurement_agent.cli import app
from procurement_agent.config import get_settings
from procurement_agent.crew.agents import InventoryAnalyst, PODrafter, SourcingAgent
from procurement_agent.exceptions import CredentialScopeError, WorkflowStateError
from procurement_agent.graph.local import LocalGraphAdapter
from procurement_agent.models import RunStatus, SpanStatus, WorkflowStep, utc_now
from procurement_agent.models import PurchaseOrderDraft
from procurement_agent.orchestrator import ProcurementOrchestrator


HEALTHY_SKUS = ("SKU-SEAL-Kit-A", "SKU-BELT-V45", "SKU-COUPLING-FLEX")


@pytest.mark.parametrize("sku_id", HEALTHY_SKUS)
def test_healthy_stock_terminates_as_no_restock(
    orch: ProcurementOrchestrator, sku_id: str
) -> None:
    state = orch.start(sku_id, run_id=f"run-healthy-{sku_id}")
    assert state.status == RunStatus.NO_RESTOCK
    assert state.assessment is not None
    assert state.assessment.needs_restock is False
    assert state.assessment.recommended_qty == 0
    assert state.draft is None
    assert state.sourcing is None
    assert state.receipt is None
    assert WorkflowStep.DETECT_LOW_STOCK.value in state.completed_steps
    assert WorkflowStep.GRAPH_SOURCING.value not in state.completed_steps
    assert WorkflowStep.DRAFT_PO.value not in state.completed_steps
    assert WorkflowStep.AWAIT_APPROVAL.value not in state.completed_steps
    assert "no_restock" in state.step_outputs

    spans = orch.get_trace(state.run_id)
    assert any(s.status == SpanStatus.NO_RESTOCK for s in spans)
    assert not any(s.step_name == WorkflowStep.GRAPH_SOURCING.value for s in spans)
    assert not any(s.step_name == WorkflowStep.DRAFT_PO.value for s in spans)
    assert not any(s.status == SpanStatus.PAUSED for s in spans)


def test_no_restock_resume_approve_reject_graceful(orch: ProcurementOrchestrator) -> None:
    state = orch.start("SKU-SEAL-Kit-A", run_id="run-no-restock-hitl")
    assert state.status == RunStatus.NO_RESTOCK

    resumed = orch.resume("run-no-restock-hitl")
    assert resumed.status == RunStatus.NO_RESTOCK

    with pytest.raises(WorkflowStateError, match="NO_RESTOCK"):
        orch.approve("run-no-restock-hitl", approver="Ops")
    with pytest.raises(WorkflowStateError, match="NO_RESTOCK"):
        orch.reject("run-no-restock-hitl", reason="n/a")


def test_moq_floor_only_when_restock_needed(graph: LocalGraphAdapter) -> None:
    # Restock needed → MOQ floor applies.
    assessment, _ = InventoryAnalyst().assess(graph, "SKU-WIDGET-100")
    assert assessment.needs_restock and assessment.recommended_qty > 0
    sourcing, _ = SourcingAgent().source(graph, "SKU-WIDGET-100", assessment.recommended_qty)
    draft, _ = PODrafter().draft(graph, "run-moq-ok", assessment, sourcing)
    assert draft.quantity >= sourcing.selected.moq

    # Healthy stock → drafting must refuse (never invent MOQ-sized PO).
    healthy, _ = InventoryAnalyst().assess(graph, "SKU-BELT-V45")
    assert healthy.needs_restock is False
    assert healthy.recommended_qty == 0
    with pytest.raises(WorkflowStateError, match="NO_RESTOCK|needs_restock"):
        # Even if sourcing were forced, drafter must not apply MOQ floor.
        forced_sourcing, _ = SourcingAgent().source(graph, "SKU-BELT-V45", 0)
        PODrafter().draft(graph, "run-moq-bad", healthy, forced_sourcing)


def test_missing_vendor_secret_raises(tmp_path: Path) -> None:
    secrets_path = tmp_path / "empty_secrets.json"
    secrets_path.write_text("{}", encoding="utf-8")
    adapter = LocalOnePasswordAdapter(secrets_path)
    po = PurchaseOrderDraft(
        po_id="PO-MISS",
        run_id="run-miss",
        sku_id="SKU-WIDGET-100",
        sku_name="Industrial Widget 100",
        supplier_id="SUP-ACME-PARTS",
        supplier_name="Acme",
        relationship_id="REL-WIDGET-ACME",
        quantity=100,
        unit_cost=4.25,
        lead_time_days=7,
        total_cost=425.0,
        warehouse="WH-EAST-01",
        urgency="high",
        rationale="test",
        citations=["SKU-WIDGET-100", "SUP-ACME-PARTS", "REL-WIDGET-ACME"],
        approved=True,
        approver="Tester",
        approved_at=utc_now(),
    )
    with pytest.raises(CredentialScopeError, match="Secret not found"):
        adapter.get_vendor_token("SUP-ACME-PARTS", scope="execute_po", approved_po=po)


runner = CliRunner()


@pytest.fixture
def cli_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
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


def test_cli_crash_after_await_approval_rejected(cli_env) -> None:
    result = runner.invoke(
        app,
        ["run", "--sku", "SKU-WIDGET-100", "--crash-after", "await_approval"],
    )
    assert result.exit_code == 1, result.output
    assert "await_approval" in result.output
    assert "Crashable steps" in result.output or "crashable" in result.output.lower()
    assert "detect_low_stock" in result.output


def test_cli_unknown_sku(cli_env) -> None:
    result = runner.invoke(app, ["run", "--sku", "SKU-DOES-NOT-EXIST"])
    assert result.exit_code == 1, result.output
    assert "SKU not found" in result.output or "not found" in result.output.lower()


def test_cli_healthy_stock_no_restock(cli_env) -> None:
    result = runner.invoke(app, ["run", "--sku", "SKU-SEAL-Kit-A"])
    assert result.exit_code == 0, result.output
    assert "NO_RESTOCK" in result.output
    assert "WAITING_APPROVAL" not in result.output
