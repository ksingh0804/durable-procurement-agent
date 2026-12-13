"""Swappable notification adapters for approval / status alerts.

Backends (``NOTIFICATION_BACKEND``):

- ``local`` (default) — persist structured events under the run/state directory
- ``webhook`` — POST JSON to ``NOTIFICATION_WEBHOOK_URL`` (Grok Bot compatible),
  optionally signing with HMAC-SHA256 via ``NOTIFICATION_WEBHOOK_SECRET``
- ``slack`` — Slack Incoming Webhook Block Kit / Markdown alerts
- ``email`` — plain-text SMTP via stdlib ``smtplib``

Fail closed on unrecognized backends or missing live-mode credentials.
Never echo webhook URLs with tokens, SMTP passwords, bearer tokens, or raw HTTP
response bodies in exception messages or persisted payloads.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import smtplib
import urllib.error
import urllib.request
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Protocol, runtime_checkable
from uuid import uuid4

from pydantic import BaseModel, Field

from procurement_agent.exceptions import AdapterConfigurationError
from procurement_agent.models import RunStatus, WorkflowState, utc_now


class NotificationEvent(BaseModel):
    """Structured alert emitted on key workflow transitions."""

    event_id: str = Field(default_factory=lambda: f"evt-{uuid4().hex[:12]}")
    run_id: str
    sku_id: str
    status: str
    title: str
    message: str
    created_at: Any = Field(default_factory=utc_now)
    po_id: str | None = None
    supplier_id: str | None = None
    supplier_name: str | None = None
    total_cost: float | None = None
    quantity: int | None = None
    citations: list[str] = Field(default_factory=list)
    approver: str | None = None
    rejection_reason: str | None = None
    delivery_backend: str = "local"
    delivery_status: str = "pending"
    delivery_detail: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    def to_webhook_payload(self) -> dict[str, Any]:
        """JSON-safe payload for webhook / Slack / email consumers (no secrets)."""
        return {
            "event_id": self.event_id,
            "run_id": self.run_id,
            "sku_id": self.sku_id,
            "status": self.status,
            "title": self.title,
            "message": self.message,
            "created_at": (
                self.created_at.isoformat()
                if hasattr(self.created_at, "isoformat")
                else str(self.created_at)
            ),
            "po_id": self.po_id,
            "supplier_id": self.supplier_id,
            "supplier_name": self.supplier_name,
            "total_cost": self.total_cost,
            "quantity": self.quantity,
            "citations": list(self.citations),
            "approver": self.approver,
            "rejection_reason": self.rejection_reason,
            "metadata": dict(self.metadata),
        }


@runtime_checkable
class NotificationAdapter(Protocol):
    """Emits structured alerts on WAITING_APPROVAL / COMPLETED / REJECTED."""

    def notify(self, event: NotificationEvent) -> NotificationEvent:
        ...

    def list_notifications(self, run_id: str | None = None) -> list[NotificationEvent]:
        ...


def build_notification_event(
    state: WorkflowState,
    *,
    status: str | RunStatus,
    title: str | None = None,
    message: str | None = None,
    delivery_backend: str = "local",
) -> NotificationEvent:
    """Build a secret-free ``NotificationEvent`` from workflow state."""
    status_value = status.value if isinstance(status, RunStatus) else str(status)
    draft = state.draft
    default_titles = {
        RunStatus.WAITING_APPROVAL.value: "PO awaiting approval",
        RunStatus.COMPLETED.value: "PO completed",
        RunStatus.REJECTED.value: "PO rejected",
    }
    default_messages = {
        RunStatus.WAITING_APPROVAL.value: (
            f"Run {state.run_id} for SKU {state.sku_id} is waiting for human approval."
        ),
        RunStatus.COMPLETED.value: (
            f"Run {state.run_id} completed"
            + (
                f" (confirmation {state.receipt.confirmation_id})."
                if state.receipt
                else "."
            )
        ),
        RunStatus.REJECTED.value: (
            f"Run {state.run_id} rejected"
            + (f": {state.rejection_reason}" if state.rejection_reason else ".")
        ),
    }
    return NotificationEvent(
        run_id=state.run_id,
        sku_id=state.sku_id,
        status=status_value,
        title=title or default_titles.get(status_value, f"Status: {status_value}"),
        message=message or default_messages.get(status_value, status_value),
        po_id=draft.po_id if draft else None,
        supplier_id=draft.supplier_id if draft else None,
        supplier_name=draft.supplier_name if draft else None,
        total_cost=draft.total_cost if draft else None,
        quantity=draft.quantity if draft else None,
        citations=list(draft.citations) if draft else [],
        approver=state.approver or (draft.approver if draft else None),
        rejection_reason=state.rejection_reason,
        delivery_backend=delivery_backend,
        metadata={
            "current_step": state.current_step,
            "completed_steps": list(state.completed_steps),
        },
    )


def sign_webhook_body(body: bytes, secret: str) -> str:
    """Return ``sha256=<hex>`` HMAC-SHA256 signature for a webhook body."""
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def _safe_http_error(exc: urllib.error.HTTPError, *, context: str) -> AdapterConfigurationError:
    """Convert HTTPError to a secret-free AdapterConfigurationError."""
    try:
        exc.read()  # drain body without retaining it
    except Exception:  # noqa: BLE001
        pass
    return AdapterConfigurationError(
        f"{context} failed with HTTP {exc.code}. "
        "Response body omitted to avoid secret leakage."
    )


class LocalNotificationAdapter:
    """Persist notification events as JSONL under ``state_dir/notifications/``."""

    def __init__(self, state_dir: Path | str = ".runs") -> None:
        self.state_dir = Path(state_dir)
        self.notif_dir = self.state_dir / "notifications"
        self.notif_dir.mkdir(parents=True, exist_ok=True)
        self._all_path = self.notif_dir / "all.jsonl"

    def notify(self, event: NotificationEvent) -> NotificationEvent:
        event.delivery_backend = "local"
        event.delivery_status = "delivered"
        event.delivery_detail = "persisted locally"
        line = json.dumps(event.model_dump(mode="json"), separators=(",", ":"))
        with self._all_path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        run_path = self.notif_dir / f"{event.run_id}.jsonl"
        with run_path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        # Also mirror a pretty JSON snapshot for the latest event per run.
        mirror = self.notif_dir / f"{event.run_id}-latest.json"
        mirror.write_text(
            json.dumps(event.model_dump(mode="json"), indent=2),
            encoding="utf-8",
        )
        return event

    def list_notifications(self, run_id: str | None = None) -> list[NotificationEvent]:
        path = (
            self.notif_dir / f"{run_id}.jsonl" if run_id else self._all_path
        )
        if not path.exists():
            return []
        events: list[NotificationEvent] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            events.append(NotificationEvent.model_validate_json(line))
        return events


class WebhookNotificationAdapter:
    """POST structured JSON alerts to a Grok Bot–compatible webhook URL."""

    def __init__(
        self,
        *,
        webhook_url: str | None,
        webhook_secret: str | None = None,
        timeout_s: float = 15.0,
        state_dir: Path | str | None = None,
    ) -> None:
        url = (webhook_url or "").strip()
        if not url:
            raise AdapterConfigurationError(
                "NOTIFICATION_BACKEND=webhook requires NOTIFICATION_WEBHOOK_URL. "
                "Set NOTIFICATION_BACKEND=local for zero-config demos."
            )
        self.webhook_url = url
        self.webhook_secret = (webhook_secret or "").strip() or None
        self.timeout_s = timeout_s
        self._local = (
            LocalNotificationAdapter(state_dir=state_dir)
            if state_dir is not None
            else None
        )

    def notify(self, event: NotificationEvent) -> NotificationEvent:
        event.delivery_backend = "webhook"
        payload = event.to_webhook_payload()
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "User-Agent": "procurement-agent-webhook/0.3",
        }
        if self.webhook_secret:
            headers["X-Procurement-Signature"] = sign_webhook_body(
                body, self.webhook_secret
            )
        req = urllib.request.Request(
            self.webhook_url, data=body, headers=headers, method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                # Drain response without retaining body (may contain tokens).
                resp.read()
                event.delivery_status = "delivered"
                event.delivery_detail = f"HTTP {getattr(resp, 'status', 200)}"
        except urllib.error.HTTPError as exc:
            raise _safe_http_error(exc, context="Webhook notification delivery") from exc
        except urllib.error.URLError as exc:
            reason = type(exc.reason).__name__ if exc.reason else "URLError"
            raise AdapterConfigurationError(
                f"Webhook notification endpoint unreachable ({reason}). "
                "Check NOTIFICATION_WEBHOOK_URL and network access. "
                "URL omitted to avoid leaking embedded tokens."
            ) from exc
        if self._local is not None:
            self._local.notify(event)
        return event

    def list_notifications(self, run_id: str | None = None) -> list[NotificationEvent]:
        if self._local is None:
            return []
        return self._local.list_notifications(run_id)


class SlackNotificationAdapter:
    """Post concise Block Kit / Markdown approval alerts to a Slack webhook."""

    def __init__(
        self,
        *,
        webhook_url: str | None,
        timeout_s: float = 15.0,
        state_dir: Path | str | None = None,
    ) -> None:
        url = (webhook_url or "").strip()
        if not url:
            raise AdapterConfigurationError(
                "NOTIFICATION_BACKEND=slack requires SLACK_WEBHOOK_URL. "
                "Set NOTIFICATION_BACKEND=local for zero-config demos."
            )
        self.webhook_url = url
        self.timeout_s = timeout_s
        self._local = (
            LocalNotificationAdapter(state_dir=state_dir)
            if state_dir is not None
            else None
        )

    def _blocks(self, event: NotificationEvent) -> dict[str, Any]:
        lines = [
            f"*{event.title}*",
            event.message,
            f"• Run: `{event.run_id}`",
            f"• SKU: `{event.sku_id}`",
            f"• Status: `{event.status}`",
        ]
        if event.po_id:
            lines.append(f"• PO: `{event.po_id}`")
        if event.supplier_name or event.supplier_id:
            supplier = event.supplier_name or event.supplier_id
            lines.append(f"• Supplier: {supplier} (`{event.supplier_id}`)")
        if event.total_cost is not None:
            lines.append(f"• Total: ${event.total_cost:.2f}")
        if event.citations:
            lines.append(f"• Citations: {', '.join(event.citations[:8])}")
        if event.status == RunStatus.WAITING_APPROVAL.value:
            lines.append(
                "_Approve or reject via_ `procurement-agent approve/reject` "
                "_or_ `POST /approvals/{run_id}/approve|reject`."
            )
        text = "\n".join(lines)
        return {
            "text": f"{event.title}: {event.run_id} ({event.status})",
            "blocks": [
                {
                    "type": "section",
                    "text": {"type": "mrkdwn", "text": text},
                }
            ],
        }

    def notify(self, event: NotificationEvent) -> NotificationEvent:
        event.delivery_backend = "slack"
        body = json.dumps(self._blocks(event), separators=(",", ":")).encode("utf-8")
        req = urllib.request.Request(
            self.webhook_url,
            data=body,
            headers={
                "Content-Type": "application/json",
                "User-Agent": "procurement-agent-slack/0.3",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                resp.read()
                event.delivery_status = "delivered"
                event.delivery_detail = f"HTTP {getattr(resp, 'status', 200)}"
        except urllib.error.HTTPError as exc:
            raise _safe_http_error(exc, context="Slack notification delivery") from exc
        except urllib.error.URLError as exc:
            reason = type(exc.reason).__name__ if exc.reason else "URLError"
            raise AdapterConfigurationError(
                f"Slack webhook unreachable ({reason}). "
                "Check SLACK_WEBHOOK_URL and network access. "
                "URL omitted to avoid leaking embedded tokens."
            ) from exc
        if self._local is not None:
            self._local.notify(event)
        return event

    def list_notifications(self, run_id: str | None = None) -> list[NotificationEvent]:
        if self._local is None:
            return []
        return self._local.list_notifications(run_id)


class EmailNotificationAdapter:
    """Send plain-text approval/status emails via stdlib ``smtplib``."""

    def __init__(
        self,
        *,
        smtp_host: str | None,
        smtp_port: int = 587,
        smtp_from: str | None = None,
        smtp_to: str | None = None,
        smtp_username: str | None = None,
        smtp_password: str | None = None,
        smtp_use_tls: bool = True,
        state_dir: Path | str | None = None,
    ) -> None:
        missing: list[str] = []
        host = (smtp_host or "").strip()
        mail_from = (smtp_from or "").strip()
        mail_to = (smtp_to or "").strip()
        if not host:
            missing.append("SMTP_HOST")
        if not mail_from:
            missing.append("SMTP_FROM")
        if not mail_to:
            missing.append("SMTP_TO")
        if missing:
            raise AdapterConfigurationError(
                "NOTIFICATION_BACKEND=email requires "
                + ", ".join(missing)
                + ". Set NOTIFICATION_BACKEND=local for zero-config demos."
            )
        self.smtp_host = host
        self.smtp_port = int(smtp_port)
        self.smtp_from = mail_from
        self.smtp_to = [addr.strip() for addr in mail_to.split(",") if addr.strip()]
        self.smtp_username = (smtp_username or "").strip() or None
        self.smtp_password = (smtp_password or "").strip() or None
        self.smtp_use_tls = bool(smtp_use_tls)
        self._local = (
            LocalNotificationAdapter(state_dir=state_dir)
            if state_dir is not None
            else None
        )

    def _message(self, event: NotificationEvent) -> EmailMessage:
        msg = EmailMessage()
        msg["Subject"] = f"[Procurement] {event.title} — {event.run_id}"
        msg["From"] = self.smtp_from
        msg["To"] = ", ".join(self.smtp_to)
        body_lines = [
            event.message,
            "",
            f"Run ID: {event.run_id}",
            f"SKU: {event.sku_id}",
            f"Status: {event.status}",
        ]
        if event.po_id:
            body_lines.append(f"PO: {event.po_id}")
        if event.supplier_id:
            body_lines.append(
                f"Supplier: {event.supplier_name or ''} ({event.supplier_id})".strip()
            )
        if event.total_cost is not None:
            body_lines.append(f"Total cost: ${event.total_cost:.2f}")
        if event.quantity is not None:
            body_lines.append(f"Quantity: {event.quantity}")
        if event.citations:
            body_lines.append(f"Citations: {', '.join(event.citations)}")
        if event.approver:
            body_lines.append(f"Approver: {event.approver}")
        if event.rejection_reason:
            body_lines.append(f"Rejection reason: {event.rejection_reason}")
        if event.status == RunStatus.WAITING_APPROVAL.value:
            body_lines.extend(
                [
                    "",
                    "Approve:",
                    f"  POST /approvals/{event.run_id}/approve",
                    "  {\"approver\": \"<name>\"}",
                    "Reject:",
                    f"  POST /approvals/{event.run_id}/reject",
                    "  {\"reason\": \"<reason>\", \"approver\": \"<optional>\"}",
                ]
            )
        msg.set_content("\n".join(body_lines))
        return msg

    def notify(self, event: NotificationEvent) -> NotificationEvent:
        event.delivery_backend = "email"
        message = self._message(event)
        try:
            with smtplib.SMTP(self.smtp_host, self.smtp_port, timeout=30) as smtp:
                if self.smtp_use_tls:
                    smtp.starttls()
                if self.smtp_username and self.smtp_password:
                    smtp.login(self.smtp_username, self.smtp_password)
                smtp.send_message(message)
            event.delivery_status = "delivered"
            event.delivery_detail = f"smtp:{self.smtp_host}:{self.smtp_port}"
        except smtplib.SMTPException as exc:
            # Never include SMTP auth details or message bodies in errors.
            raise AdapterConfigurationError(
                f"Email notification delivery failed ({type(exc).__name__}). "
                "Check SMTP_HOST/SMTP_PORT/credentials. Password omitted from error."
            ) from exc
        except OSError as exc:
            raise AdapterConfigurationError(
                f"Email SMTP endpoint unreachable ({type(exc).__name__}). "
                "Check SMTP_HOST and network access."
            ) from exc
        if self._local is not None:
            self._local.notify(event)
        return event

    def list_notifications(self, run_id: str | None = None) -> list[NotificationEvent]:
        if self._local is None:
            return []
        return self._local.list_notifications(run_id)
