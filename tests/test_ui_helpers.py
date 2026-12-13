"""Streamlit UI helper coverage — no live Streamlit server required."""

from __future__ import annotations

from procurement_agent.adapters.notifications import NotificationEvent
from procurement_agent.models import RunStatus, WorkflowStep
from procurement_agent.orchestrator import ProcurementOrchestrator
from procurement_agent.ui.helpers import (
    CRASH_AFTER_OPTIONS,
    approve_run,
    build_credential_audit,
    find_secret_like_values,
    format_no_restock,
    format_recovery_proof,
    format_span_rows,
    format_supplier_evidence,
    list_notification_events,
    list_run_choices,
    list_sku_choices,
    reject_run,
    resume_run,
    scan_for_secret_leakage,
    trigger_restock_run,
)


def test_crash_after_options_include_none_and_crashable() -> None:
    assert CRASH_AFTER_OPTIONS[0] == "None"
    assert "graph_sourcing" in CRASH_AFTER_OPTIONS
    assert "await_approval" not in CRASH_AFTER_OPTIONS


def test_list_sku_choices(orch: ProcurementOrchestrator) -> None:
    skus = list_sku_choices(orch)
    ids = {s["sku_id"] for s in skus}
    assert "SKU-WIDGET-100" in ids
    assert "SKU-SEAL-Kit-A" in ids
    assert all("label" in s and "on_hand" in s for s in skus)


def test_trigger_restock_and_crash_resume_flow(orch: ProcurementOrchestrator) -> None:
    started = trigger_restock_run(
        orch, "SKU-WIDGET-100", crash_after="graph_sourcing"
    )
    assert started["ok"] is True
    assert started["crashed"] is True
    assert started["status"] == RunStatus.CRASHED.value
    run_id = started["run_id"]

    runs = list_run_choices(orch)
    assert any(r["run_id"] == run_id for r in runs)

    resumed = resume_run(orch, run_id)
    assert resumed["ok"] is True
    assert resumed["status"] == RunStatus.WAITING_APPROVAL.value
    proof = resumed["recovery"]
    assert proof["duplicate_step_executions"] == 0
    assert proof["duplicate_tokens_on_resumed_steps"] == 0
    assert proof["clean"] is True
    assert "0 duplicate" in proof["headline"]


def test_trigger_without_crash_reaches_waiting_approval(
    orch: ProcurementOrchestrator,
) -> None:
    result = trigger_restock_run(orch, "SKU-WIDGET-100", crash_after="None")
    assert result["crashed"] is False
    assert result["status"] == RunStatus.WAITING_APPROVAL.value


def test_healthy_stock_no_restock_formatting(orch: ProcurementOrchestrator) -> None:
    result = trigger_restock_run(orch, "SKU-SEAL-Kit-A", crash_after=None)
    assert result["status"] == RunStatus.NO_RESTOCK.value
    state = orch.get_state(result["run_id"])
    panel = format_no_restock(state)
    assert panel["applicable"] is True
    assert panel["sku_id"] == "SKU-SEAL-Kit-A"
    assert "does not need restocking" in panel["detail"]

    evidence = format_supplier_evidence(orch, state)
    assert evidence["sku"]["id"] == "SKU-SEAL-Kit-A"
    assert evidence["no_restock"] is not None


def test_approve_reject_and_credential_audit(orch: ProcurementOrchestrator) -> None:
    started = trigger_restock_run(orch, "SKU-WIDGET-100", crash_after="None")
    run_id = started["run_id"]

    bad = approve_run(orch, run_id, "   ")
    assert bad["ok"] is False

    approved = approve_run(orch, run_id, "Ops Manager")
    assert approved["ok"] is True
    assert approved["status"] == RunStatus.COMPLETED.value
    audit = approved["credential_audit"]
    assert audit["enforced_scope"] == "execute_po"
    assert audit["op_reference"] == "op://procurement/vendors/SUP-ACME-PARTS/api_token"
    assert audit["redacted_confirmation"] == "***REDACTED***"
    assert audit["zero_secret_leakage"] is True
    assert audit["executed"] is True

    # Separate reject path
    other = trigger_restock_run(orch, "SKU-BEARING-220", crash_after="None")
    rejected = reject_run(orch, other["run_id"], "Price too high")
    assert rejected["ok"] is True
    assert rejected["status"] == RunStatus.REJECTED.value
    empty = reject_run(orch, other["run_id"], "")
    assert empty["ok"] is False


def test_supplier_evidence_includes_citations_and_substitutes(
    orch: ProcurementOrchestrator,
) -> None:
    started = trigger_restock_run(orch, "SKU-GASKET-R12", crash_after="None")
    state = orch.get_state(started["run_id"])
    evidence = format_supplier_evidence(orch, state)
    assert evidence["suppliers"]
    assert evidence["approved_substitutes"]
    assert evidence["unapproved_substitutes"]
    assert evidence["draft_citations"]
    assert state.draft is not None
    assert all(c in evidence["draft_citations"] for c in state.draft.citations[:1])


