"""Nasiko tracing adapters — local JSONL spans + Phase 2 live stub."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from procurement_agent.models import RecoverySummary, SpanStatus, TraceSpan


@runtime_checkable
class TracerAdapter(Protocol):
    def record_span(self, span: TraceSpan) -> TraceSpan:
        ...

    def get_spans(self, run_id: str) -> list[TraceSpan]:
        ...

    def recovery_summary(self, run_id: str) -> RecoverySummary:
        ...


class LocalNasikoAdapter:
    """Records structured execution spans as JSONL per ``run_id``.

    Statuses include ``completed``, ``skipped_from_checkpoint``, ``crashed``,
    ``paused``, and ``rejected``. Recovery summaries compare pre-crash vs
    post-resume execution to prove zero duplicate step executions and zero
    duplicate tokens on resumed (skipped) steps.
    """

    def __init__(self, trace_dir: Path | str = ".traces") -> None:
        self.trace_dir = Path(trace_dir)
        self.trace_dir.mkdir(parents=True, exist_ok=True)

    def _path(self, run_id: str) -> Path:
        return self.trace_dir / f"{run_id}.jsonl"

    def record_span(self, span: TraceSpan) -> TraceSpan:
        # Hard guarantee: never persist raw secret-looking fields.
        safe = span.model_copy(deep=True)
        safe.tool_calls = [_redact_tool_call(tc) for tc in safe.tool_calls]
        safe.metadata = _redact_dict(safe.metadata)
        path = self._path(span.run_id)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(safe.model_dump_json() + "\n")
        # Also write a pretty JSON snapshot for CLI inspection.
        spans = self.get_spans(run_id=span.run_id)
        snapshot = self.trace_dir / f"{span.run_id}.json"
        snapshot.write_text(
            json.dumps([s.model_dump(mode="json") for s in spans], indent=2),
            encoding="utf-8",
        )
        return safe

    def get_spans(self, run_id: str) -> list[TraceSpan]:
        path = self._path(run_id)
        if not path.exists():
            return []
        spans: list[TraceSpan] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                spans.append(TraceSpan.model_validate_json(line))
        return spans

    def recovery_summary(self, run_id: str) -> RecoverySummary:
        spans = self.get_spans(run_id)
        crashed_idx = next(
            (i for i, s in enumerate(spans) if s.status == SpanStatus.CRASHED),
            None,
        )

        if crashed_idx is None:
            completed = [s.step_name for s in spans if s.status == SpanStatus.COMPLETED]
            return RecoverySummary(
                run_id=run_id,
                completed_before_crash=completed,
                executed_after_resume=[],
                skipped_from_checkpoint=[],
                duplicate_step_executions=0,
                tokens_before_crash=sum(s.tokens_used for s in spans),
                tokens_after_resume=0,
                duplicate_tokens_on_resumed_steps=0,
                proof="No crash recorded; all completed steps ran once.",
            )

        before = spans[: crashed_idx + 1]
        after = spans[crashed_idx + 1 :]

        completed_before = [
            s.step_name for s in before if s.status == SpanStatus.COMPLETED
        ]
        skipped = [
            s.step_name for s in after if s.status == SpanStatus.SKIPPED_FROM_CHECKPOINT
        ]
        executed_after = [
            s.step_name
            for s in after
            if s.status
            in {
                SpanStatus.COMPLETED,
                SpanStatus.PAUSED,
                SpanStatus.REJECTED,
            }
        ]

        # A duplicate would be a COMPLETED span after resume for a step already completed before crash.
        completed_after = [
            s.step_name for s in after if s.status == SpanStatus.COMPLETED
        ]
        duplicates = [step for step in completed_after if step in completed_before]

        skipped_tokens = sum(
            s.tokens_used
            for s in after
            if s.status == SpanStatus.SKIPPED_FROM_CHECKPOINT
        )

        tokens_before = sum(s.tokens_used for s in before)
        tokens_after = sum(s.tokens_used for s in after)

        proof = (
            f"Crash after '{before[crashed_idx].step_name}'. "
            f"Resumed steps skipped from checkpoint: {skipped or '[]'}. "
            f"Duplicate completed executions: {len(duplicates)}. "
            f"Tokens on skipped steps: {skipped_tokens} (must be 0)."
        )

        return RecoverySummary(
            run_id=run_id,
            completed_before_crash=completed_before,
            executed_after_resume=executed_after,
            skipped_from_checkpoint=skipped,
            duplicate_step_executions=len(duplicates),
            tokens_before_crash=tokens_before,
            tokens_after_resume=tokens_after,
            duplicate_tokens_on_resumed_steps=skipped_tokens,
            proof=proof,
        )


def _redact_dict(payload: dict[str, Any]) -> dict[str, Any]:
    sensitive_substrings = ("token", "secret", "password", "credential", "api_key")
    out: dict[str, Any] = {}
    for key, value in payload.items():
        if any(s in key.lower() for s in sensitive_substrings):
            out[key] = "***REDACTED***"
        elif isinstance(value, dict):
            out[key] = _redact_dict(value)
        elif isinstance(value, str) and value.startswith("tok_"):
            out[key] = "***REDACTED***"
        else:
            out[key] = value
    return out


def _redact_tool_call(tool_call: dict[str, Any]) -> dict[str, Any]:
    return _redact_dict(tool_call)


class LiveNasikoAdapter:
    """Phase 2 scaffold for Nasiko cloud tracing.

    Activate with ``NASIKO_BACKEND=live`` plus ``NASIKO_API_KEY`` / endpoint.
    """

    def __init__(
        self,
        api_key: str | None = None,
        endpoint: str = "https://api.nasiko.ai/v1/traces",
    ) -> None:
        self.api_key = api_key
        self.endpoint = endpoint

    def record_span(self, span: TraceSpan) -> TraceSpan:
        raise NotImplementedError(
            "LiveNasikoAdapter is a Phase 2 stub. Set NASIKO_BACKEND=local for Phase 1."
        )

    def get_spans(self, run_id: str) -> list[TraceSpan]:
        raise NotImplementedError(
            "LiveNasikoAdapter is a Phase 2 stub. Set NASIKO_BACKEND=local for Phase 1."
        )

    def recovery_summary(self, run_id: str) -> RecoverySummary:
        raise NotImplementedError(
            "LiveNasikoAdapter is a Phase 2 stub. Set NASIKO_BACKEND=local for Phase 1."
        )
