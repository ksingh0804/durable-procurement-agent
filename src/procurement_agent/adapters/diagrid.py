"""Diagrid durable workflow adapters — local checkpointing + live HTTP/Dapr."""

from __future__ import annotations

import json
import sqlite3
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from procurement_agent.exceptions import AdapterConfigurationError, WorkflowStateError
from procurement_agent.models import RunStatus, WorkflowState


@runtime_checkable
class DurableWorkflowAdapter(Protocol):
    """Persists per-run workflow state and step checkpoints."""

    def create_run(self, run_id: str, sku_id: str, crash_after: str | None = None) -> WorkflowState:
        ...

    def get_run(self, run_id: str) -> WorkflowState:
        ...

    def save_run(self, state: WorkflowState) -> WorkflowState:
        ...

    def checkpoint_step(
        self, run_id: str, step_name: str, output: dict[str, Any] | None = None
    ) -> WorkflowState:
        """Mark a step completed and persist its output (idempotent)."""
        ...

    def list_completed_steps(self, run_id: str) -> list[str]:
        ...

    def set_status(self, run_id: str, status: RunStatus, **updates: Any) -> WorkflowState:
        ...

    def list_runs(self) -> list[WorkflowState]:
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

    def list_runs(self) -> list[WorkflowState]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT payload FROM workflow_runs ORDER BY updated_at DESC"
            ).fetchall()
        return [WorkflowState.model_validate_json(row["payload"]) for row in rows]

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
    """HTTP / Dapr-compatible durable state adapter for Diagrid Catalyst.

    Uses the Dapr state store REST API:

    - ``POST {base}/v1.0/state/{store}`` to persist workflow JSON
    - ``GET  {base}/v1.0/state/{store}/{key}`` to load it

    Required configuration (fail-closed at construction):

    - ``DIAGRID_API_URL`` or ``DAPR_HTTP_ENDPOINT``
    - ``DIAGRID_API_TOKEN`` (or legacy ``DIAGRID_API_KEY``)
    """

    KEY_PREFIX = "procurement-workflow"

    def __init__(
        self,
        *,
        api_url: str | None = None,
        api_token: str | None = None,
        api_key: str | None = None,
        app_id: str = "procurement-agent",
        state_store: str = "statestore",
        timeout_s: float = 15.0,
    ) -> None:
        base = (api_url or "").strip().rstrip("/")
        token = (api_token or api_key or "").strip()
        missing: list[str] = []
        if not base:
            missing.append("DIAGRID_API_URL (or DAPR_HTTP_ENDPOINT)")
        if not token:
            missing.append("DIAGRID_API_TOKEN (or DIAGRID_API_KEY)")
        if missing:
            raise AdapterConfigurationError(
                "Live Diagrid backend selected but required configuration is missing: "
                + ", ".join(missing)
                + ". Set DIAGRID_BACKEND=local for zero-config demos, or provide the "
                "live endpoint + token in the environment / .env file."
            )
        self.api_url = base
        self.api_token = token
        self.app_id = app_id
        self.state_store = state_store
        self.timeout_s = timeout_s
        self._index_key = f"{self.KEY_PREFIX}::index::{self.app_id}"

    def _state_key(self, run_id: str) -> str:
        return f"{self.KEY_PREFIX}::{self.app_id}::{run_id}"

    def _headers(self) -> dict[str, str]:
        return {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_token}",
            "dapr-api-token": self.api_token,
        }

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: Any | None = None,
        allow_404: bool = False,
    ) -> Any | None:
        url = f"{self.api_url}{path}"
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=self._headers(), method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                raw = resp.read()
                if not raw:
                    return None
                return json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if allow_404 and exc.code == 404:
                return None
            try:
                exc.read()
            except Exception:  # noqa: BLE001
                pass
            raise AdapterConfigurationError(
                f"Diagrid/Dapr state request failed ({method} {path}): "
                f"HTTP {exc.code}. Response body omitted to avoid secret leakage."
            ) from exc
        except urllib.error.URLError as exc:
            raise AdapterConfigurationError(
                f"Diagrid/Dapr state endpoint unreachable at {self.api_url}. "
                "Check DIAGRID_API_URL / DAPR_HTTP_ENDPOINT and network access."
            ) from exc

    def _load_index(self) -> list[str]:
        payload = self._request(
            "GET",
            f"/v1.0/state/{self.state_store}/{self._index_key}",
            allow_404=True,
        )
        if payload is None:
            return []
        if isinstance(payload, dict) and "run_ids" in payload:
            return list(payload["run_ids"])
        if isinstance(payload, list):
            return [str(x) for x in payload]
        return []

    def _save_index(self, run_ids: list[str]) -> None:
        # Keep newest first, unique.
        unique: list[str] = []
        for rid in run_ids:
            if rid not in unique:
                unique.append(rid)
        self._request(
            "POST",
            f"/v1.0/state/{self.state_store}",
            body=[{"key": self._index_key, "value": {"run_ids": unique}}],
        )

    def create_run(
        self, run_id: str, sku_id: str, crash_after: str | None = None
    ) -> WorkflowState:
        existing = self._request(
            "GET",
            f"/v1.0/state/{self.state_store}/{self._state_key(run_id)}",
            allow_404=True,
        )
        if existing is not None:
            raise WorkflowStateError(f"Run already exists: {run_id}")
        state = WorkflowState(
            run_id=run_id,
            sku_id=sku_id,
            status=RunStatus.PENDING,
            crash_after=crash_after,
        )
        return self.save_run(state)

    def get_run(self, run_id: str) -> WorkflowState:
        payload = self._request(
            "GET",
            f"/v1.0/state/{self.state_store}/{self._state_key(run_id)}",
            allow_404=True,
        )
        if payload is None:
            raise WorkflowStateError(f"Unknown run_id: {run_id}")
        return WorkflowState.model_validate(payload)

    def save_run(self, state: WorkflowState) -> WorkflowState:
        state.mark_updated()
        value = state.model_dump(mode="json")
        self._request(
            "POST",
            f"/v1.0/state/{self.state_store}",
            body=[{"key": self._state_key(state.run_id), "value": value}],
        )
        index = self._load_index()
        if state.run_id in index:
            index = [rid for rid in index if rid != state.run_id]
        index.insert(0, state.run_id)
        self._save_index(index)
        return state

    def checkpoint_step(
        self, run_id: str, step_name: str, output: dict[str, Any] | None = None
    ) -> WorkflowState:
        state = self.get_run(run_id)
        if step_name not in state.completed_steps:
            state.completed_steps.append(step_name)
        if output is not None:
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

    def list_runs(self) -> list[WorkflowState]:
        runs: list[WorkflowState] = []
        for run_id in self._load_index():
            try:
                runs.append(self.get_run(run_id))
            except WorkflowStateError:
                continue
        return runs
