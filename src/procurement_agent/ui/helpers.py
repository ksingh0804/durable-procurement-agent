"""Pure, testable helpers for the Streamlit Approval & Recovery Dashboard.

These functions wrap ``ProcurementOrchestrator`` / graph reads and return plain
dicts / lists so they can be unit-tested without a live Streamlit server.
"""

from __future__ import annotations

import re
from typing import Any

from procurement_agent.exceptions import SimulatedCrashError
from procurement_agent.models import (
    CRASHABLE_STEPS,
    RecoverySummary,
    RunStatus,
    SpanStatus,
    TraceSpan,
    WorkflowState,
)
from procurement_agent.orchestrator import ProcurementOrchestrator

CRASH_AFTER_OPTIONS: tuple[str, ...] = ("None",) + tuple(
    step.value for step in CRASHABLE_STEPS
)

# Patterns that indicate a leaked credential / API token in *string values*.
# Keys like ``op_reference`` are ignored because we walk values only.
_SECRET_LIKE_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\bops_[A-Za-z0-9_-]+",  # 1Password service-account tokens
        r"\bop_[A-Za-z0-9_-]{8,}",  # op_… API tokens (not op:// refs)
        r"\bBearer\s+[A-Za-z0-9._\-+=/]+",
        r"\bsk-[A-Za-z0-9_-]{8,}",
        r"\btok_[A-Za-z0-9_-]+",
        r"vendor-secret",
    )
)
_SAFE_VALUE_PREFIXES = ("op://", "***")


def _iter_string_values(payload: Any) -> list[str]:
    """Collect string values from nested dict/list structures (keys ignored)."""
    found: list[str] = []
    if isinstance(payload, str):
        found.append(payload)
    elif isinstance(payload, dict):
        for value in payload.values():
            found.extend(_iter_string_values(value))
    elif isinstance(payload, (list, tuple, set)):
        for item in payload:
            found.extend(_iter_string_values(item))
    elif payload is None or isinstance(payload, (bool, int, float)):
        pass
    else:
        # Fallback for unexpected objects (e.g. datetime already serialized).
        found.append(str(payload))
    return found


def find_secret_like_values(payload: Any) -> list[str]:
    """Return secret-like substrings found in payload *values* (not keys)."""
    hits: list[str] = []
    for text in _iter_string_values(payload):
        if not text or text.startswith(_SAFE_VALUE_PREFIXES):
            continue
        for pattern in _SECRET_LIKE_PATTERNS:
            for match in pattern.finditer(text):
                value = match.group(0)
                if value not in hits:
                    hits.append(value)
    return hits


def scan_for_secret_leakage(*payloads: Any) -> bool:
    """Return True when no secret-like values appear in any payload."""
    for payload in payloads:
        if find_secret_like_values(payload):
            return False
    return True


def list_sku_choices(orch: ProcurementOrchestrator) -> list[dict[str, Any]]:
    """Return seeded SKUs with stock vs reorder-point summary for the UI picker."""
    rows: list[dict[str, Any]] = []
    for sku in orch.svc.graph.list_skus():
        rows.append(
            {
                "sku_id": sku.id,
                "name": sku.name,
                "on_hand": sku.on_hand,
                "reorder_point": sku.reorder_point,
                "safety_stock": sku.safety_stock,
                "urgency": sku.urgency,
                "status": sku.status,
                "primary_supplier_issue": sku.primary_supplier_issue,
                "label": (
                    f"{sku.id} — {sku.name} "
                    f"(on_hand={sku.on_hand}, ROP={sku.reorder_point})"
                ),
            }
        )
    return rows


def list_run_choices(orch: ProcurementOrchestrator) -> list[dict[str, Any]]:
    """List durable workflow runs newest-first for the dashboard sidebar."""
    workflow = orch.svc.workflow
    if not hasattr(workflow, "list_runs"):
        return []
    runs: list[WorkflowState] = workflow.list_runs()
    return [
        {
            "run_id": r.run_id,
            "sku_id": r.sku_id,
            "status": r.status.value,
            "current_step": r.current_step,
            "completed_steps": list(r.completed_steps),
            "updated_at": r.updated_at.isoformat(),
            "label": f"{r.run_id} · {r.sku_id} · {r.status.value}",
        }
        for r in runs
    ]


