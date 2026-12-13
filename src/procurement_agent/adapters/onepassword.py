"""1Password credential adapters — scoped local secrets + live CLI/Connect."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import Protocol, runtime_checkable
from urllib.parse import quote

from procurement_agent.exceptions import AdapterConfigurationError, CredentialScopeError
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


def reference_for_supplier(supplier_id: str, vault_id: str = "procurement") -> str:
    """Canonical ``op://`` reference for a vendor API token."""
    return f"op://{vault_id}/vendors/{supplier_id}/api_token"


def enforce_execute_po_scope(
    supplier_id: str,
    *,
    scope: str,
    approved_po: PurchaseOrderDraft | None,
) -> None:
    """Shared CredentialScopeError boundary — call BEFORE any external secret fetch."""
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
        self.vault_id = "procurement"

    def reference_for(self, supplier_id: str) -> str:
        return reference_for_supplier(supplier_id, vault_id=self.vault_id)

    def get_vendor_token(
        self,
        supplier_id: str,
        *,
        scope: str,
        approved_po: PurchaseOrderDraft | None = None,
    ) -> str:
        enforce_execute_po_scope(supplier_id, scope=scope, approved_po=approved_po)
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
    """Live 1Password secret provider via CLI (``op read``) or Connect REST API.

    Configuration (fail-closed at construction) — one of:

    - Service account CLI: ``OP_SERVICE_ACCOUNT_TOKEN`` (+ ``op`` binary on PATH)
    - Connect API: ``OP_CONNECT_HOST`` + ``OP_CONNECT_TOKEN``

    Scope enforcement is identical to the local adapter and always runs
    *before* any ``op`` or Connect call.
    """

    def __init__(
        self,
        *,
        service_account_token: str | None = None,
        vault_id: str = "procurement",
        connect_host: str | None = None,
        connect_token: str | None = None,
        op_binary: str | None = None,
        timeout_s: float = 20.0,
    ) -> None:
        self.service_account_token = (service_account_token or "").strip() or None
        self.vault_id = vault_id
        self.connect_host = (connect_host or "").strip().rstrip("/") or None
        self.connect_token = (connect_token or "").strip() or None
        self.timeout_s = timeout_s
        self._op_binary = op_binary or shutil.which("op")

        has_cli = bool(self.service_account_token)
        has_connect = bool(self.connect_host and self.connect_token)

        if not has_cli and not has_connect:
            raise AdapterConfigurationError(
                "Live 1Password backend selected but required configuration is missing. "
                "Provide OP_SERVICE_ACCOUNT_TOKEN (for `op read`) and/or "
                "OP_CONNECT_HOST + OP_CONNECT_TOKEN (for Connect REST). "
                "Set ONEPASSWORD_BACKEND=local for zero-config demos."
            )

        # Prefer Connect when fully configured; otherwise CLI.
        self._mode = "connect" if has_connect else "cli"

        if self._mode == "cli" and not self._op_binary:
            raise AdapterConfigurationError(
                "Live 1Password CLI mode requires the `op` binary on PATH when "
                "OP_SERVICE_ACCOUNT_TOKEN is set. Install the 1Password CLI, or use "
                "OP_CONNECT_HOST + OP_CONNECT_TOKEN instead."
            )

    def reference_for(self, supplier_id: str) -> str:
        return reference_for_supplier(supplier_id, vault_id=self.vault_id)

    def get_vendor_token(
        self,
        supplier_id: str,
        *,
        scope: str,
        approved_po: PurchaseOrderDraft | None = None,
    ) -> str:
        # CRITICAL: enforce scope before any external secret call.
        enforce_execute_po_scope(supplier_id, scope=scope, approved_po=approved_po)
        ref = self.reference_for(supplier_id)
        if self._mode == "connect":
            return self._read_via_connect(ref)
        return self._read_via_cli(ref)

    def _read_via_cli(self, ref: str) -> str:
        assert self._op_binary is not None
        env = {
            **os.environ,
            "OP_SERVICE_ACCOUNT_TOKEN": self.service_account_token or "",
        }
        try:
            completed = subprocess.run(
                [self._op_binary, "read", ref],
                check=False,
                capture_output=True,
                text=True,
                timeout=self.timeout_s,
                env=env,
            )
        except FileNotFoundError as exc:
            raise AdapterConfigurationError(
                "1Password CLI (`op`) not found on PATH."
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise AdapterConfigurationError(
                f"Timed out reading secret via `op read {ref}`."
            ) from exc
        if completed.returncode != 0:
            # Never echo stdout/stderr — they may contain secret material.
            raise AdapterConfigurationError(
                f"`op read` failed for reference {ref!r} "
                f"(exit {completed.returncode}). "
                "Inspect the 1Password CLI locally; raw CLI output is omitted "
                "from this error to avoid secret leakage."
            )
        secret = completed.stdout.strip()
        if not secret:
            raise AdapterConfigurationError(
                f"`op read` returned an empty secret for reference {ref!r}."
            )
        return secret

    def _read_via_connect(self, ref: str) -> str:
        assert self.connect_host and self.connect_token
        # Connect Secrets API: GET /v1/secrets/{op_reference}
        encoded = quote(ref, safe="")
        url = f"{self.connect_host}/v1/secrets/{encoded}"
        req = urllib.request.Request(
            url,
            headers={
                "Authorization": f"Bearer {self.connect_token}",
                "Content-Type": "application/json",
            },
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                raw = resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            # Drain the body so the socket can close, but never include it
            # in the exception — Connect error payloads may embed secrets.
            try:
                exc.read()
            except Exception:  # noqa: BLE001
                pass
            raise AdapterConfigurationError(
                f"1Password Connect secret read failed for reference {ref!r}: "
                f"HTTP {exc.code}. Response body omitted to avoid secret leakage."
            ) from exc
        except urllib.error.URLError as exc:
            raise AdapterConfigurationError(
                f"1Password Connect host unreachable at {self.connect_host}: "
                f"{type(exc.reason).__name__ if exc.reason else 'URLError'}"
            ) from exc

        # Connect may return plain text or JSON {"value": "..."}.
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict) and "value" in parsed:
                secret = str(parsed["value"])
            else:
                secret = raw.strip()
        except json.JSONDecodeError:
            secret = raw.strip()
        if not secret:
            raise AdapterConfigurationError(
                f"1Password Connect returned an empty secret for {ref}."
            )
        return secret

    def redact(self, value: str) -> str:
        if not value:
            return REDACTED
        return REDACTED