def test_span_rows_and_recovery_proof_summary(orch: ProcurementOrchestrator) -> None:
    crashed = trigger_restock_run(
        orch, "SKU-WIDGET-100", crash_after=WorkflowStep.DETECT_LOW_STOCK.value
    )
    run_id = crashed["run_id"]
    resume_run(orch, run_id)
    spans = orch.get_trace(run_id)
    rows = format_span_rows(spans)
    assert rows
    assert any(r["skipped_from_checkpoint"] for r in rows)
    assert any(r["status"] == "crashed" for r in rows)

    summary = orch.recovery_summary(run_id)
    proof = format_recovery_proof(summary)
    assert proof["clean"] is True
    assert proof["duplicate_step_executions"] == 0
    assert proof["duplicate_tokens_on_resumed_steps"] == 0


def test_credential_audit_before_execute(orch: ProcurementOrchestrator) -> None:
    started = trigger_restock_run(orch, "SKU-WIDGET-100", crash_after="None")
    state = orch.get_state(started["run_id"])
    audit = build_credential_audit(orch, state)
    assert audit["enforced_scope"] == "execute_po"
    assert audit["executed"] is False
    assert audit["op_reference"] is not None


def test_find_secret_like_values_detects_patterns() -> None:
    hits = find_secret_like_values(
        {
            "a": "Bearer sk-live-abcdef123456",
            "b": "tok_acme_live_demo",
            "c": "ops_abc123XYZ",
            "d": "vendor-secret-value",
            "safe": "op://procurement/vendors/SUP-ACME-PARTS/api_token",
            "redacted": "***REDACTED***",
        }
    )
    assert any("Bearer" in h for h in hits)
    assert any(h.startswith("tok_") for h in hits)
    assert any(h.startswith("ops_") for h in hits)
    assert any("vendor-secret" in h for h in hits)
    # op:// references must not be treated as leaked secrets.
    assert not any(h.startswith("op://") for h in hits)
    assert scan_for_secret_leakage({"ok": True, "token": "***REDACTED***"}) is True
    assert scan_for_secret_leakage({"token": "tok_leaked"}) is False


def test_credential_audit_zero_secret_leakage_true_on_clean_run(
    orch: ProcurementOrchestrator,
) -> None:
    """BUG-3: clean executed run must report zero_secret_leakage=True via real scan."""
    started = trigger_restock_run(orch, "SKU-WIDGET-100", crash_after="None")
    approve_run(orch, started["run_id"], "Ops Manager")
    state = orch.get_state(started["run_id"])
    audit = build_credential_audit(orch, state)
    assert audit["zero_secret_leakage"] is True
    assert audit["leak_hits"] == []


def test_credential_audit_zero_secret_leakage_false_when_leaked(
    orch: ProcurementOrchestrator,
) -> None:
    """BUG-3: injecting a secret-like value into traces must flip the flag to False."""
    from pathlib import Path

    started = trigger_restock_run(orch, "SKU-WIDGET-100", crash_after="None")
    run_id = started["run_id"]
    leaked = "tok_should_never_appear_in_audit"
    # Bypass LocalNasikoAdapter redaction by appending a raw span line.
    jsonl = Path(orch.svc.settings.trace_dir) / f"{run_id}.jsonl"
    existing = jsonl.read_text(encoding="utf-8") if jsonl.exists() else ""
    jsonl.write_text(
        existing
        + (
            f'{{"run_id":"{run_id}","step_name":"leak","attempt":1,'
            f'"status":"completed","tool_calls":[{{"tool":"x","args":{{"api_token":"{leaked}"}}}}],'
            f'"latency_ms":0,"tokens_used":0,"message":null,'
            f'"timestamp":"2026-01-01T00:00:00Z","metadata":{{}}}}\n'
        ),
        encoding="utf-8",
    )
    state = orch.get_state(run_id)
    audit = build_credential_audit(orch, state)
    assert audit["zero_secret_leakage"] is False
    assert any(leaked == hit or leaked in hit for hit in audit["leak_hits"])


def test_list_notification_events_after_waiting(
    orch: ProcurementOrchestrator,
) -> None:
    started = trigger_restock_run(orch, "SKU-WIDGET-100", crash_after="None")
    rows = list_notification_events(orch, started["run_id"])
    assert rows
    assert any(r["status"] == RunStatus.WAITING_APPROVAL.value for r in rows)
    assert all("delivery_status" in r for r in rows)


def test_credential_audit_scans_notification_payloads_clean(
    orch: ProcurementOrchestrator,
) -> None:
    started = trigger_restock_run(orch, "SKU-WIDGET-100", crash_after="None")
    approve_run(orch, started["run_id"], "Ops Manager")
    state = orch.get_state(started["run_id"])
    audit = build_credential_audit(orch, state)
    assert audit["notification_event_count"] >= 2  # WAITING_APPROVAL + COMPLETED
    assert audit["zero_secret_leakage"] is True


def test_credential_audit_scans_notification_payloads_leaked(
    orch: ProcurementOrchestrator,
) -> None:
    started = trigger_restock_run(orch, "SKU-WIDGET-100", crash_after="None")
    run_id = started["run_id"]
    leaked = "tok_leaked_in_notification_event"
    orch.svc.notifications.notify(
        NotificationEvent(
            run_id=run_id,
            sku_id="SKU-WIDGET-100",
            status="WAITING_APPROVAL",
            title="leak test",
            message=f"accidentally included {leaked}",
            delivery_backend="local",
            delivery_status="delivered",
        )
    )
    state = orch.get_state(run_id)
    audit = build_credential_audit(orch, state)
    assert audit["zero_secret_leakage"] is False
    assert any(leaked == hit or leaked in hit for hit in audit["leak_hits"])
