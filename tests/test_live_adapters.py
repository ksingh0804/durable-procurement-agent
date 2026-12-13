"""Live adapter factory selection, fail-closed config, and mocked HTTP / op calls."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from procurement_agent.adapters.diagrid import LiveDiagridAdapter
from procurement_agent.adapters.nasiko import LiveNasikoAdapter
from procurement_agent.adapters.onepassword import LiveOnePasswordAdapter
from procurement_agent.config import Settings, is_live_backend, resolve_backend_mode
from procurement_agent.exceptions import AdapterConfigurationError, CredentialScopeError
from procurement_agent.factory import build_services
from procurement_agent.models import (
    PurchaseOrderDraft,
    SpanStatus,
    TraceSpan,
    WorkflowState,
    utc_now,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SEED = REPO_ROOT / "data" / "seed_graph.json"
SECRETS = REPO_ROOT / "data" / "local_secrets.json"


def _approved_po(supplier_id: str = "SUP-ACME-PARTS") -> PurchaseOrderDraft:
    return PurchaseOrderDraft(
        po_id="PO-LIVE",
        run_id="run-live",
        sku_id="SKU-WIDGET-100",
        sku_name="Industrial Widget 100",
        supplier_id=supplier_id,
        supplier_name="Acme",
        relationship_id="REL-WIDGET-ACME",
        quantity=100,
        unit_cost=4.25,
        lead_time_days=7,
        total_cost=425.0,
        warehouse="WH-EAST-01",
        urgency="high",
        rationale="live test",
        citations=["SKU-WIDGET-100", supplier_id, "REL-WIDGET-ACME"],
        approved=True,
        approver="Tester",
        approved_at=utc_now(),
    )


def _local_settings(tmp_path: Path, **overrides: Any) -> Settings:
    base = dict(
        GRAPH_BACKEND="local",
        LLM_MODE="local",
        DIAGRID_BACKEND="local",
        NASIKO_BACKEND="local",
        ONEPASSWORD_BACKEND="local",
        PROCUREMENT_STATE_DIR=tmp_path / "runs",
        PROCUREMENT_TRACE_DIR=tmp_path / "traces",
        PROCUREMENT_SEED_GRAPH=SEED,
        PROCUREMENT_SECRETS_FILE=SECRETS,
    )
    base.update(overrides)
    return Settings(**base)


# ---------------------------------------------------------------------------
# Factory selection + fail-closed
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value,aliases,expected",
    [
        ("local", {"diagrid"}, False),
        ("live", {"diagrid"}, True),
        ("diagrid", {"diagrid"}, True),
        ("nasiko", {"nasiko"}, True),
        ("1password", {"1password", "onepassword"}, True),
        ("onepassword", {"1password", "onepassword"}, True),
        ("LIVE", {"diagrid"}, True),
    ],
)
def test_is_live_backend(value: str, aliases: set[str], expected: bool) -> None:
    assert is_live_backend(value, aliases=aliases) is expected


def test_factory_defaults_to_local(tmp_path: Path) -> None:
    svc = build_services(_local_settings(tmp_path))
    assert svc.workflow.__class__.__name__ == "LocalDiagridAdapter"
    assert svc.tracer.__class__.__name__ == "LocalNasikoAdapter"
    assert svc.secrets.__class__.__name__ == "LocalOnePasswordAdapter"


def test_factory_diagrid_live_missing_config_fails_closed(tmp_path: Path) -> None:
    settings = _local_settings(tmp_path, DIAGRID_BACKEND="diagrid")
    with pytest.raises(AdapterConfigurationError, match="DIAGRID_API_URL"):
        build_services(settings)


def test_factory_nasiko_live_missing_config_fails_closed(tmp_path: Path) -> None:
    settings = _local_settings(tmp_path, NASIKO_BACKEND="nasiko")
    with pytest.raises(AdapterConfigurationError, match="NASIKO_API"):
        build_services(settings)


def test_factory_onepassword_live_missing_config_fails_closed(tmp_path: Path) -> None:
    settings = _local_settings(tmp_path, ONEPASSWORD_BACKEND="1password")
    with pytest.raises(AdapterConfigurationError, match="OP_SERVICE_ACCOUNT_TOKEN|OP_CONNECT"):
        build_services(settings)


def test_factory_selects_live_adapters_when_configured(tmp_path: Path) -> None:
    settings = _local_settings(
        tmp_path,
        DIAGRID_BACKEND="live",
        DIAGRID_API_URL="https://diagrid.example/v1.0",
        DIAGRID_API_TOKEN="dgrid-token",
        NASIKO_BACKEND="live",
        NASIKO_API_URL="https://nasiko.example/v1/traces",
        NASIKO_API_KEY="nsk-key",
        ONEPASSWORD_BACKEND="live",
        OP_CONNECT_HOST="https://connect.example",
        OP_CONNECT_TOKEN="connect-token",
    )
    svc = build_services(settings)
    assert isinstance(svc.workflow, LiveDiagridAdapter)
    assert isinstance(svc.tracer, LiveNasikoAdapter)
    assert isinstance(svc.secrets, LiveOnePasswordAdapter)


# ---------------------------------------------------------------------------
# LiveDiagridAdapter — mocked HTTP
# ---------------------------------------------------------------------------


class _FakeHTTPResponse:
    def __init__(self, payload: Any, status: int = 200) -> None:
        self._payload = payload
        self.status = status

    def read(self) -> bytes:
        if self._payload is None:
            return b""
        if isinstance(self._payload, (bytes, bytearray)):
            return bytes(self._payload)
        return json.dumps(self._payload).encode("utf-8")

    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, *args: object) -> None:
        return None


def test_live_diagrid_create_and_checkpoint(tmp_path: Path) -> None:
    store: dict[str, Any] = {}

    def fake_urlopen(req: Any, timeout: float = 0) -> _FakeHTTPResponse:
        method = getattr(req, "get_method", lambda: req.method)()
        url = req.full_url
        if method == "GET":
            # /v1.0/state/{store}/{key}
            key = url.rsplit("/", 1)[-1]
            if key not in store:
                from urllib.error import HTTPError

                raise HTTPError(url, 404, "Not Found", hdrs=None, fp=None)  # type: ignore[arg-type]
            return _FakeHTTPResponse(store[key])
        if method == "POST":
            body = json.loads(req.data.decode("utf-8"))
            for item in body:
                store[item["key"]] = item["value"]
            return _FakeHTTPResponse(None)
        raise AssertionError(f"Unexpected method {method}")

    adapter = LiveDiagridAdapter(
        api_url="https://dapr.example",
        api_token="tok",
        app_id="procurement-agent",
    )
    urlopen = "procurement_agent.adapters.diagrid.urllib.request.urlopen"
    with patch(urlopen, side_effect=fake_urlopen):
        state = adapter.create_run(
            "run-d1", "SKU-WIDGET-100", crash_after="graph_sourcing"
        )
        assert state.run_id == "run-d1"
        state = adapter.checkpoint_step(
            "run-d1", "detect_low_stock", {"api_token": "should-redact", "ok": True}
        )
        assert "detect_low_stock" in state.completed_steps
        assert state.step_outputs["detect_low_stock"]["api_token"] == "***REDACTED***"
        loaded = adapter.get_run("run-d1")
        assert loaded.sku_id == "SKU-WIDGET-100"
        runs = adapter.list_runs()
        assert any(r.run_id == "run-d1" for r in runs)


def test_live_diagrid_missing_token_raises() -> None:
    with pytest.raises(AdapterConfigurationError, match="DIAGRID_API_TOKEN"):
        LiveDiagridAdapter(api_url="https://dapr.example", api_token=None)


# ---------------------------------------------------------------------------
# LiveNasikoAdapter — mocked HTTP
# ---------------------------------------------------------------------------


def test_live_nasiko_record_span_posts_and_buffers(tmp_path: Path) -> None:
    posted: list[dict[str, Any]] = []

    def fake_urlopen(req: Any, timeout: float = 0) -> _FakeHTTPResponse:
        posted.append(json.loads(req.data.decode("utf-8")))
        return _FakeHTTPResponse({"ok": True})

    adapter = LiveNasikoAdapter(
        api_key="nsk",
        api_url="https://nasiko.example/v1/traces",
        buffer_dir=tmp_path / "buf",
    )
    span = TraceSpan(
        run_id="run-n1",
        step_name="detect_low_stock",
        status=SpanStatus.COMPLETED,
        tokens_used=12,
        latency_ms=3.5,
        tool_calls=[{"tool": "x", "args": {"api_token": "tok_secret"}}],
    )
    urlopen = "procurement_agent.adapters.nasiko.urllib.request.urlopen"
    with patch(urlopen, side_effect=fake_urlopen):
        saved = adapter.record_span(span)
    assert saved.tool_calls[0]["args"]["api_token"] == "***REDACTED***"
    assert posted and posted[0]["type"] == "trace_span"
    spans = adapter.get_spans("run-n1")
    assert len(spans) == 1
    summary = adapter.recovery_summary("run-n1")
    assert summary.duplicate_step_executions == 0


def test_live_nasiko_missing_key_raises() -> None:
    with pytest.raises(AdapterConfigurationError, match="NASIKO_API_KEY"):
        LiveNasikoAdapter(api_key=None, api_url="https://nasiko.example")


# ---------------------------------------------------------------------------
# LiveOnePasswordAdapter — scope before external call + mocked op/Connect
# ---------------------------------------------------------------------------


def test_live_onepassword_scope_blocks_before_external_call() -> None:
    adapter = LiveOnePasswordAdapter(
        connect_host="https://connect.example",
        connect_token="ctok",
    )
    with patch.object(adapter, "_read_via_connect", side_effect=AssertionError("should not call")):
        with patch.object(adapter, "_read_via_cli", side_effect=AssertionError("should not call")):
            with pytest.raises(CredentialScopeError):
                adapter.get_vendor_token(
                    "SUP-ACME-PARTS",
                    scope="sourcing_agent",
                    approved_po=_approved_po(),
                )
            with pytest.raises(CredentialScopeError):
                adapter.get_vendor_token(
                    "SUP-ACME-PARTS",
                    scope="execute_po",
                    approved_po=None,
                )
            unapproved = _approved_po().model_copy(update={"approved": False})
            with pytest.raises(CredentialScopeError):
                adapter.get_vendor_token(
                    "SUP-ACME-PARTS",
                    scope="execute_po",
                    approved_po=unapproved,
                )


def test_live_onepassword_cli_read_mocked() -> None:
    adapter = LiveOnePasswordAdapter(
        service_account_token="opsat",
        op_binary="/usr/bin/op",
    )
    completed = MagicMock()
    completed.returncode = 0
    completed.stdout = "tok_acme_from_op\n"
    completed.stderr = ""
    run_path = "procurement_agent.adapters.onepassword.subprocess.run"
    with patch(run_path, return_value=completed) as run:
        token = adapter.get_vendor_token(
            "SUP-ACME-PARTS",
            scope="execute_po",
            approved_po=_approved_po(),
        )
    assert token == "tok_acme_from_op"
    assert run.call_args.args[0][:2] == ["/usr/bin/op", "read"]
    assert adapter.redact(token) == "***REDACTED***"


def test_live_onepassword_connect_read_mocked() -> None:
    adapter = LiveOnePasswordAdapter(
        connect_host="https://connect.example",
        connect_token="ctok",
    )

    def fake_urlopen(req: Any, timeout: float = 0) -> _FakeHTTPResponse:
        return _FakeHTTPResponse({"value": "tok_from_connect"})

    with patch(
        "procurement_agent.adapters.onepassword.urllib.request.urlopen",
        side_effect=fake_urlopen,
    ):
        token = adapter.get_vendor_token(
            "SUP-ACME-PARTS",
            scope="execute_po",
            approved_po=_approved_po(),
        )
    assert token == "tok_from_connect"


def test_live_onepassword_cli_missing_binary_fails_closed() -> None:
    with patch("procurement_agent.adapters.onepassword.shutil.which", return_value=None):
        with pytest.raises(AdapterConfigurationError, match="`op` binary"):
            LiveOnePasswordAdapter(service_account_token="opsat", op_binary=None)


def test_live_onepassword_cli_error_omits_secret_stdout() -> None:
    """BUG-1: failed `op read` must not echo stdout/stderr that may hold secrets."""
    adapter = LiveOnePasswordAdapter(
        service_account_token="opsat",
        op_binary="/usr/bin/op",
    )
    secret = "tok_acme_leaked_from_stdout_XYZ"
    completed = MagicMock()
    completed.returncode = 1
    completed.stdout = secret
    completed.stderr = ""
    run_path = "procurement_agent.adapters.onepassword.subprocess.run"
    with patch(run_path, return_value=completed):
        with pytest.raises(AdapterConfigurationError) as exc_info:
            adapter.get_vendor_token(
                "SUP-ACME-PARTS",
                scope="execute_po",
                approved_po=_approved_po(),
            )
    message = str(exc_info.value)
    assert secret not in message
    assert "tok_acme" not in message
    assert "exit 1" in message


def test_live_onepassword_cli_error_omits_secret_stderr() -> None:
    adapter = LiveOnePasswordAdapter(
        service_account_token="opsat",
        op_binary="/usr/bin/op",
    )
    secret = "ops_service_account_token_LEAK"
    completed = MagicMock()
    completed.returncode = 2
    completed.stdout = ""
    completed.stderr = f"error: {secret}"
    run_path = "procurement_agent.adapters.onepassword.subprocess.run"
    with patch(run_path, return_value=completed):
        with pytest.raises(AdapterConfigurationError) as exc_info:
            adapter.get_vendor_token(
                "SUP-ACME-PARTS",
                scope="execute_po",
                approved_po=_approved_po(),
            )
    message = str(exc_info.value)
    assert secret not in message
    assert "ops_service" not in message
    assert "exit 2" in message


def test_live_onepassword_connect_http_error_omits_body_secret() -> None:
    """BUG-1: Connect HTTPError bodies must never appear in exception text."""
    import io
    from urllib.error import HTTPError

    adapter = LiveOnePasswordAdapter(
        connect_host="https://connect.example",
        connect_token="ctok",
    )
    secret = "tok_connect_body_secret_ABC"
    body = io.BytesIO(
        json.dumps({"error": "denied", "token": secret}).encode("utf-8")
    )

    def fake_urlopen(req: Any, timeout: float = 0) -> Any:
        raise HTTPError(
            req.full_url,
            500,
            "Internal Server Error",
            hdrs=None,  # type: ignore[arg-type]
            fp=body,
        )

    with patch(
        "procurement_agent.adapters.onepassword.urllib.request.urlopen",
        side_effect=fake_urlopen,
    ):
        with pytest.raises(AdapterConfigurationError) as exc_info:
            adapter.get_vendor_token(
                "SUP-ACME-PARTS",
                scope="execute_po",
                approved_po=_approved_po(),
            )
    message = str(exc_info.value)
    assert secret not in message
    assert "tok_connect" not in message
    assert "HTTP 500" in message


@pytest.mark.parametrize(
    "env_key,bad_value",
    [
        ("DIAGRID_BACKEND", "sqlite-oops"),
        ("NASIKO_BACKEND", "prometheus"),
        ("ONEPASSWORD_BACKEND", "vault"),
        ("GRAPH_BACKEND", "postgres"),
        ("LLM_MODE", "ollama"),
    ],
)
def test_factory_unknown_backend_fails_closed(
    tmp_path: Path, env_key: str, bad_value: str
) -> None:
    """BUG-2: unrecognized *_BACKEND values must not silently select Local*."""
    settings = _local_settings(tmp_path, **{env_key: bad_value})
    with pytest.raises(AdapterConfigurationError, match="Unrecognized"):
        build_services(settings)


def test_resolve_backend_mode_rejects_unknown() -> None:
    with pytest.raises(AdapterConfigurationError, match="DIAGRID_BACKEND"):
        resolve_backend_mode(
            "catalyst-cloud",
            name="DIAGRID_BACKEND",
            local_values=frozenset({"local"}),
            live_values=frozenset({"diagrid", "live"}),
        )
    assert (
        resolve_backend_mode(
            "local",
            name="DIAGRID_BACKEND",
            local_values=frozenset({"local"}),
            live_values=frozenset({"diagrid", "live"}),
        )
        == "local"
    )
    assert (
        resolve_backend_mode(
            "diagrid",
            name="DIAGRID_BACKEND",
            local_values=frozenset({"local"}),
            live_values=frozenset({"diagrid", "live"}),
        )
        == "live"
    )


def test_live_diagrid_set_status(tmp_path: Path) -> None:
    store: dict[str, Any] = {}

    def fake_urlopen(req: Any, timeout: float = 0) -> _FakeHTTPResponse:
        method = getattr(req, "get_method", lambda: req.method)()
        url = req.full_url
        if method == "GET":
            key = url.rsplit("/", 1)[-1]
            if key not in store:
                from urllib.error import HTTPError

                raise HTTPError(url, 404, "Not Found", hdrs=None, fp=None)  # type: ignore[arg-type]
            return _FakeHTTPResponse(store[key])
        body = json.loads(req.data.decode("utf-8"))
        for item in body:
            store[item["key"]] = item["value"]
        return _FakeHTTPResponse(None)

    adapter = LiveDiagridAdapter(api_url="https://dapr.example", api_token="tok")
    urlopen = "procurement_agent.adapters.diagrid.urllib.request.urlopen"
    with patch(urlopen, side_effect=fake_urlopen):
        adapter.create_run("run-s", "SKU-WIDGET-100")
        from procurement_agent.models import RunStatus

        state = adapter.set_status("run-s", RunStatus.CRASHED, error="boom")
        assert state.status == RunStatus.CRASHED
        assert state.error == "boom"
        assert isinstance(adapter.get_run("run-s"), WorkflowState)
