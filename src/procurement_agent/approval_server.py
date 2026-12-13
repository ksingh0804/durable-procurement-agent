"""Authenticated HTTP approval callback server (stdlib only).

Endpoints (all require ``Authorization: Bearer <APPROVAL_API_TOKEN>`` unless
``--allow-insecure-dev`` is passed for local demos):

- ``GET  /approvals/pending``
- ``POST /approvals/{run_id}/approve``  body: ``{"approver": "<name>"}``
- ``POST /approvals/{run_id}/reject``   body: ``{"reason": "<reason>", "approver": "<optional>"}``

Designed for ephemeral-port unit tests (``port=0``) via :func:`create_approval_server`.
"""

from __future__ import annotations

import hmac
import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlparse

from procurement_agent.exceptions import WorkflowStateError
from procurement_agent.models import RunStatus, WorkflowState
from procurement_agent.orchestrator import ProcurementOrchestrator
from procurement_agent.ui.helpers import format_run_summary

_APPROVE_RE = re.compile(r"^/approvals/([^/]+)/approve/?$")
_REJECT_RE = re.compile(r"^/approvals/([^/]+)/reject/?$")


class ApprovalAuthError(Exception):
    """Missing or invalid bearer token."""


class ApprovalServerConfigError(Exception):
    """Server refused to start due to missing auth configuration."""


def _json_bytes(payload: dict[str, Any], *, status: int = 200) -> tuple[int, bytes, str]:
    body = json.dumps(payload, indent=None, separators=(",", ":")).encode("utf-8")
    return status, body, "application/json; charset=utf-8"


def public_run_result(state: WorkflowState) -> dict[str, Any]:
    """Secret-free run snapshot suitable for HTTP responses."""
    return format_run_summary(state)


def pending_run_payload(state: WorkflowState) -> dict[str, Any]:
    """Pending-approval list entry (no secrets)."""
    draft = state.draft
    return {
        "run_id": state.run_id,
        "sku_id": state.sku_id,
        "status": state.status.value,
        "created_at": state.created_at.isoformat(),
        "updated_at": state.updated_at.isoformat(),
        "po_id": draft.po_id if draft else None,
        "supplier_id": draft.supplier_id if draft else None,
        "supplier_name": draft.supplier_name if draft else None,
        "quantity": draft.quantity if draft else None,
        "unit_cost": draft.unit_cost if draft else None,
        "total_cost": draft.total_cost if draft else None,
        "citations": list(draft.citations) if draft else [],
        "rationale": draft.rationale if draft else None,
        "draft_summary": (
            {
                "po_id": draft.po_id,
                "supplier": f"{draft.supplier_name} ({draft.supplier_id})",
                "quantity": draft.quantity,
                "total_cost": draft.total_cost,
                "lead_time_days": draft.lead_time_days,
            }
            if draft
            else None
        ),
    }


def extract_bearer_token(authorization: str | None) -> str | None:
    if not authorization:
        return None
    parts = authorization.strip().split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip()
    return token or None


def check_bearer_auth(
    authorization: str | None,
    *,
    expected_token: str | None,
    allow_insecure_dev: bool,
) -> None:
    """Raise :class:`ApprovalAuthError` when auth fails (fail-closed)."""
    if allow_insecure_dev and not expected_token:
        return
    if not expected_token:
        raise ApprovalAuthError("Approval API token is not configured")
    presented = extract_bearer_token(authorization)
    if presented is None:
        raise ApprovalAuthError("Missing or malformed Authorization Bearer token")
    if not hmac.compare_digest(presented, expected_token):
        raise ApprovalAuthError("Invalid bearer token")


def parse_json_body(raw: bytes) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("Malformed JSON body") from exc
    if not isinstance(data, dict):
        raise ValueError("JSON body must be an object")
    return data