def list_notification_events(
    orch: ProcurementOrchestrator, run_id: str | None = None
) -> list[dict[str, Any]]:
    """Recent notification / alert delivery events for a run (or all runs)."""
    notifications = getattr(orch.svc, "notifications", None)
    if notifications is None or not hasattr(notifications, "list_notifications"):
        return []
    events = notifications.list_notifications(run_id)
    rows: list[dict[str, Any]] = []
    for event in events:
        payload = event.model_dump(mode="json")
        rows.append(
            {
                "event_id": payload.get("event_id"),
                "run_id": payload.get("run_id"),
                "sku_id": payload.get("sku_id"),
                "status": payload.get("status"),
                "title": payload.get("title"),
                "message": payload.get("message"),
                "delivery_backend": payload.get("delivery_backend"),
                "delivery_status": payload.get("delivery_status"),
                "delivery_detail": payload.get("delivery_detail"),
                "created_at": payload.get("created_at"),
                "po_id": payload.get("po_id"),
                "supplier_id": payload.get("supplier_id"),
                "total_cost": payload.get("total_cost"),
            }
        )
    # Newest first for the dashboard.
    rows.reverse()
    return rows


def trigger_restock_run(
    orch: ProcurementOrchestrator,
    sku_id: str,
    *,
    crash_after: str | None = None,
) -> dict[str, Any]:
    """Start a restock run; capture simulated crash without raising to the UI."""
    step = None if not crash_after or crash_after == "None" else crash_after
    try:
        state = orch.start(sku_id, crash_after=step)
        return {
            "ok": True,
            "crashed": False,
            "run_id": state.run_id,
            "status": state.status.value,
            "message": (
                f"Run {state.run_id} finished step advance "
                f"with status {state.status.value}."
            ),
            "state": format_run_summary(state),
        }
    except SimulatedCrashError as exc:
        state = orch.get_state(exc.run_id)
        return {
            "ok": True,
            "crashed": True,
            "run_id": exc.run_id,
            "status": state.status.value,
            "crash_after": exc.step,
            "message": (
                f"Simulated crash after '{exc.step}' for run {exc.run_id}. "
                "Use Resume from Checkpoint to continue without re-running completed steps."
            ),
            "state": format_run_summary(state),
        }


def resume_run(orch: ProcurementOrchestrator, run_id: str) -> dict[str, Any]:
    """Resume a crashed (or runnable) workflow from the last Diagrid checkpoint."""
    state = orch.resume(run_id)
    summary = orch.recovery_summary(run_id)
    return {
        "ok": True,
        "run_id": run_id,
        "status": state.status.value,
        "message": f"Resumed {run_id} → {state.status.value}",
        "state": format_run_summary(state),
        "recovery": format_recovery_proof(summary),
    }


def approve_run(
    orch: ProcurementOrchestrator, run_id: str, approver: str
) -> dict[str, Any]:
    """Approve a WAITING_APPROVAL run and continue into execute_po."""
    name = (approver or "").strip()
    if not name:
        return {"ok": False, "error": "Approver name is required."}
    state = orch.approve(run_id, approver=name)
    return {
        "ok": True,
        "run_id": run_id,
        "status": state.status.value,
        "message": f"Approved by {name}; status={state.status.value}",
        "state": format_run_summary(state),
        "credential_audit": build_credential_audit(orch, state),
    }


def reject_run(
    orch: ProcurementOrchestrator, run_id: str, reason: str
) -> dict[str, Any]:
    """Reject a pending PO — no secrets retrieved, no vendor call."""
    text = (reason or "").strip()
    if not text:
        return {"ok": False, "error": "Rejection reason is required."}
    state = orch.reject(run_id, reason=text)
    return {
        "ok": True,
        "run_id": run_id,
        "status": state.status.value,
        "message": f"Rejected: {text}",
        "state": format_run_summary(state),
    }


def format_run_summary(state: WorkflowState) -> dict[str, Any]:
    """Compact run snapshot for tables / status panels."""
    draft = None
    if state.draft is not None:
        draft = {
            "po_id": state.draft.po_id,
            "supplier_id": state.draft.supplier_id,
            "supplier_name": state.draft.supplier_name,
            "quantity": state.draft.quantity,
            "unit_cost": state.draft.unit_cost,
            "total_cost": state.draft.total_cost,
            "lead_time_days": state.draft.lead_time_days,
            "citations": list(state.draft.citations),
            "approved": state.draft.approved,
            "approver": state.draft.approver,
            "rationale": state.draft.rationale,
            "substitution_rationale": state.draft.substitution_rationale,
        }
    assessment = None
    if state.assessment is not None:
        assessment = state.assessment.model_dump(mode="json")
    receipt = None
    if state.receipt is not None:
        receipt = state.receipt.model_dump(mode="json")
    return {
        "run_id": state.run_id,
        "sku_id": state.sku_id,
        "status": state.status.value,
        "completed_steps": list(state.completed_steps),
        "current_step": state.current_step,
        "crash_after": state.crash_after,
        "error": state.error,
        "rejection_reason": state.rejection_reason,
        "approver": state.approver,
        "assessment": assessment,
        "draft": draft,
        "receipt": receipt,
        "is_no_restock": state.status == RunStatus.NO_RESTOCK,
        "is_crashed": state.status == RunStatus.CRASHED,
        "is_waiting_approval": state.status == RunStatus.WAITING_APPROVAL,
    }


