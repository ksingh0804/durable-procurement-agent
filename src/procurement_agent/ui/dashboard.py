"""Approval & Recovery Dashboard — Streamlit UI for the procurement agent.

Launch (local-first, zero keys)::

    pip install -e ".[ui]" && streamlit run src/procurement_agent/ui/dashboard.py
"""

from __future__ import annotations

from procurement_agent.exceptions import ProcurementError
from procurement_agent.models import RunStatus
from procurement_agent.orchestrator import ProcurementOrchestrator
from procurement_agent.ui.helpers import (
    CRASH_AFTER_OPTIONS,
    approve_run,
    build_credential_audit,
    format_no_restock,
    format_recovery_proof,
    format_span_rows,
    format_supplier_evidence,
    list_notification_events,
    list_run_choices,
    list_sku_choices,
    reject_run,
    resume_run,
    trigger_restock_run,
)


def _get_orch() -> ProcurementOrchestrator:
    import streamlit as st

    if "orch" not in st.session_state:
        st.session_state.orch = ProcurementOrchestrator()
    return st.session_state.orch


def main() -> None:
    import streamlit as st

    st.set_page_config(
        page_title="Procurement Approval & Recovery",
        page_icon="📦",
        layout="wide",
        initial_sidebar_state="expanded",
    )

    st.markdown(
        """
        <style>
        .block-container { padding-top: 1.25rem; }
        div[data-testid="stMetricValue"] { font-size: 1.35rem; }
        .proof-ok { background: #e8f5e9; border-left: 4px solid #2e7d32; padding: 0.75rem 1rem; }
        .proof-bad { background: #ffebee; border-left: 4px solid #c62828; padding: 0.75rem 1rem; }
        .panel {
          background: #f7f9fc; border: 1px solid #d9e2ec;
          border-radius: 8px; padding: 0.9rem 1rem;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )

    st.title("Durable Procurement — Approval & Recovery")
    st.caption(
        "Trigger restock runs, inspect graph-grounded supplier evidence, resume from "
        "Diagrid checkpoints, review Nasiko recovery proof, approve or reject POs with a "
        "1Password scope audit, and inspect notification / alert delivery status. "
        "Local-first by default — no API keys required."
    )

    orch = _get_orch()

    with st.sidebar:
        st.header("Runs")
        if st.button("Refresh run list", use_container_width=True):
            st.rerun()
        runs = list_run_choices(orch)
        run_labels = ["— select a run —"] + [r["label"] for r in runs]
        selected_label = st.selectbox("Existing runs", run_labels, index=0)
        selected_run_id = None
        if selected_label != "— select a run —":
            selected_run_id = next(
                r["run_id"] for r in runs if r["label"] == selected_label
            )
            st.session_state["active_run_id"] = selected_run_id

        st.divider()
        st.subheader("Trigger Restock Run")
        skus = list_sku_choices(orch)
        sku_labels = [s["label"] for s in skus]
        sku_choice = st.selectbox("Seeded SKU", sku_labels, index=0 if sku_labels else None)
        crash_choice = st.selectbox("Crash after (optional)", CRASH_AFTER_OPTIONS, index=0)
        if st.button("Start restock run", type="primary", use_container_width=True):
            sku_id = next(s["sku_id"] for s in skus if s["label"] == sku_choice)
            try:
                result = trigger_restock_run(orch, sku_id, crash_after=crash_choice)
                st.session_state["active_run_id"] = result["run_id"]
                st.session_state["last_action"] = result
                st.rerun()
            except ProcurementError as exc:
                st.error(str(exc))

    active_run_id = st.session_state.get("active_run_id")
    if st.session_state.get("last_action"):
        action = st.session_state["last_action"]
        if action.get("crashed"):
            st.warning(action.get("message", "Run crashed"))
        elif action.get("ok"):
            st.success(action.get("message", "OK"))
        elif action.get("error"):
            st.error(action["error"])

    if not active_run_id:
        st.info("Select a seeded SKU and start a restock run, or pick an existing run.")
        return

    try:
        state = orch.get_state(active_run_id)
    except ProcurementError as exc:
        st.error(str(exc))
        return

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Run", state.run_id)
    c2.metric("SKU", state.sku_id)
    c3.metric("Status", state.status.value)
    c4.metric("Current step", state.current_step or "—")

    # --- Crash / Resume -------------------------------------------------
    if state.status == RunStatus.CRASHED:
        st.markdown("### Crash Simulation & Durable Resume")
        st.error(
            f"Run crashed after `{state.crash_after or state.current_step}`. "
            "Completed steps are checkpointed in Diagrid — resume will skip them "
            "with `skipped_from_checkpoint` (0 tokens)."
        )
        if st.button("Resume from Checkpoint", type="primary"):
            try:
                result = resume_run(orch, active_run_id)
                st.session_state["last_action"] = result
                st.rerun()
            except ProcurementError as exc:
                st.error(str(exc))

    # --- NO_RESTOCK -----------------------------------------------------
    if state.status == RunStatus.NO_RESTOCK:
        panel = format_no_restock(state)
        st.markdown("### Healthy Stock — NO_RESTOCK")
        st.markdown(
            f"**{panel['headline']}**  \n{panel['detail']}"
        )
        st.json(
            {
                "on_hand": panel.get("on_hand"),
                "reorder_point": panel.get("reorder_point"),
                "recommended_qty": panel.get("recommended_qty"),
                "trigger_reason": panel.get("trigger_reason"),
                "citations": panel.get("citations"),
            }
        )

    # --- Graph evidence -------------------------------------------------
    st.markdown("### Graph-Grounded Supplier Evidence")
    evidence = format_supplier_evidence(orch, state)
    left, right = st.columns(2)
    with left:
        st.markdown("**SKU stock vs reorder point**")
        st.json(evidence["sku"])
        st.markdown("**Supplier options**")
        if evidence["suppliers"]:
            st.dataframe(evidence["suppliers"], use_container_width=True, hide_index=True)
        else:
            st.write("No supplier options.")
    with right:
        st.markdown("**Approved substitutes**")
        st.dataframe(
            evidence["approved_substitutes"] or [{"info": "none"}],
            use_container_width=True,
            hide_index=True,
        )
        st.markdown("**Unapproved substitutes**")
        st.dataframe(
            evidence["unapproved_substitutes"] or [{"info": "none"}],
            use_container_width=True,
            hide_index=True,
        )
        if evidence["draft_citations"]:
            st.markdown("**Drafted PO graph citations**")
            st.code(", ".join(evidence["draft_citations"]))
        if evidence.get("selected_supplier"):
            st.markdown("**Selected supplier (from draft)**")
            st.json(evidence["selected_supplier"])

    if state.draft:
        st.markdown("#### Purchase Order Draft")
        draft = state.draft
        st.markdown(
            f"**{draft.po_id}** → `{draft.supplier_name}` (`{draft.supplier_id}`)  \n"
            f"Qty **{draft.quantity}** @ ${draft.unit_cost:.2f} = "
            f"**${draft.total_cost:.2f}** · lead time {draft.lead_time_days}d  \n"
            f"{draft.rationale}"
        )

    # --- HITL Approval --------------------------------------------------
    if state.status == RunStatus.WAITING_APPROVAL:
        st.markdown("### Human-in-the-Loop Approval")
        a1, a2 = st.columns(2)
        with a1:
            approver = st.text_input("Approver name", value="Ops Manager", key="approver")
            if st.button("Approve & Execute PO", type="primary"):
                try:
                    result = approve_run(orch, active_run_id, approver)
                    st.session_state["last_action"] = result
                    st.rerun()
                except ProcurementError as exc:
                    st.error(str(exc))
        with a2:
            reason = st.text_input("Rejection reason", key="reject_reason")
            if st.button("Reject PO"):
                try:
                    result = reject_run(orch, active_run_id, reason)
                    st.session_state["last_action"] = result
                    st.rerun()
                except ProcurementError as exc:
                    st.error(str(exc))

    # --- Nasiko traces + recovery proof --------------------------------
    st.markdown("### Nasiko Trace Spans & Recovery Proof")
    spans = orch.get_trace(active_run_id)
    rows = format_span_rows(spans)
    if rows:
        st.dataframe(rows, use_container_width=True, hide_index=True)
    else:
        st.write("No spans recorded yet.")

    summary = orch.recovery_summary(active_run_id)
    proof = format_recovery_proof(summary)
    css = "proof-ok" if proof["clean"] else "proof-bad"
    st.markdown(
        f'<div class="{css}"><strong>{proof["headline"]}</strong><br/>{proof["proof"]}</div>',
        unsafe_allow_html=True,
    )
    st.json(
        {
            "completed_before_crash": proof["completed_before_crash"],
            "skipped_from_checkpoint": proof["skipped_from_checkpoint"],
            "executed_after_resume": proof["executed_after_resume"],
            "duplicate_step_executions": proof["duplicate_step_executions"],
            "duplicate_tokens_on_resumed_steps": proof["duplicate_tokens_on_resumed_steps"],
        }
    )

    # --- Notifications / alert delivery --------------------------------
    st.markdown("### Notification Events & Alert Delivery")
    notif_rows = list_notification_events(orch, active_run_id)
    if notif_rows:
        st.dataframe(notif_rows, use_container_width=True, hide_index=True)
    else:
        st.write("No notification events recorded for this run yet.")

    # --- Credential audit ----------------------------------------------
    st.markdown("### 1Password Credential Scope Audit")
    audit = build_credential_audit(orch, state)
    st.markdown(
        f"**Enforced scope:** `{audit['enforced_scope']}` only after approval  \n"
        f"**op:// reference:** `{audit.get('op_reference') or '— (no draft yet)'}`  \n"
        f"**Redacted confirmation:** `{audit.get('redacted_confirmation') or 'n/a'}`  \n"
        f"**Zero secret leakage into checkpoints/traces/notifications:** "
        f"{'yes' if audit['zero_secret_leakage'] else 'NO'}"
    )
    st.caption(audit["scope_rule"])
    if audit["secret_tool_calls"]:
        st.markdown("**Scoped secret tool calls (redacted args)**")
        st.json(audit["secret_tool_calls"])
    for note in audit["notes"]:
        st.markdown(f"- {note}")


if __name__ == "__main__":
    main()