class ApprovalRequestHandler(BaseHTTPRequestHandler):
    """HTTP handler — ``server`` is an :class:`ApprovalHTTPServer`."""

    server: ApprovalHTTPServer  # type: ignore[assignment]

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A003
        # Keep test / demo output quiet; never log Authorization headers.
        return

    def _read_body(self) -> bytes:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return b""
        return self.rfile.read(length)

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        code, body, ctype = _json_bytes(payload, status=status)
        self._send(code, body, ctype)

    def _require_auth(self) -> bool:
        try:
            check_bearer_auth(
                self.headers.get("Authorization"),
                expected_token=self.server.api_token,
                allow_insecure_dev=self.server.allow_insecure_dev,
            )
            return True
        except ApprovalAuthError as exc:
            self._send_json(401, {"error": "unauthorized", "detail": str(exc)})
            return False

    def do_GET(self) -> None:  # noqa: N802
        if not self._require_auth():
            return
        path = urlparse(self.path).path.rstrip("/") or "/"
        if path == "/approvals/pending":
            self._handle_pending()
            return
        if path in {"/health", "/healthz"}:
            self._send_json(200, {"ok": True, "service": "procurement-approvals"})
            return
        self._send_json(404, {"error": "not_found", "detail": f"Unknown path: {path}"})

    def do_POST(self) -> None:  # noqa: N802
        if not self._require_auth():
            return
        path = urlparse(self.path).path
        approve_match = _APPROVE_RE.match(path)
        if approve_match:
            self._handle_approve(approve_match.group(1))
            return
        reject_match = _REJECT_RE.match(path)
        if reject_match:
            self._handle_reject(reject_match.group(1))
            return
        self._send_json(404, {"error": "not_found", "detail": f"Unknown path: {path}"})

    def _handle_pending(self) -> None:
        orch = self.server.orchestrator
        workflow = orch.svc.workflow
        if not hasattr(workflow, "list_runs"):
            self._send_json(200, {"pending": []})
            return
        pending = [
            pending_run_payload(run)
            for run in workflow.list_runs()
            if run.status == RunStatus.WAITING_APPROVAL
        ]
        self._send_json(200, {"pending": pending, "count": len(pending)})

    def _load_run(self, run_id: str) -> WorkflowState | None:
        try:
            return self.server.orchestrator.get_state(run_id)
        except WorkflowStateError:
            return None

    def _handle_approve(self, run_id: str) -> None:
        try:
            body = parse_json_body(self._read_body())
        except ValueError as exc:
            self._send_json(400, {"error": "bad_request", "detail": str(exc)})
            return

        approver = body.get("approver")
        if not isinstance(approver, str) or not approver.strip():
            self._send_json(
                400,
                {
                    "error": "bad_request",
                    "detail": "Field 'approver' is required and must be a non-empty string",
                },
            )
            return

        state = self._load_run(run_id)
        if state is None:
            self._send_json(404, {"error": "not_found", "detail": f"Unknown run_id: {run_id}"})
            return
        if state.status != RunStatus.WAITING_APPROVAL:
            self._send_json(
                409,
                {
                    "error": "conflict",
                    "detail": (
                        f"Run {run_id} is not waiting for approval "
                        f"(status={state.status.value})"
                    ),
                    "status": state.status.value,
                },
            )
            return

        try:
            updated = self.server.orchestrator.approve(run_id, approver=approver.strip())
        except WorkflowStateError as exc:
            # Race: status changed between check and approve.
            detail = str(exc)
            code = (
                409
                if "not waiting" in detail.lower() or "NO_RESTOCK" in detail
                else 400
            )
            error = "conflict" if code == 409 else "bad_request"
            self._send_json(code, {"error": error, "detail": detail})
            return

        self._send_json(
            200,
            {
                "ok": True,
                "action": "approve",
                "run_id": run_id,
                "status": updated.status.value,
                "result": public_run_result(updated),
            },
        )

    def _handle_reject(self, run_id: str) -> None:
        try:
            body = parse_json_body(self._read_body())
        except ValueError as exc:
            self._send_json(400, {"error": "bad_request", "detail": str(exc)})
            return

        reason = body.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            self._send_json(
                400,
                {
                    "error": "bad_request",
                    "detail": "Field 'reason' is required and must be a non-empty string",
                },
            )
            return

        approver_raw = body.get("approver")
        approver: str | None
        if approver_raw is None or approver_raw == "":
            approver = None
        elif isinstance(approver_raw, str):
            approver = approver_raw.strip() or None
        else:
            self._send_json(
                400,
                {
                    "error": "bad_request",
                    "detail": "Field 'approver' must be a string when provided",
                },
            )
            return

        state = self._load_run(run_id)
        if state is None:
            self._send_json(404, {"error": "not_found", "detail": f"Unknown run_id: {run_id}"})
            return
        if state.status != RunStatus.WAITING_APPROVAL:
            self._send_json(
                409,
                {
                    "error": "conflict",
                    "detail": (
                        f"Run {run_id} is not waiting for approval "
                        f"(status={state.status.value})"
                    ),
                    "status": state.status.value,
                },
            )
            return

        try:
            updated = self.server.orchestrator.reject(
                run_id, reason=reason.strip(), approver=approver
            )
        except WorkflowStateError as exc:
            detail = str(exc)
            code = (
                409
                if "cannot be rejected" in detail.lower() or "NO_RESTOCK" in detail
                else 400
            )
            error = "conflict" if code == 409 else "bad_request"
            self._send_json(code, {"error": error, "detail": detail})
            return

        self._send_json(
            200,
            {
                "ok": True,
                "action": "reject",
                "run_id": run_id,
                "status": updated.status.value,
                "result": public_run_result(updated),
            },
        )


