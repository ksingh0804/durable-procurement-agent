"""1Password scoped credential enforcement + no secret leakage."""

from __future__ import annotations

from pathlib import Path

import pytest

from procurement_agent.adapters.onepassword import LocalOnePasswordAdapter
from procurement_agent.exceptions import CredentialScopeError, SimulatedCrashError
from procurement_agent.models import PurchaseOrderDraft, WorkflowStep, utc_now
from procurement_agent.orchestrator import ProcurementOrchestrator
from tests.conftest import assert_no_raw_secrets


def _approved_po(supplier_id: str = "SUP-ACME-PARTS") -> PurchaseOrderDraft:
    return PurchaseOrderDraft(
        po_id="PO-TEST",
        run_id="run-sec",
        sku_id="SKU-WIDGET-100",
        sku_name="Industrial Widget 100",
        supplier_id=supplier_id,
        supplier_name="Acme",
        relationship_id="REL-WIDGET-ACME",
        quantity=100,
        unit_cost=4.25,
        lead_time_days=7,
        total_cost=425.0,
        warehouse="WH-EAST-01",
        urgency="high",
        rationale="test",
        citations=["SKU-WIDGET-100", supplier_id, "REL-WIDGET-ACME"],
        approved=True,
        approver="Tester",
        approved_at=utc_now(),
    )


def test_unauthorized_scopes_raise(secrets_file: Path) -> None:
    adapter = LocalOnePasswordAdapter(secrets_file)
    po = _approved_po()
    for scope in (
        "inventory_analyst",
        "sourcing_agent",
        "po_drafter",
        "detect_low_stock",
        "graph_sourcing",
        "draft_po",
    ):
        with pytest.raises(CredentialScopeError):
            adapter.get_vendor_token("SUP-ACME-PARTS", scope=scope, approved_po=po)


def test_unapproved_po_raises(secrets_file: Path) -> None:
    adapter = LocalOnePasswordAdapter(secrets_file)
    po = _approved_po()
    po = po.model_copy(update={"approved": False})
    with pytest.raises(CredentialScopeError):
        adapter.get_vendor_token("SUP-ACME-PARTS", scope="execute_po", approved_po=po)


def test_missing_po_context_raises(secrets_file: Path) -> None:
    adapter = LocalOnePasswordAdapter(secrets_file)
    with pytest.raises(CredentialScopeError):
        adapter.get_vendor_token("SUP-ACME-PARTS", scope="execute_po", approved_po=None)


def test_execute_scope_with_approved_po_returns_token(secrets_file: Path) -> None:
    adapter = LocalOnePasswordAdapter(secrets_file)
    token = adapter.get_vendor_token(
        "SUP-ACME-PARTS", scope="execute_po", approved_po=_approved_po()
    )
    assert token.startswith("tok_acme_")
    assert adapter.redact(token) == "***REDACTED***"


def test_secrets_never_leak_into_checkpoints_or_traces(
    orch: ProcurementOrchestrator, tmp_services
) -> None:
    known = list(tmp_services.secrets._secrets.values())  # noqa: SLF001

    with pytest.raises(SimulatedCrashError):
        orch.start(
            "SKU-WIDGET-100",
            run_id="run-sec-leak",
            crash_after=WorkflowStep.DRAFT_PO.value,
        )
    orch.resume("run-sec-leak")
    orch.approve("run-sec-leak", approver="SecOps")

    for path in list(tmp_services.settings.state_dir.glob("*")) + list(
        tmp_services.settings.trace_dir.glob("*")
    ):
        if path.is_file():
            assert_no_raw_secrets(path, known)
            if path.suffix.lower() in {".sqlite3", ".db", ".sqlite"}:
                text = path.read_bytes().decode("latin-1", errors="ignore")
            else:
                text = path.read_text(encoding="utf-8")
            # Redaction marker may appear; raw tok_ values must not.
            assert "tok_acme_live_demo" not in text
