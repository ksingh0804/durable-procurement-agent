"""HTTP approval callback server — auth, pending list, approve/reject, error codes."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from typing import Any

import pytest

from procurement_agent.approval_server import (
    ApprovalServerConfigError,
    create_approval_server,
)
from procurement_agent.models import RunStatus
from procurement_agent.orchestrator import ProcurementOrchestrator
from procurement_agent.ui.helpers import find_secret_like_values


def _json_request(
    method: str,
    url: str,
    *,
    token: str | None = None,
    body: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    data = None if body is None else json.dumps(body).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            raw = resp.read().decode("utf-8")
            payload = json.loads(raw) if raw else {}
            return resp.status, payload
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        payload = json.loads(raw) if raw else {}
        return exc.code, payload


@pytest.fixture
def approval_server(orch: ProcurementOrchestrator):
    token = "test-approval-token-abc123"
    server = create_approval_server(
        host="127.0.0.1",
        port=0,
        orchestrator=orch,
        api_token=token,
        allow_insecure_dev=False,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    base = f"http://{host}:{port}"
    try:
        yield {"base": base, "token": token, "orch": orch, "server": server}
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_fail_closed_startup_without_token(orch: ProcurementOrchestrator) -> None:
    with pytest.raises(ApprovalServerConfigError, match="APPROVAL_API_TOKEN"):
        create_approval_server(
            host="127.0.0.1",
            port=0,
            orchestrator=orch,
            api_token=None,
            allow_insecure_dev=False,
        )


def test_allow_insecure_dev_startup_without_token(orch: ProcurementOrchestrator) -> None:
    server = create_approval_server(
        host="127.0.0.1",
        port=0,
        orchestrator=orch,
        api_token=None,
        allow_insecure_dev=True,
    )
    try:
        assert server.server_address[1] > 0
    finally:
        server.server_close()


def test_401_missing_and_wrong_bearer(approval_server: dict[str, Any]) -> None:
    base = approval_server["base"]
    status, payload = _json_request("GET", f"{base}/approvals/pending")
    assert status == 401
    assert payload["error"] == "unauthorized"

    status, payload = _json_request(
        "GET", f"{base}/approvals/pending", token="wrong-token"
    )
    assert status == 401
    assert payload["error"] == "unauthorized"


def test_pending_approve_reject_flow(approval_server: dict[str, Any]) -> None:
    base = approval_server["base"]
    token = approval_server["token"]
    orch: ProcurementOrchestrator = approval_server["orch"]

    waiting = orch.start("SKU-WIDGET-100", run_id="run-api-approve")
    assert waiting.status == RunStatus.WAITING_APPROVAL

    status, payload = _json_request("GET", f"{base}/approvals/pending", token=token)
    assert status == 200
    assert payload["count"] >= 1
    ids = {p["run_id"] for p in payload["pending"]}
    assert "run-api-approve" in ids
    entry = next(p for p in payload["pending"] if p["run_id"] == "run-api-approve")
    assert entry["sku_id"] == "SKU-WIDGET-100"
    assert entry["total_cost"] is not None
    assert entry["citations"]
    assert entry["draft_summary"] is not None
    assert find_secret_like_values(payload) == []

    status, payload = _json_request(
        "POST",
        f"{base}/approvals/run-api-approve/approve",
        token=token,
        body={"approver": "Ops Manager"},
    )
    assert status == 200
    assert payload["ok"] is True
    assert payload["status"] == RunStatus.COMPLETED.value
    assert payload["result"]["receipt"] is not None
    assert find_secret_like_values(payload) == []

    state = orch.get_state("run-api-approve")
    assert state.status == RunStatus.COMPLETED
    assert state.receipt is not None
    assert "execute_po" in state.completed_steps

    # Reject path on a separate run
    orch.start("SKU-BEARING-220", run_id="run-api-reject")
    status, payload = _json_request(
        "POST",
        f"{base}/approvals/run-api-reject/reject",
        token=token,
        body={"reason": "Budget freeze", "approver": "CFO"},
    )
    assert status == 200
    assert payload["status"] == RunStatus.REJECTED.value
    assert find_secret_like_values(payload) == []
    rejected = orch.get_state("run-api-reject")
    assert rejected.status == RunStatus.REJECTED
    assert rejected.rejection_reason == "Budget freeze"
    assert rejected.approver == "CFO"
    assert rejected.receipt is None


def test_404_unknown_run(approval_server: dict[str, Any]) -> None:
    base = approval_server["base"]
    token = approval_server["token"]
    status, payload = _json_request(
        "POST",
        f"{base}/approvals/run-does-not-exist/approve",
        token=token,
        body={"approver": "Ops"},
    )
    assert status == 404
    assert payload["error"] == "not_found"


def test_409_on_completed_and_no_restock(approval_server: dict[str, Any]) -> None:
    base = approval_server["base"]
    token = approval_server["token"]
    orch: ProcurementOrchestrator = approval_server["orch"]

    orch.start("SKU-WIDGET-100", run_id="run-api-done")
    orch.approve("run-api-done", approver="Ops Manager")

    status, payload = _json_request(
        "POST",
        f"{base}/approvals/run-api-done/approve",
        token=token,
        body={"approver": "Someone"},
    )
    assert status == 409
    assert payload["error"] == "conflict"

    status, payload = _json_request(
        "POST",
        f"{base}/approvals/run-api-done/reject",
        token=token,
        body={"reason": "too late"},
    )
    assert status == 409

    healthy = orch.start("SKU-SEAL-Kit-A", run_id="run-api-healthy")
    assert healthy.status == RunStatus.NO_RESTOCK
    status, payload = _json_request(
        "POST",
        f"{base}/approvals/run-api-healthy/approve",
        token=token,
        body={"approver": "Ops"},
    )
    assert status == 409
    assert payload["status"] == RunStatus.NO_RESTOCK.value


def test_400_invalid_json_and_missing_fields(approval_server: dict[str, Any]) -> None:
    base = approval_server["base"]
    token = approval_server["token"]
    orch: ProcurementOrchestrator = approval_server["orch"]
    orch.start("SKU-WIDGET-100", run_id="run-api-bad")

    # Malformed JSON
    req = urllib.request.Request(
        f"{base}/approvals/run-api-bad/approve",
        data=b"{not-json",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        urllib.request.urlopen(req, timeout=5)
    assert excinfo.value.code == 400
    body = json.loads(excinfo.value.read().decode("utf-8"))
    assert body["error"] == "bad_request"

    status, payload = _json_request(
        "POST",
        f"{base}/approvals/run-api-bad/approve",
        token=token,
        body={},
    )
    assert status == 400
    assert "approver" in payload["detail"]

    status, payload = _json_request(
        "POST",
        f"{base}/approvals/run-api-bad/approve",
        token=token,
        body={"approver": "   "},
    )
    assert status == 400

    status, payload = _json_request(
        "POST",
        f"{base}/approvals/run-api-bad/reject",
        token=token,
        body={},
    )
    assert status == 400
    assert "reason" in payload["detail"]
