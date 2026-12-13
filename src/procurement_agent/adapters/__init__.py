"""Swappable infrastructure adapters (Diagrid, Nasiko, 1Password, Vendor)."""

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
    "SecretProviderAdapter",
    "LocalOnePasswordAdapter",
    "LiveOnePasswordAdapter",
    "VendorClient",
]