def format_no_restock(state: WorkflowState) -> dict[str, Any]:
    """Human-readable healthy-stock / NO_RESTOCK panel payload."""
    assessment = state.assessment
    if state.status != RunStatus.NO_RESTOCK and not (
        assessment and not assessment.needs_restock
    ):
        return {
            "applicable": False,
            "headline": "Restock path active",
            "detail": f"Status is {state.status.value}; not a NO_RESTOCK termination.",
        }
    reason = assessment.trigger_reason if assessment else "within_policy"
    on_hand = assessment.on_hand if assessment else None
    rop = assessment.reorder_point if assessment else None
    return {
        "applicable": True,
        "headline": "NO_RESTOCK — stock is healthy",
        "sku_id": state.sku_id,
        "on_hand": on_hand,
        "reorder_point": rop,
        "recommended_qty": assessment.recommended_qty if assessment else 0,
        "trigger_reason": reason,
        "detail": (
            f"SKU {state.sku_id} does not need restocking ({reason}). "
            "No PO was drafted and no approval pause occurred."
        ),
        "citations": list(assessment.citations) if assessment else [],
    }


def format_supplier_evidence(
    orch: ProcurementOrchestrator, state: WorkflowState
) -> dict[str, Any]:
    """Graph-grounded supplier / substitute / citation evidence for a run or SKU."""
    sku = orch.svc.graph.get_sku(state.sku_id)
    options = orch.svc.graph.get_supplier_options(state.sku_id)
    approved_subs = orch.svc.graph.get_approved_substitutes(state.sku_id)
    all_subs = orch.svc.graph.get_all_substitutes(state.sku_id)
    unapproved = [s for s in all_subs if not s.approved]

    enriched: list[dict[str, Any]] = []
    for rel, supplier in options:
        enriched.append(
            {
                "relationship_id": rel.id,
                "supplier_id": rel.supplier_id,
                "supplier_name": supplier.name,
                "role": rel.role,
                "unit_cost": rel.unit_cost,
                "lead_time_days": rel.lead_time_days,
                "moq": rel.moq,
                "reliability_score": supplier.reliability_score,
                "available": rel.available,
                "issue": rel.issue,
            }
        )

    draft_citations = list(state.draft.citations) if state.draft else []
    sourcing_citations = list(state.sourcing.citations) if state.sourcing else []

    return {
        "sku": {
            "id": sku.id,
            "name": sku.name,
            "on_hand": sku.on_hand,
            "reorder_point": sku.reorder_point,
            "safety_stock": sku.safety_stock,
            "urgency": sku.urgency,
            "primary_supplier_issue": sku.primary_supplier_issue,
        },
        "suppliers": enriched,
        "approved_substitutes": [
            {
                "id": s.id,
                "substitute_sku_id": s.substitute_sku_id,
                "rationale": s.rationale,
                "edge_id": s.edge_id,
                "alternate_supplier_id": s.alternate_supplier_id,
            }
            for s in approved_subs
        ],
        "unapproved_substitutes": [
            {
                "id": s.id,
                "substitute_sku_id": s.substitute_sku_id,
                "rationale": s.rationale,
                "edge_id": s.edge_id,
            }
            for s in unapproved
        ],
        "draft_citations": draft_citations,
        "sourcing_citations": sourcing_citations,
        "selected_supplier": (
            {
                "supplier_id": state.draft.supplier_id,
                "supplier_name": state.draft.supplier_name,
                "relationship_id": state.draft.relationship_id,
            }
            if state.draft
            else None
        ),
        "no_restock": format_no_restock(state) if state.status == RunStatus.NO_RESTOCK else None,
    }


