"""Nasiko tracing adapters — local JSONL spans + live HTTP exporter."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from procurement_agent.exceptions import AdapterConfigurationError
from procurement_agent.models import RecoverySummary, SpanStatus, TraceSpan


@runtime_checkable
class TracerAdapter(Protocol):
    def record_span(self, span: TraceSpan) -> TraceSpan:
        ...

    def get_spans(self, run_id: str) -> list[TraceSpan]:
        ...

    def recovery_summary(self, run_id: str) -> RecoverySummary:
        ...


def compute_recovery_summary(run_id: str, spans: list[TraceSpan]) -> RecoverySummary:
    """Shared recovery-proof calculation used by local and live Nasiko adapters."""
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

    completed_before = [s.step_name for s in before if s.status == SpanStatus.COMPLETED]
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

    completed_after = [s.step_name for s in after if s.status == SpanStatus.COMPLETED]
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
        return compute_recovery_summary(run_id, self.get_spans(run_id))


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
    """HTTP exporter for Nasiko cloud tracing with local buffer fallback.

    Required configuration (fail-closed at construction):

    - ``NASIKO_API_URL`` (or ``NASIKO_ENDPOINT``)
    - ``NASIKO_API_KEY``

    Spans are POSTed to the remote collector and also buffered locally so
    ``get_spans`` / ``recovery_summary`` remain queryable without a round-trip.
    """

    def __init__(
        self,
        *,
        api_key: str | None = None,
        api_url: str | None = None,
        endpoint: str | None = None,
        buffer_dir: Path | str | None = None,
        timeout_s: float = 15.0,
    ) -> None:
        key = (api_key or "").strip()
        url = (api_url or endpoint or "").strip().rstrip("/")
        missing: list[str] = []
        if not url:
            missing.append("NASIKO_API_URL (or NASIKO_ENDPOINT)")
        if not key:
            missing.append("NASIKO_API_KEY")
        if missing:
            raise AdapterConfigurationError(
                "Live Nasiko backend selected but required configuration is missing: "
                + ", ".join(missing)
                + ". Set NASIKO_BACKEND=local for zero-config demos, or provide the "
                "live API URL + key in the environment / .env file."
            )
        self.api_key = key
        self.endpoint = url
        self.timeout_s = timeout_s
        self._buffer = LocalNasikoAdapter(
            trace_dir=Path(buffer_dir) if buffer_dir else Path(".traces") / "nasiko-live"
        )

    def _headers(self) -> dict[str, str]:
        return {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
            "X-API-Key": self.api_key,
        }

    def _post(self, payload: dict[str, Any]) -> None:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            self.endpoint,
            data=data,
            headers=self._headers(),
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                resp.read()
        except urllib.error.HTTPError as exc:
            try:
                exc.read()
            except Exception:  # noqa: BLE001
                pass
            raise AdapterConfigurationError(
                f"Nasiko trace export failed: HTTP {exc.code}. "
                "Response body omitted to avoid secret leakage."
            ) from exc
        except urllib.error.URLError as exc:
            raise AdapterConfigurationError(
                f"Nasiko endpoint unreachable at {self.endpoint}. "
                "Check NASIKO_API_URL and network access."
            ) from exc

    def record_span(self, span: TraceSpan) -> TraceSpan:
        safe = span.model_copy(deep=True)
        safe.tool_calls = [_redact_tool_call(tc) for tc in safe.tool_calls]
        safe.metadata = _redact_dict(safe.metadata)
        # Always buffer locally first so recovery queries work offline.
        self._buffer.record_span(safe)
        self._post(
            {
                "type": "trace_span",
                "span": safe.model_dump(mode="json"),
                "recovery_proof": None,
            }
        )
        return safe

    def get_spans(self, run_id: str) -> list[TraceSpan]:
        return self._buffer.get_spans(run_id)

    def recovery_summary(self, run_id: str) -> RecoverySummary:
        summary = compute_recovery_summary(run_id, self.get_spans(run_id))
        # Best-effort export of recovery proof (buffer already has the spans).
        try:
            self._post(
                {
                    "type": "recovery_summary",
                    "run_id": run_id,
                    "recovery_proof": summary.model_dump(mode="json"),
                }
            )
        except AdapterConfigurationError:
            # Query path should still succeed from local buffer.
            pass
        return summary
