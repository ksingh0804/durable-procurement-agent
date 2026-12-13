"""Durable procurement workflow orchestrator with crash/resume and HITL."""

from __future__ import annotations

import time
from typing import Any
from uuid import uuid4

from procurement_agent.adapters.notifications import build_notification_event
from procurement_agent.exceptions import (
    ApprovalRequiredError,
    SimulatedCrashError,
    WorkflowStateError,
)
from procurement_agent.factory import AppServices, build_services
from procurement_agent.models import (
    CRASHABLE_STEPS,
    WORKFLOW_STEPS,
    DecisionRecord,
    RecoverySummary,
    RunStatus,
    SpanStatus,
    TraceSpan,
    WorkflowState,
    WorkflowStep,
    utc_now,
)


class ProcurementOrchestrator:
    """Runs the 5-step durable workflow with checkpointing and scoped secrets."""

    def __init__(self, services: AppServices | None = None) -> None:
        self.svc = services or build_services()

    # ------------------------------------------------------------------ run
    def start(
        self,
        sku_id: str,
        *,
        run_id: str | None = None,
        crash_after: str | None = None,
    ) -> WorkflowState:
        rid = run_id or f"run-{uuid4().hex[:12]}"
        if crash_after:
            self._validate_step_name(crash_after)
        state = self.svc.workflow.create_run(rid, sku_id, crash_after=crash_after)
        return self._advance(state, emit_checkpoint_skips=False)

    def resume(self, run_id: str) -> WorkflowState:
        state = self.svc.workflow.get_run(run_id)
        if state.status in {RunStatus.COMPLETED, RunStatus.NO_RESTOCK}:
            # Terminal states are idempotent on resume.
            return state
        if state.status == RunStatus.REJECTED:
            raise WorkflowStateError(f"Run {run_id} was rejected and cannot be resumed.")
        if state.status == RunStatus.WAITING_APPROVAL:
            raise WorkflowStateError(
                f"Run {run_id} is waiting for approval. "
                f"Use: procurement-agent approve {run_id} --approver \"...\""
            )
        if state.status not in {
            RunStatus.CRASHED,
            RunStatus.RUNNING,
            RunStatus.APPROVED,
            RunStatus.PENDING,
        }:
            raise WorkflowStateError(
                f"Cannot resume run {run_id} in status {state.status.value}"
            )
        # Clear crash_after so resume does not re-crash.
        if state.status == RunStatus.CRASHED:
            state.crash_after = None
            state.error = None
            state.status = RunStatus.RUNNING
            state = self.svc.workflow.save_run(state)
        return self._advance(state, emit_checkpoint_skips=True)

    def approve(self, run_id: str, approver: str) -> WorkflowState:
        state = self.svc.workflow.get_run(run_id)
        if state.status == RunStatus.NO_RESTOCK:
            raise WorkflowStateError(
                f"Run {run_id} ended as NO_RESTOCK — nothing to approve "
                f"(SKU {state.sku_id} did not need restocking)."
            )
        if state.status != RunStatus.WAITING_APPROVAL:
            raise WorkflowStateError(
                f"Run {run_id} is not waiting for approval (status={state.status.value})."
            )
        if state.draft is None:
            raise WorkflowStateError(f"Run {run_id} has no draft to approve.")

        draft = state.draft.model_copy(
            update={
                "approved": True,
                "approver": approver,
                "approved_at": utc_now(),
            }
        )
        state.draft = draft
        state.approver = approver
        state.status = RunStatus.APPROVED
        # Mark await_approval completed if not already.
        if WorkflowStep.AWAIT_APPROVAL.value not in state.completed_steps:
            state.completed_steps.append(WorkflowStep.AWAIT_APPROVAL.value)
        state.step_outputs[WorkflowStep.AWAIT_APPROVAL.value] = {
            "approver": approver,
            "approved": True,
        }
        state = self.svc.workflow.save_run(state)

        self.svc.tracer.record_span(
            TraceSpan(
                run_id=run_id,
                step_name=WorkflowStep.AWAIT_APPROVAL.value,
                status=SpanStatus.COMPLETED,
                message=f"Approved by {approver}",
                tokens_used=0,
                tool_calls=[{"tool": "human.approve", "args": {"approver": approver}}],
            )
        )
        return self._advance(state, emit_checkpoint_skips=False)

    def reject(
        self, run_id: str, reason: str, *, approver: str | None = None
    ) -> WorkflowState:
        state = self.svc.workflow.get_run(run_id)
        if state.status == RunStatus.NO_RESTOCK:
            raise WorkflowStateError(
                f"Run {run_id} ended as NO_RESTOCK — nothing to reject "
                f"(SKU {state.sku_id} did not need restocking)."
            )
        if state.status not in {RunStatus.WAITING_APPROVAL, RunStatus.RUNNING}:
            raise WorkflowStateError(
                f"Run {run_id} cannot be rejected in status {state.status.value}."
            )
        state.status = RunStatus.REJECTED
        state.rejection_reason = reason
        if approver:
            state.approver = approver
        state = self.svc.workflow.save_run(state)
        self.svc.tracer.record_span(
            TraceSpan(
                run_id=run_id,
                step_name=WorkflowStep.AWAIT_APPROVAL.value,
                status=SpanStatus.REJECTED,
                message=reason,
                tokens_used=0,
                tool_calls=[
                    {
                        "tool": "human.reject",
                        "args": {
                            "reason": reason,
                            **({"approver": approver} if approver else {}),
                        },
                    }
                ],
            )
        )
        self._emit_notification(state, RunStatus.REJECTED)
        return state

    def get_state(self, run_id: str) -> WorkflowState:
        return self.svc.workflow.get_run(run_id)

    def get_trace(self, run_id: str) -> list[TraceSpan]:
        return self.svc.tracer.get_spans(run_id)

    def recovery_summary(self, run_id: str) -> RecoverySummary:
        return self.svc.tracer.recovery_summary(run_id)

    # -------------------------------------------------------------- advance
    def _advance(
        self, state: WorkflowState, *, emit_checkpoint_skips: bool = False
    ) -> WorkflowState:
        state.status = RunStatus.RUNNING if state.status != RunStatus.APPROVED else state.status
        state = self.svc.workflow.save_run(state)

        for step in WORKFLOW_STEPS:
            step_name = step.value
            if step_name in state.completed_steps:
                # On resume, emit skipped_from_checkpoint with ZERO tokens.
                if emit_checkpoint_skips:
                    self.svc.tracer.record_span(
                        TraceSpan(
                            run_id=state.run_id,
                            step_name=step_name,
                            attempt=2,
                            status=SpanStatus.SKIPPED_FROM_CHECKPOINT,
                            tokens_used=0,
                            latency_ms=0.0,
                            message="Skipped — already checkpointed",
                            tool_calls=[],
                        )
                    )
                continue

            # await_approval is a pause point unless already APPROVED.
            if step == WorkflowStep.AWAIT_APPROVAL:
                if state.status == RunStatus.APPROVED and state.draft and state.draft.approved:
                    # Approval already applied (approve() path); treat as done.
                    state = self.svc.workflow.checkpoint_step(
                        state.run_id,
                        step_name,
                        {"approver": state.approver, "approved": True},
                    )
                    continue
                return self._pause_for_approval(state)

            if step == WorkflowStep.EXECUTE_PO:
                if not (state.draft and state.draft.approved):
                    raise ApprovalRequiredError(
                        f"Cannot execute PO for run {state.run_id} before approval."
                    )

            state = self._execute_step(state, step)

            # Crash simulation AFTER checkpoint so completed work is durable.
            if state.crash_after == step_name:
                state.status = RunStatus.CRASHED
                state.error = f"Simulated crash after {step_name}"
                state = self.svc.workflow.save_run(state)
                self.svc.tracer.record_span(
                    TraceSpan(
                        run_id=state.run_id,
                        step_name=step_name,
                        status=SpanStatus.CRASHED,
                        message=state.error,
                        tokens_used=0,
                    )
                )
                raise SimulatedCrashError(step=step_name, run_id=state.run_id)

            # Healthy-stock short-circuit: no sourcing, PO, or approval pause.
            if (
                step == WorkflowStep.DETECT_LOW_STOCK
                and state.assessment is not None
                and (
                    not state.assessment.needs_restock
                    or state.assessment.recommended_qty <= 0
                )
            ):
                return self._finalize_no_restock(state)

        state.status = RunStatus.COMPLETED
        state = self.svc.workflow.save_run(state)
        self._emit_notification(state, RunStatus.COMPLETED)
        return state

    def _finalize_no_restock(self, state: WorkflowState) -> WorkflowState:
        assessment = state.assessment
        reason = assessment.trigger_reason if assessment else "within_policy"
        output = {
            "terminal_status": RunStatus.NO_RESTOCK.value,
            "sku_id": state.sku_id,
            "needs_restock": False,
            "recommended_qty": assessment.recommended_qty if assessment else 0,
            "trigger_reason": reason,
            "message": f"SKU {state.sku_id} does not need restocking ({reason}).",
        }
        state.status = RunStatus.NO_RESTOCK
        state.current_step = WorkflowStep.DETECT_LOW_STOCK.value
        state.step_outputs["no_restock"] = output
        state = self.svc.workflow.save_run(state)
        self.svc.tracer.record_span(
            TraceSpan(
                run_id=state.run_id,
                step_name="no_restock",
                status=SpanStatus.NO_RESTOCK,
                message=output["message"],
                tokens_used=0,
                tool_calls=[],
                metadata=output,
            )
        )
        return state

    def _pause_for_approval(self, state: WorkflowState) -> WorkflowState:
        state.status = RunStatus.WAITING_APPROVAL
        state.current_step = WorkflowStep.AWAIT_APPROVAL.value
        state = self.svc.workflow.save_run(state)
        self.svc.tracer.record_span(
            TraceSpan(
                run_id=state.run_id,
                step_name=WorkflowStep.AWAIT_APPROVAL.value,
                status=SpanStatus.PAUSED,
                message="Waiting for human approval",
                tokens_used=0,
            )
        )
        self._emit_notification(state, RunStatus.WAITING_APPROVAL)
        return state

    def _emit_notification(self, state: WorkflowState, status: RunStatus) -> None:
        """Best-effort alert delivery — never abort the durable workflow."""
        try:
            backend = getattr(self.svc.settings, "notification_backend", "local")
            event = build_notification_event(
                state,
                status=status,
                delivery_backend=(backend or "local").strip().lower() or "local",
            )
            self.svc.notifications.notify(event)
        except Exception:  # noqa: BLE001 — alerts must not break HITL / execution
            pass

    def _execute_step(self, state: WorkflowState, step: WorkflowStep) -> WorkflowState:
        started = time.perf_counter()
        tokens = 0
        tool_calls: list[dict[str, Any]] = []
        output: dict[str, Any] = {}

        if step == WorkflowStep.DETECT_LOW_STOCK:
            assessment, tokens, tool_calls = self.svc.crew.run_inventory(
                self.svc.graph, state.sku_id
            )
            state.assessment = assessment
            output = assessment.model_dump(mode="json")

        elif step == WorkflowStep.GRAPH_SOURCING:
            if state.assessment is None:
                raise WorkflowStateError("Missing assessment before sourcing")
            sourcing, tokens, tool_calls = self.svc.crew.run_sourcing(
                self.svc.graph,
                state.sku_id,
                state.assessment.recommended_qty,
            )
            state.sourcing = sourcing
            output = sourcing.model_dump(mode="json")

        elif step == WorkflowStep.DRAFT_PO:
            if state.assessment is None or state.sourcing is None:
                raise WorkflowStateError("Missing assessment/sourcing before draft")
            draft, tokens, tool_calls = self.svc.crew.run_draft(
                self.svc.graph, state.run_id, state.assessment, state.sourcing
            )
            state.draft = draft
            output = draft.model_dump(mode="json")

        elif step == WorkflowStep.EXECUTE_PO:
            assert state.draft is not None
            # Scoped credential retrieval — only here, only with approved PO.
            token = self.svc.secrets.get_vendor_token(
                state.draft.supplier_id,
                scope="execute_po",
                approved_po=state.draft,
            )
            receipt = self.svc.vendor.submit_po(state.draft, api_token=token)
            state.receipt = receipt
            # Persist decision to graph (never include raw token).
            decision = DecisionRecord(
                id=f"DEC-{state.run_id[-8:].upper()}",
                sku_id=state.draft.sku_id,
                supplier_id=state.draft.supplier_id,
                relationship_id=state.draft.relationship_id,
                quantity=state.draft.quantity,
                unit_cost=state.draft.unit_cost,
                rationale=state.draft.rationale,
                approver=state.draft.approver,
                status="executed",
                citations=state.draft.citations,
                run_id=state.run_id,
            )
            self.svc.graph.persist_decision(decision)
            tool_calls = [
                {
                    "tool": "onepassword.get_vendor_token",
                    "args": {
                        "supplier_id": state.draft.supplier_id,
                        "scope": "execute_po",
                        "api_token": self.svc.secrets.redact(token),
                    },
                },
                {
                    "tool": "vendor.submit_po",
                    "args": {
                        "po_id": state.draft.po_id,
                        "confirmation_id": receipt.confirmation_id,
                    },
                },
            ]
            output = {
                "receipt": receipt.model_dump(mode="json"),
                "decision_id": decision.id,
                "api_token": self.svc.secrets.redact(token),
            }
            # Drop any reference to raw token from locals for safety.
            del token

        else:
            raise WorkflowStateError(f"Unhandled step: {step}")

        latency_ms = (time.perf_counter() - started) * 1000.0
        state = self.svc.workflow.save_run(state)
        state = self.svc.workflow.checkpoint_step(state.run_id, step.value, output)
        # Refresh state after checkpoint.
        state = self.svc.workflow.get_run(state.run_id)

        self.svc.tracer.record_span(
            TraceSpan(
                run_id=state.run_id,
                step_name=step.value,
                status=SpanStatus.COMPLETED,
                tool_calls=tool_calls,
                latency_ms=round(latency_ms, 2),
                tokens_used=tokens,
                message=f"Completed {step.value}",
            )
        )
        return state

    @staticmethod
    def _validate_step_name(step: str) -> None:
        crashable = {s.value for s in CRASHABLE_STEPS}
        all_steps = {s.value for s in WorkflowStep}
        if step in crashable:
            return
        if step == WorkflowStep.AWAIT_APPROVAL.value or step in all_steps:
            raise WorkflowStateError(
                f"Invalid crash_after step {step!r}: await_approval is a human pause "
                f"point and cannot be used with --crash-after. "
                f"Crashable steps: {sorted(crashable)}"
            )
        raise WorkflowStateError(
            f"Invalid crash_after step {step!r}. Crashable steps: {sorted(crashable)}"
        )

    # --------------------------------------------------------------- demo
    def demo_crash_recovery(
        self,
        sku_id: str,
        *,
        crash_after: str = WorkflowStep.GRAPH_SOURCING.value,
        approver: str = "Ops Manager",
    ) -> tuple[WorkflowState, RecoverySummary]:
        """End-to-end: crash → resume → approve → execute; return recovery proof."""
        rid = f"demo-{uuid4().hex[:10]}"
        try:
            self.start(sku_id, run_id=rid, crash_after=crash_after)
        except SimulatedCrashError:
            pass

        state = self.resume(rid)
        if state.status != RunStatus.WAITING_APPROVAL:
            raise WorkflowStateError(
                f"Expected WAITING_APPROVAL after resume, got {state.status}"
            )
        state = self.approve(rid, approver=approver)
        summary = self.recovery_summary(rid)
        return state, summary
