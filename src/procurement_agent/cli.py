"""CLI entry point: procurement-agent."""

from __future__ import annotations

import json

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from procurement_agent.exceptions import (
    CredentialScopeError,
    ProcurementError,
    SimulatedCrashError,
)
from procurement_agent.models import CRASHABLE_STEPS, RunStatus, SpanStatus
from procurement_agent.orchestrator import ProcurementOrchestrator

app = typer.Typer(
    name="procurement-agent",
    help="Durable Procurement & Restock Agent (Phases 1–3: durable HITL + notifications)",
    add_completion=False,
    no_args_is_help=True,
)
console = Console()


def _orch() -> ProcurementOrchestrator:
    return ProcurementOrchestrator()


def _print_state(state) -> None:
    table = Table(title=f"Run {state.run_id}")
    table.add_column("Field")
    table.add_column("Value")
    table.add_row("SKU", state.sku_id)
    table.add_row("Status", state.status.value)
    table.add_row("Completed steps", ", ".join(state.completed_steps) or "—")
    table.add_row("Current step", state.current_step or "—")
    if state.draft:
        table.add_row("PO", state.draft.po_id)
        table.add_row("Supplier", f"{state.draft.supplier_id} ({state.draft.supplier_name})")
        table.add_row("Qty / Total", f"{state.draft.quantity} / ${state.draft.total_cost:.2f}")
        cites = ", ".join(state.draft.citations[:6])
        if len(state.draft.citations) > 6:
            cites += "…"
        table.add_row("Citations", cites)
    if state.receipt:
        table.add_row("Confirmation", state.receipt.confirmation_id)
    if state.assessment and state.status == RunStatus.NO_RESTOCK:
        table.add_row(
            "Assessment",
            f"needs_restock={state.assessment.needs_restock}, "
            f"recommended_qty={state.assessment.recommended_qty}, "
            f"reason={state.assessment.trigger_reason}",
        )
    if state.rejection_reason:
        table.add_row("Rejection", state.rejection_reason)
    if state.error:
        table.add_row("Error", state.error)
    console.print(table)


@app.command("run")
def run_cmd(
    sku: str = typer.Option(..., "--sku", help="SKU ID to restock, e.g. SKU-WIDGET-100"),
    crash_after: str | None = typer.Option(
        None,
        "--crash-after",
        help=(
            "Simulate crash after this step. Crashable: "
            + ", ".join(s.value for s in CRASHABLE_STEPS)
            + " (not await_approval)"
        ),
    ),
) -> None:
    """Start a new durable procurement run."""
    orch = _orch()
    try:
        state = orch.start(sku, crash_after=crash_after)
    except SimulatedCrashError as exc:
        console.print(
            Panel(
                f"[bold red]Simulated crash[/] after [cyan]{exc.step}[/]\n"
                f"Run ID: [yellow]{exc.run_id}[/]\n"
                f"Resume with: [green]procurement-agent resume {exc.run_id}[/]",
                title="Crash checkpoint saved",
            )
        )
        raise typer.Exit(code=2) from exc
    except ProcurementError as exc:
        console.print(f"[red]Error:[/] {exc}")
        raise typer.Exit(code=1) from exc

    _print_state(state)
    if state.status == RunStatus.NO_RESTOCK:
        console.print(
            Panel(
                f"SKU [cyan]{state.sku_id}[/] is within policy — "
                f"[green]no restock required[/].\n"
                f"Sourcing, PO draft, and approval were skipped.",
                title="NO_RESTOCK",
            )
        )
    elif state.status == RunStatus.WAITING_APPROVAL:
        console.print(
            f"\nPaused for approval. Next:\n"
            f"  [green]procurement-agent approve {state.run_id} --approver \"Ops Manager\"[/]"
        )


@app.command("resume")
def resume_cmd(run_id: str = typer.Argument(..., help="Run ID to resume from checkpoint")) -> None:
    """Resume a crashed/incomplete run without re-executing completed steps."""
    orch = _orch()
    try:
        state = orch.resume(run_id)
    except ProcurementError as exc:
        console.print(f"[red]Error:[/] {exc}")
        raise typer.Exit(code=1) from exc
    _print_state(state)
    summary = orch.recovery_summary(run_id)
    console.print(
        Panel(
            summary.proof
            + f"\nSkipped from checkpoint: {summary.skipped_from_checkpoint}"
            + f"\nDuplicate executions: {summary.duplicate_step_executions}"
            + f"\nDuplicate tokens on skipped steps: {summary.duplicate_tokens_on_resumed_steps}",
            title="Nasiko recovery summary",
        )
    )


@app.command("approve")
def approve_cmd(
    run_id: str = typer.Argument(...),
    approver: str = typer.Option(..., "--approver", help="Name of human approver"),
) -> None:
    """Approve a draft PO and continue to scoped credential execution."""
    orch = _orch()
    try:
        state = orch.approve(run_id, approver=approver)
    except (ProcurementError, CredentialScopeError) as exc:
        console.print(f"[red]Error:[/] {exc}")
        raise typer.Exit(code=1) from exc
    _print_state(state)
    if state.status == RunStatus.COMPLETED and state.receipt:
        console.print(
            f"[green]PO submitted.[/] Confirmation: {state.receipt.confirmation_id}"
        )


