"""Notification adapter coverage — local persistence, webhook/Slack/email delivery."""

from __future__ import annotations

import hashlib
import hmac
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from procurement_agent.adapters.notifications import (
    EmailNotificationAdapter,
    LocalNotificationAdapter,
    NotificationEvent,
    SlackNotificationAdapter,
    WebhookNotificationAdapter,
    build_notification_event,
    sign_webhook_body,
)
from procurement_agent.config import (
    NOTIFICATION_BACKENDS_ALLOWED,
    Settings,
    resolve_notification_backend,
)
from procurement_agent.exceptions import AdapterConfigurationError
from procurement_agent.factory import build_services
from procurement_agent.models import RunStatus
from procurement_agent.orchestrator import ProcurementOrchestrator

REPO_ROOT = Path(__file__).resolve().parents[1]
SEED = REPO_ROOT / "data" / "seed_graph.json"
SECRETS = REPO_ROOT / "data" / "local_secrets.json"


def _local_settings(tmp_path: Path, **overrides: Any) -> Settings:
    base = dict(
        GRAPH_BACKEND="local",
        LLM_MODE="local",
        DIAGRID_BACKEND="local",
        NASIKO_BACKEND="local",
        ONEPASSWORD_BACKEND="local",
        NOTIFICATION_BACKEND="local",
        PROCUREMENT_STATE_DIR=tmp_path / "runs",
        PROCUREMENT_TRACE_DIR=tmp_path / "traces",
        PROCUREMENT_SEED_GRAPH=SEED,
        PROCUREMENT_SECRETS_FILE=SECRETS,
    )
    base.update(overrides)
    return Settings(**base)


# ---------------------------------------------------------------------------
# Backend validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value", sorted(NOTIFICATION_BACKENDS_ALLOWED))
def test_resolve_notification_backend_allows_known(value: str) -> None:
    assert resolve_notification_backend(value) == value


def test_resolve_notification_backend_rejects_unknown() -> None:
    with pytest.raises(AdapterConfigurationError, match="Unrecognized NOTIFICATION_BACKEND"):
        resolve_notification_backend("pagerduty")


def test_factory_defaults_to_local_notifications(tmp_path: Path) -> None:
    svc = build_services(_local_settings(tmp_path))
    assert isinstance(svc.notifications, LocalNotificationAdapter)


def test_factory_webhook_missing_url_fails_closed(tmp_path: Path) -> None:
    with pytest.raises(AdapterConfigurationError, match="NOTIFICATION_WEBHOOK_URL"):
        build_services(_local_settings(tmp_path, NOTIFICATION_BACKEND="webhook"))


def test_factory_slack_missing_url_fails_closed(tmp_path: Path) -> None:
    with pytest.raises(AdapterConfigurationError, match="SLACK_WEBHOOK_URL"):
        build_services(_local_settings(tmp_path, NOTIFICATION_BACKEND="slack"))


def test_factory_email_missing_env_fails_closed(tmp_path: Path) -> None:
    with pytest.raises(AdapterConfigurationError, match="SMTP_HOST|SMTP_FROM|SMTP_TO"):
        build_services(_local_settings(tmp_path, NOTIFICATION_BACKEND="email"))


def test_factory_unknown_notification_backend_fails_closed(tmp_path: Path) -> None:
    with pytest.raises(AdapterConfigurationError, match="Unrecognized NOTIFICATION_BACKEND"):
        build_services(_local_settings(tmp_path, NOTIFICATION_BACKEND="twilio"))


# ---------------------------------------------------------------------------
# Local persistence via orchestrator transitions
# ---------------------------------------------------------------------------


def test_local_notifications_on_waiting_completed_rejected(
    orch: ProcurementOrchestrator,
) -> None:
    waiting = orch.start("SKU-WIDGET-100", run_id="run-notif-wait")
    assert waiting.status == RunStatus.WAITING_APPROVAL
    events = orch.svc.notifications.list_notifications("run-notif-wait")
    assert any(e.status == RunStatus.WAITING_APPROVAL.value for e in events)

    completed = orch.approve("run-notif-wait", approver="Ops Manager")
    assert completed.status == RunStatus.COMPLETED
    events = orch.svc.notifications.list_notifications("run-notif-wait")
    statuses = [e.status for e in events]
    assert RunStatus.WAITING_APPROVAL.value in statuses
    assert RunStatus.COMPLETED.value in statuses
    assert all(e.delivery_status == "delivered" for e in events)
    assert all(e.delivery_backend == "local" for e in events)

    other = orch.start("SKU-BEARING-220", run_id="run-notif-reject")
    assert other.status == RunStatus.WAITING_APPROVAL
    rejected = orch.reject("run-notif-reject", reason="Too expensive", approver="Ops")
    assert rejected.status == RunStatus.REJECTED
    rej_events = orch.svc.notifications.list_notifications("run-notif-reject")
    assert any(e.status == RunStatus.REJECTED.value for e in rej_events)
    assert any(e.rejection_reason == "Too expensive" for e in rej_events)

    all_events = orch.svc.notifications.list_notifications()
    run_ids = {e.run_id for e in all_events}
    assert "run-notif-wait" in run_ids
    assert "run-notif-reject" in run_ids


