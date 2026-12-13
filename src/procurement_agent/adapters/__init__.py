"""Swappable infrastructure adapters (Diagrid, Nasiko, 1Password, Notifications, Vendor)."""

from procurement_agent.adapters.diagrid import (
    DurableWorkflowAdapter,
    LiveDiagridAdapter,
    LocalDiagridAdapter,
)
from procurement_agent.adapters.nasiko import (
    LiveNasikoAdapter,
    LocalNasikoAdapter,
    TracerAdapter,
)
from procurement_agent.adapters.notifications import (
    EmailNotificationAdapter,
    LocalNotificationAdapter,
    NotificationAdapter,
    NotificationEvent,
    SlackNotificationAdapter,
    WebhookNotificationAdapter,
)
from procurement_agent.adapters.onepassword import (
    LiveOnePasswordAdapter,
    LocalOnePasswordAdapter,
    SecretProviderAdapter,
)
from procurement_agent.adapters.vendor import VendorClient

__all__ = [
    "DurableWorkflowAdapter",
    "LocalDiagridAdapter",
    "LiveDiagridAdapter",
    "TracerAdapter",
    "LocalNasikoAdapter",
    "LiveNasikoAdapter",
    "NotificationAdapter",
    "NotificationEvent",
    "LocalNotificationAdapter",
    "WebhookNotificationAdapter",
    "SlackNotificationAdapter",
    "EmailNotificationAdapter",
    "SecretProviderAdapter",
    "LocalOnePasswordAdapter",
    "LiveOnePasswordAdapter",
    "VendorClient",
]
