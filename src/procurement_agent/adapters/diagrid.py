"""Diagrid durable workflow adapters — local checkpointing + Phase 2 live stub."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from procurement_agent.exceptions import WorkflowStateError
from procurement_agent.models import RunStatus, WorkflowState, utc_now


@runtime_checkable
class DurableWorkflowAdapter(Protocol):
    """Persists per-run workflow state and step checkpoints."""

    def create_run(self, run_id: str, sku_id: str, crash_after: str | None = None) -> WorkflowState:
        ...

    def get_run(self, run_id: str) -> WorkflowState:
        ...

    def save_run(self, state: WorkflowState) -> WorkflowState:
        ...

    def checkpoint_step(self, run_id: str, step_name: str, output: dict[str, Any] | None = None) -> WorkflowState:
        """Mark a step completed and persist its output (idempotent)."""
        ...

    def list_completed_steps(self, run_id: str) -> list[str]:
        ...

    def set_status(self, run_id: str, status: RunStatus, **updates: Any) -> WorkflowState:
        ...


class LocalDiagridAdapter:
    """SQLite-backed durable workflow state under a configurable state directory.

    Supports mid-run crash simulation (via orchestrator), resume from the last
    completed checkpoint without re-running finished steps, and human-in-the-loop
    WAITING_APPROVAL / approve / reject transitions.
    """

    def __init__(self, state_dir: Path | str = ".runs") -> None:
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self._db_path = self.state_dir / "workflows.sqlite3"
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS workflow_runs (
                    run_id TEXT PRIMARY KEY,
                    payload TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def create_run(
        self, run_id: str, sku_id: str, crash_after: str | None = None
    ) -> WorkflowState:
        if self._exists(run_id):
            raise WorkflowStateError(f"Run already exists: {run_id}")
        state = WorkflowState(
            run_id=run_id,
            sku_id=sku_id,
            status=RunStatus.PENDING,
            crash_after=crash_after,
        )
        return self.save_run(state)

    def get_run(self, run_id: str) -> WorkflowState:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload FROM workflow_runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
        if row is None:
            raise WorkflowStateError(f"Unknown run_id: {run_id}")
        return WorkflowState.model_validate_json(row["payload"])

    def save_run(self, state: WorkflowState) -> WorkflowState:
        state.mark_updated()
        payload = state.model_dump_json()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO workflow_runs (run_id, payload, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    payload = excluded.payload,
                    updated_at = excluded.updated_at
                """,
                (state.run_id, payload, state.updated_at.isoformat()),
            )
            conn.commit()
        # Also mirror a human-readable JSON snapshot for demo inspection.
        mirror = self.state_dir / f"{state.run_id}.json"
        mirror.write_text(json.dumps(state.model_dump(mode="json"), indent=2), encoding="utf-8")
        return state

    def checkpoint_step(
        self, run_id: str, step_name: str, output: dict[str, Any] | None = None
    ) -> WorkflowState:
        state = self.get_run(run_id)
        if step_name not in state.completed_steps:
            state.completed_steps.append(step_name)
        if output is not None:
            # Redact any accidental secret-like keys before persisting.
            state.step_outputs[step_name] = _redact_secrets(output)
        state.current_step = step_name
        return self.save_run(state)

    def list_completed_steps(self, run_id: str) -> list[str]:
        return list(self.get_run(run_id).completed_steps)

    def set_status(self, run_id: str, status: RunStatus, **updates: Any) -> WorkflowState:
        state = self.get_run(run_id)
        state.status = status
        for key, value in updates.items():
            if not hasattr(state, key):
                raise WorkflowStateError(f"Unknown state field: {key}")
            setattr(state, key, value)
        return self.save_run(state)

    def _exists(self, run_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM workflow_runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
        return row is not None


def _redact_secrets(payload: dict[str, Any]) -> dict[str, Any]:
    """Ensure raw secrets never land in durable checkpoints."""
    sensitive = {"api_token", "token", "secret", "password", "credential"}
    redacted: dict[str, Any] = {}
    for key, value in payload.items():
        if key.lower() in sensitive or "token" in key.lower() or "secret" in key.lower():
            redacted[key] = "***REDACTED***"
        elif isinstance(value, dict):
            redacted[key] = _redact_secrets(value)
        else:
            redacted[key] = value
    return redacted


class LiveDiagridAdapter:
    """Phase 2 scaffold for Diagrid Catalyst / Dapr Workflows.

    Wire ``DIAGRID_BACKEND=live`` with ``DIAGRID_API_KEY`` once Catalyst is
    provisioned. Local demos should keep ``DIAGRID_BACKEND=local``.
    """

    def __init__(self, api_key: str | None = None, app_id: str = "procurement-agent") -> None:
        self.api_key = api_key
        self.app_id = app_id

    def create_run(self, run_id: str, sku_id: str, crash_after: str | None = None) -> WorkflowState:
        raise NotImplementedError(
            "LiveDiagridAdapter is a Phase 2 stub. Set DIAGRID_BACKEND=local for Phase 1."
        )

    def get_run(self, run_id: str) -> WorkflowState:
        raise NotImplementedError(
            "LiveDiagridAdapter is a Phase 2 stub. Set DIAGRID_BACKEND=local for Phase 1."
        )

    def save_run(self, state: WorkflowState) -> WorkflowState:
        raise NotImplementedError(
            "LiveDiagridAdapter is a Phase 2 stub. Set DIAGRID_BACKEND=local for Phase 1."
        )

    def checkpoint_step(
        self, run_id: str, step_name: str, output: dict[str, Any] | None = None
    ) -> WorkflowState:
        raise NotImplementedError(
            "LiveDiagridAdapter is a Phase 2 stub. Set DIAGRID_BACKEND=local for Phase 1."
        )

    def list_completed_steps(self, run_id: str) -> list[str]:
        raise NotImplementedError(
            "LiveDiagridAdapter is a Phase 2 stub. Set DIAGRID_BACKEND=local for Phase 1."
        )

    def set_status(self, run_id: str, status: RunStatus, **updates: Any) -> WorkflowState:
        raise NotImplementedError(
            "LiveDiagridAdapter is a Phase 2 stub. Set DIAGRID_BACKEND=local for Phase 1."
        )