def test_local_adapter_list_empty_without_files(tmp_path: Path) -> None:
    adapter = LocalNotificationAdapter(state_dir=tmp_path / "runs")
    assert adapter.list_notifications() == []
    assert adapter.list_notifications("missing") == []


def test_build_notification_event_from_state(orch: ProcurementOrchestrator) -> None:
    state = orch.start("SKU-WIDGET-100", run_id="run-notif-build")
    event = build_notification_event(state, status=RunStatus.WAITING_APPROVAL)
    assert event.run_id == "run-notif-build"
    assert event.sku_id == "SKU-WIDGET-100"
    assert event.po_id is not None
    assert event.citations
    payload = event.to_webhook_payload()
    assert "api_token" not in json.dumps(payload)


# ---------------------------------------------------------------------------
# Webhook adapter
# ---------------------------------------------------------------------------


def test_webhook_json_delivery_and_hmac_signature(tmp_path: Path) -> None:
    secret = "whsec_test_secret_value"
    adapter = WebhookNotificationAdapter(
        webhook_url="https://hooks.example/procurement",
        webhook_secret=secret,
        state_dir=tmp_path / "runs",
    )
    event = NotificationEvent(
        run_id="run-wh-1",
        sku_id="SKU-WIDGET-100",
        status=RunStatus.WAITING_APPROVAL.value,
        title="PO awaiting approval",
        message="Please approve",
        po_id="PO-1",
        total_cost=100.0,
        citations=["SKU-WIDGET-100"],
    )

    captured: dict[str, Any] = {}

    class _Resp:
        status = 200

        def read(self) -> bytes:
            return b"ok"

        def __enter__(self) -> _Resp:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

    def fake_urlopen(req: Any, timeout: float = 0) -> _Resp:
        captured["url"] = req.full_url
        captured["body"] = req.data
        captured["headers"] = dict(req.headers)
        return _Resp()

    with patch("urllib.request.urlopen", side_effect=fake_urlopen):
        result = adapter.notify(event)

    assert result.delivery_status == "delivered"
    assert captured["url"] == "https://hooks.example/procurement"
    body = captured["body"]
    assert isinstance(body, bytes)
    payload = json.loads(body.decode("utf-8"))
    assert payload["run_id"] == "run-wh-1"
    assert payload["status"] == "WAITING_APPROVAL"

    # urllib title-cases header names (X-Procurement-Signature → X-procurement-signature).
    headers_lower = {k.lower(): v for k, v in captured["headers"].items()}
    sig = headers_lower.get("x-procurement-signature")
    assert sig == sign_webhook_body(body, secret)
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    assert sig == expected

    # Mirrored locally for audit / dashboard.
    listed = adapter.list_notifications("run-wh-1")
    assert len(listed) == 1


def test_webhook_http_error_omits_body_and_secrets(tmp_path: Path) -> None:
    adapter = WebhookNotificationAdapter(
        webhook_url="https://hooks.example/token=supersecret",
        webhook_secret="shh",
        state_dir=tmp_path / "runs",
    )
    event = NotificationEvent(
        run_id="run-wh-err",
        sku_id="SKU-X",
        status="WAITING_APPROVAL",
        title="t",
        message="m",
    )

    import urllib.error

    err = urllib.error.HTTPError(
        url="https://hooks.example/token=supersecret",
        code=500,
        msg="boom",
        hdrs=None,  # type: ignore[arg-type]
        fp=MagicMock(read=MagicMock(return_value=b"secret-response-body-tok_leak")),
    )
    with patch("urllib.request.urlopen", side_effect=err):
        with pytest.raises(AdapterConfigurationError) as excinfo:
            adapter.notify(event)
    msg = str(excinfo.value)
    assert "HTTP 500" in msg
    assert "supersecret" not in msg
    assert "tok_leak" not in msg
    assert "secret-response-body" not in msg
    assert "shh" not in msg