def format_span_rows(spans: list[TraceSpan]) -> list[dict[str, Any]]:
    """Flatten Nasiko spans for a dataframe / table."""
    rows: list[dict[str, Any]] = []
    for span in spans:
        rows.append(
            {
                "step_name": span.step_name,
                "attempt": span.attempt,
                "status": span.status.value,
                "skipped_from_checkpoint": span.status
                == SpanStatus.SKIPPED_FROM_CHECKPOINT,
                "latency_ms": span.latency_ms,
                "tokens_used": span.tokens_used,
                "message": span.message or "",
                "timestamp": span.timestamp.isoformat(),
            }
        )
    return rows


def format_recovery_proof(summary: RecoverySummary) -> dict[str, Any]:
    """Recovery Proof panel: emphasize zero duplicate steps/tokens."""
    clean = (
        summary.duplicate_step_executions == 0
        and summary.duplicate_tokens_on_resumed_steps == 0
    )
    return {
        "run_id": summary.run_id,
        "completed_before_crash": list(summary.completed_before_crash),
        "skipped_from_checkpoint": list(summary.skipped_from_checkpoint),
        "executed_after_resume": list(summary.executed_after_resume),
        "duplicate_step_executions": summary.duplicate_step_executions,
        "duplicate_tokens_on_resumed_steps": summary.duplicate_tokens_on_resumed_steps,
        "tokens_before_crash": summary.tokens_before_crash,
        "tokens_after_resume": summary.tokens_after_resume,
        "proof": summary.proof,
        "clean": clean,
        "headline": (
            "Recovery Proof: 0 duplicate steps · 0 duplicate tokens"
            if clean
            else (
                f"Recovery Proof WARNING: "
                f"{summary.duplicate_step_executions} duplicate steps, "
                f"{summary.duplicate_tokens_on_resumed_steps} duplicate tokens"
            )
        ),
    }


def build_credential_audit(
    orch: ProcurementOrchestrator, state: WorkflowState
) -> dict[str, Any]:
    """1Password Credential Scope Audit panel payload (never includes raw secrets)."""
    supplier_id = state.draft.supplier_id if state.draft else None
    ref = None
    if supplier_id is not None and hasattr(orch.svc.secrets, "reference_for"):
        ref = orch.svc.secrets.reference_for(supplier_id)

    executed = (
        state.status == RunStatus.COMPLETED
        and state.receipt is not None
        and "execute_po" in state.completed_steps
    )
    redacted_confirmation = None
    if state.receipt is not None:
        redacted_confirmation = orch.svc.secrets.redact("placeholder")

    spans = orch.get_trace(state.run_id)
    secret_tool_calls = []
    for span in spans:
        for tc in span.tool_calls:
            tool = str(tc.get("tool", ""))
            if "onepassword" in tool or "get_vendor_token" in tool:
                secret_tool_calls.append(
                    {
                        "step": span.step_name,
                        "tool": tool,
                        "args": tc.get("args", {}),
                    }
                )

    run_payload = state.model_dump(mode="json")
    span_payload = [s.model_dump(mode="json") for s in spans]
    notification_payload: list[dict[str, Any]] = []
    notifications = getattr(orch.svc, "notifications", None)
    if notifications is not None and hasattr(notifications, "list_notifications"):
        notification_payload = [
            event.model_dump(mode="json")
            for event in notifications.list_notifications(state.run_id)
        ]
    audit_without_flag = {
        "enforced_scope": "execute_po",
        "scope_rule": (
            "Vendor credentials are retrieved ONLY during execute_po and ONLY after "
            "an approved PurchaseOrderDraft. Analyst/sourcing/drafter scopes are blocked "
            "with CredentialScopeError before any secret backend is contacted."
        ),
        "op_reference": ref,
        "supplier_id": supplier_id,
        "executed": executed,
        "redacted_confirmation": redacted_confirmation,
        "secret_tool_calls": secret_tool_calls,
        "notification_event_count": len(notification_payload),
        "notes": [
            "Checkpoints and Nasiko spans redact token/secret fields as ***REDACTED***.",
            "Rejecting a PO never invokes 1Password.",
            "Live adapters enforce the same scope boundary before `op` / Connect calls.",
            "Persisted notification event payloads are scanned for accidental secret leakage.",
        ],
    }
    leak_hits = (
        find_secret_like_values(run_payload)
        + find_secret_like_values(span_payload)
        + find_secret_like_values(notification_payload)
        + find_secret_like_values(audit_without_flag)
    )
    # Deduplicate while preserving order.
    seen: set[str] = set()
    unique_hits: list[str] = []
    for hit in leak_hits:
        if hit not in seen:
            seen.add(hit)
            unique_hits.append(hit)

    return {
        **audit_without_flag,
        "zero_secret_leakage": len(unique_hits) == 0,
        "leak_hits": unique_hits,
    }
