"""1Password credential adapters — scoped local secrets + Phase 2 live stub."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Protocol, runtime_checkable

from procurement_agent.exceptions import CredentialScopeError
from procurement_agent.models import PurchaseOrderDraft

# Scopes that are NEVER allowed to retrieve vendor API tokens.
UNAUTHORIZED_SCOPES = frozenset(
    {
        "inventory_analyst",
        "sourcing_agent",
        "po_drafter",
        "detect_low_stock",
        "graph_sourcing",
        "draft_po",
        "await_approval",
    }
)

EXECUTE_SCOPE = "execute_po"
REDACTED = "***REDACTED***"


@runtime_checkable
class SecretProviderAdapter(Protocol):
    def get_vendor_token(
        self,
        supplier_id: str,
        *,
        scope: str,
        approved_po: PurchaseOrderDraft | None = None,
    ) -> str:
        ...

    def redact(self, value: str) -> str:
        ...


class LocalOnePasswordAdapter:
    """File-backed secrets with strict scoped credential retrieval.

    Vendor API tokens (``op://procurement/vendors/<supplier_id>/api_token``)
    can ONLY be retrieved when ``scope="execute_po"`` AND an approved PO context
    is provided. Unauthorized scopes or unapproved POs raise
    ``CredentialScopeError``. Retrieved values must never be written to
    checkpoints, traces, or CLI stdout — use :meth:`redact`.
    """

    def __init__(self, secrets_file: Path | str) -> None:
        path = Path(secrets_file)
        if not path.exists():
            raise FileNotFoundError(f"Local secrets file not found: {path}")
        self._secrets: dict[str, str] = json.loads(path.read_text(encoding="utf-8"))

    def reference_for(self, supplier_id: str) -> str:
        return f"op://procurement/vendors/{supplier_id}/api_token"

    def get_vendor_token(
        self,
        supplier_id: str,
        *,
        scope: str,
        approved_po: PurchaseOrderDraft | None = None,
    ) -> str:
        if scope in UNAUTHORIZED_SCOPES or scope != EXECUTE_SCOPE:
            raise CredentialScopeError(
                f"Credential retrieval denied for scope={scope!r}. "
                f"Vendor tokens require scope={EXECUTE_SCOPE!r}."
            )
        if approved_po is None:
            raise CredentialScopeError(
                "Credential retrieval denied: approved PurchaseOrderDraft context is required."
            )
        if not approved_po.approved:
            raise CredentialScopeError(
                f"Credential retrieval denied: PO {approved_po.po_id} is not approved."
            )
        if approved_po.supplier_id != supplier_id:
            raise CredentialScopeError(
                f"Credential retrieval denied: PO supplier {approved_po.supplier_id} "
                f"does not match requested supplier {supplier_id}."
            )

        ref = self.reference_for(supplier_id)
        try:
            return self._secrets[ref]
        except KeyError as exc:
            raise CredentialScopeError(f"Secret not found for reference: {ref}") from exc

    def redact(self, value: str) -> str:
        if not value:
            return REDACTED
        return REDACTED


class LiveOnePasswordAdapter:
    """Phase 2 scaffold for 1Password Connect / Service Accounts.

    Activate with ``ONEPASSWORD_BACKEND=live`` and ``OP_SERVICE_ACCOUNT_TOKEN``.
    """

    def __init__(
        self,
        service_account_token: str | None = None,
        vault_id: str = "procurement",
    ) -> None:
        self.service_account_token = service_account_token
        self.vault_id = vault_id

    def get_vendor_token(
        self,
        supplier_id: str,
        *,
        scope: str,
        approved_po: PurchaseOrderDraft | None = None,
    ) -> str:
        raise NotImplementedError(
            "LiveOnePasswordAdapter is a Phase 2 stub. "
            "Set ONEPASSWORD_BACKEND=local for Phase 1."
        )

    def redact(self, value: str) -> str:
        return REDACTED