class ApprovalHTTPServer(ThreadingHTTPServer):
    """Threading HTTP server holding orchestrator + auth config."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        *,
        orchestrator: ProcurementOrchestrator,
        api_token: str | None,
        allow_insecure_dev: bool = False,
    ) -> None:
        self.orchestrator = orchestrator
        self.api_token = api_token
        self.allow_insecure_dev = allow_insecure_dev
        super().__init__(server_address, ApprovalRequestHandler)


def create_approval_server(
    *,
    host: str = "127.0.0.1",
    port: int = 8080,
    orchestrator: ProcurementOrchestrator | None = None,
    api_token: str | None = None,
    allow_insecure_dev: bool = False,
) -> ApprovalHTTPServer:
    """Create (but do not serve forever) an approval server.

    Pass ``port=0`` to bind an ephemeral localhost port for tests.
    Raises :class:`ApprovalServerConfigError` when the API token is unset and
    ``allow_insecure_dev`` is False (fail-closed).
    """
    token = (api_token or "").strip() or None
    if token is None and not allow_insecure_dev:
        raise ApprovalServerConfigError(
            "APPROVAL_API_TOKEN is required to start the approval server. "
            "Set APPROVAL_API_TOKEN in the environment, or pass "
            "--allow-insecure-dev for local demos only."
        )
    orch = orchestrator or ProcurementOrchestrator()
    return ApprovalHTTPServer(
        (host, port),
        orchestrator=orch,
        api_token=token,
        allow_insecure_dev=allow_insecure_dev,
    )


def serve_approvals(
    *,
    host: str = "127.0.0.1",
    port: int = 8080,
    orchestrator: ProcurementOrchestrator | None = None,
    api_token: str | None = None,
    allow_insecure_dev: bool = False,
) -> None:
    """Bind and serve approval callbacks until interrupted."""
    server = create_approval_server(
        host=host,
        port=port,
        orchestrator=orchestrator,
        api_token=api_token,
        allow_insecure_dev=allow_insecure_dev,
    )
    bound_host, bound_port = server.server_address[:2]
    print(
        f"Approval server listening on http://{bound_host}:{bound_port} "
        f"(auth={'insecure-dev' if allow_insecure_dev and not api_token else 'bearer'})"
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down approval server…")
    finally:
        server.server_close()