@app.command("reject")
def reject_cmd(
    run_id: str = typer.Argument(...),
    reason: str = typer.Option(..., "--reason", help="Rejection reason"),
    approver: str | None = typer.Option(
        None, "--approver", help="Optional name of the rejecting approver"
    ),
) -> None:
    """Reject a draft PO (no secret retrieval, no vendor call)."""
    orch = _orch()
    try:
        state = orch.reject(run_id, reason=reason, approver=approver)
    except ProcurementError as exc:
        console.print(f"[red]Error:[/] {exc}")
        raise typer.Exit(code=1) from exc
    _print_state(state)


@app.command("trace")
def trace_cmd(run_id: str = typer.Argument(...)) -> None:
    """Print the Nasiko trace for a run."""
    orch = _orch()
    spans = orch.get_trace(run_id)
    if not spans:
        console.print(f"[yellow]No spans found for {run_id}[/]")
        raise typer.Exit(code=1)

    table = Table(title=f"Nasiko trace — {run_id}")
    table.add_column("Step")
    table.add_column("Status")
    table.add_column("Attempt")
    table.add_column("Tokens")
    table.add_column("Latency ms")
    table.add_column("Message")
    for span in spans:
        style = {
            SpanStatus.COMPLETED: "green",
            SpanStatus.SKIPPED_FROM_CHECKPOINT: "cyan",
            SpanStatus.CRASHED: "red",
            SpanStatus.PAUSED: "yellow",
            SpanStatus.REJECTED: "magenta",
            SpanStatus.NO_RESTOCK: "blue",
        }.get(span.status, "")
        table.add_row(
            span.step_name,
            f"[{style}]{span.status.value}[/]" if style else span.status.value,
            str(span.attempt),
            str(span.tokens_used),
            f"{span.latency_ms:.1f}",
            span.message or "",
        )
    console.print(table)

    summary = orch.recovery_summary(run_id)
    console.print(
        Panel(
            json.dumps(summary.model_dump(mode="json"), indent=2),
            title="Recovery summary",
        )
    )


@app.command("demo-crash-recovery")
def demo_crash_recovery_cmd(
    sku: str | None = typer.Option(None, "--sku", help="SKU to use for the demo"),
    crash_after: str = typer.Option(
        "graph_sourcing", "--crash-after", help="Step to crash after"
    ),
    approver: str | None = typer.Option(None, "--approver"),
) -> None:
    """Run crash → resume → approve → execute and print Nasiko recovery proof."""
    from procurement_agent.config import get_settings

    settings = get_settings()
    sku_id = sku or settings.demo_sku
    who = approver or settings.demo_approver
    orch = _orch()

    console.print(
        Panel(
            f"SKU=[cyan]{sku_id}[/]  crash_after=[red]{crash_after}[/]  approver=[green]{who}[/]",
            title="Demo: durable crash recovery",
        )
    )

    state, summary = orch.demo_crash_recovery(
        sku_id, crash_after=crash_after, approver=who
    )
    _print_state(state)

    console.print("\n[bold]Nasiko before/after recovery summary[/]")
    console.print(f"  Completed before crash : {summary.completed_before_crash}")
    console.print(f"  Skipped from checkpoint: {summary.skipped_from_checkpoint}")
    console.print(f"  Executed after resume  : {summary.executed_after_resume}")
    console.print(f"  Duplicate step runs    : {summary.duplicate_step_executions}")
    console.print(f"  Tokens before crash    : {summary.tokens_before_crash}")
    console.print(f"  Tokens after resume    : {summary.tokens_after_resume}")
    console.print(
        f"  Duplicate tokens on skipped steps: {summary.duplicate_tokens_on_resumed_steps}"
    )
    console.print(Panel(summary.proof, title="Proof"))

    if (
        summary.duplicate_step_executions != 0
        or summary.duplicate_tokens_on_resumed_steps != 0
    ):
        console.print("[red]Recovery proof FAILED[/]")
        raise typer.Exit(code=1)

    console.print("[green]Recovery proof PASSED — zero re-execution of completed steps.[/]")


@app.command("serve-approvals")
def serve_approvals_cmd(
    host: str = typer.Option("127.0.0.1", "--host", help="Bind address"),
    port: int = typer.Option(8080, "--port", help="Bind port (0 = ephemeral)"),
    allow_insecure_dev: bool = typer.Option(
        False,
        "--allow-insecure-dev",
        help="Allow startup without APPROVAL_API_TOKEN (local demos only)",
    ),
) -> None:
    """Serve authenticated HTTP approval callbacks for Grok Bot / webhooks."""
    from procurement_agent.approval_server import (
        ApprovalServerConfigError,
        serve_approvals,
    )
    from procurement_agent.config import get_settings

    settings = get_settings()
    try:
        serve_approvals(
            host=host,
            port=port,
            orchestrator=_orch(),
            api_token=settings.approval_api_token,
            allow_insecure_dev=allow_insecure_dev,
        )
    except ApprovalServerConfigError as exc:
        console.print(f"[red]Error:[/] {exc}")
        raise typer.Exit(code=1) from exc


@app.callback()
def main() -> None:
    """Durable Procurement & Restock Agent."""


if __name__ == "__main__":
    app()