def test_webhook_requires_url() -> None:
    with pytest.raises(AdapterConfigurationError, match="NOTIFICATION_WEBHOOK_URL"):
        WebhookNotificationAdapter(webhook_url=None)


# ---------------------------------------------------------------------------
# Slack + Email
# ---------------------------------------------------------------------------


def test_slack_delivery_mocked(tmp_path: Path) -> None:
    adapter = SlackNotificationAdapter(
        webhook_url="https://hooks.slack.com/services/T/B/xxx",
        state_dir=tmp_path / "runs",
    )
    event = NotificationEvent(
        run_id="run-slack-1",
        sku_id="SKU-WIDGET-100",
        status=RunStatus.WAITING_APPROVAL.value,
        title="PO awaiting approval",
        message="Approve please",
        supplier_name="Acme",
        supplier_id="SUP-ACME-PARTS",
        total_cost=42.0,
        citations=["SKU-WIDGET-100"],
    )

    class _Resp:
        status = 200

        def read(self) -> bytes:
            return b"ok"

        def __enter__(self) -> _Resp:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

    with patch("urllib.request.urlopen", return_value=_Resp()) as mocked:
        result = adapter.notify(event)
    assert result.delivery_status == "delivered"
    assert mocked.called
    req = mocked.call_args.args[0]
    body = json.loads(req.data.decode("utf-8"))
    assert "blocks" in body
    assert "WAITING_APPROVAL" in body["blocks"][0]["text"]["text"]


def test_slack_http_error_redacts_url_and_body(tmp_path: Path) -> None:
    import urllib.error

    adapter = SlackNotificationAdapter(
        webhook_url="https://hooks.slack.com/services/SECRETTOKEN",
        state_dir=tmp_path / "runs",
    )
    event = NotificationEvent(
        run_id="run-slack-err",
        sku_id="SKU-X",
        status="WAITING_APPROVAL",
        title="t",
        message="m",
    )
    err = urllib.error.HTTPError(
        url="https://hooks.slack.com/services/SECRETTOKEN",
        code=403,
        msg="forbidden",
        hdrs=None,  # type: ignore[arg-type]
        fp=MagicMock(read=MagicMock(return_value=b"invalid_token tok_slack_leak")),
    )
    with patch("urllib.request.urlopen", side_effect=err):
        with pytest.raises(AdapterConfigurationError) as excinfo:
            adapter.notify(event)
    msg = str(excinfo.value)
    assert "HTTP 403" in msg
    assert "SECRETTOKEN" not in msg
    assert "tok_slack_leak" not in msg


def test_email_delivery_mocked(tmp_path: Path) -> None:
    adapter = EmailNotificationAdapter(
        smtp_host="smtp.example.com",
        smtp_port=587,
        smtp_from="bot@example.com",
        smtp_to="ops@example.com",
        smtp_username="user",
        smtp_password="smtp-password-secret",
        smtp_use_tls=True,
        state_dir=tmp_path / "runs",
    )
    event = NotificationEvent(
        run_id="run-email-1",
        sku_id="SKU-WIDGET-100",
        status=RunStatus.COMPLETED.value,
        title="PO completed",
        message="Done",
        approver="Ops Manager",
    )

    smtp_instance = MagicMock()
    smtp_cm = MagicMock()
    smtp_cm.__enter__.return_value = smtp_instance
    smtp_cm.__exit__.return_value = None

    with patch("smtplib.SMTP", return_value=smtp_cm) as smtp_ctor:
        result = adapter.notify(event)

    assert result.delivery_status == "delivered"
    smtp_ctor.assert_called_once()
    smtp_instance.starttls.assert_called_once()
    smtp_instance.login.assert_called_once_with("user", "smtp-password-secret")
    smtp_instance.send_message.assert_called_once()


def test_email_error_omits_password(tmp_path: Path) -> None:
    import smtplib

    adapter = EmailNotificationAdapter(
        smtp_host="smtp.example.com",
        smtp_from="bot@example.com",
        smtp_to="ops@example.com",
        smtp_username="user",
        smtp_password="super-secret-smtp-password",
        state_dir=tmp_path / "runs",
    )
    event = NotificationEvent(
        run_id="run-email-err",
        sku_id="SKU-X",
        status="REJECTED",
        title="t",
        message="m",
    )

    with patch("smtplib.SMTP", side_effect=smtplib.SMTPAuthenticationError(535, b"fail")):
        with pytest.raises(AdapterConfigurationError) as excinfo:
            adapter.notify(event)
    msg = str(excinfo.value)
    assert "super-secret-smtp-password" not in msg
    assert "SMTPAuthenticationError" in msg or "Email notification" in msg
