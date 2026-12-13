"""Streamlit Approval & Recovery Dashboard (optional ``ui`` extra)."""

from procurement_agent.ui.helpers import (
    CRASH_AFTER_OPTIONS,
    approve_run,
    build_credential_audit,
    format_no_restock,
    format_recovery_proof,
    format_run_summary,
    format_span_rows,
    format_supplier_evidence,
    list_run_choices,
    list_sku_choices,
    reject_run,
    resume_run,
    trigger_restock_run,
)

__all__ = [
    "CRASH_AFTER_OPTIONS",
    "approve_run",
    "build_credential_audit",
    "format_no_restock",
    "format_recovery_proof",
    "format_run_summary",
    "format_span_rows",
    "format_supplier_evidence",
    "list_run_choices",
    "list_sku_choices",
    "reject_run",
    "resume_run",
    "trigger_restock_run",
]
