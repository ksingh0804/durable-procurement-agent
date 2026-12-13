"""Mock vendor submission client for Phase 1 local demos."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

from procurement_agent.exceptions import CredentialScopeError
from procurement_agent.models import PurchaseOrderDraft, VendorReceipt


class VendorClient:
    """Validates a scoped vendor token and returns a realistic PO confirmation."""

    def __init__(self, known_tokens: dict[str, str] | None = None) -> None:
        # Map supplier_id -> expected token value for local validation.
        self._known_tokens = known_tokens or {}

    def register_token(self, supplier_id: str, token: str) -> None:
        self._known_tokens[supplier_id] = token

    def submit_po(
        self,
        draft: PurchaseOrderDraft,
        *,
        api_token: str,
    ) -> VendorReceipt:
        if not draft.approved:
            raise CredentialScopeError(
                f"Vendor submission rejected: PO {draft.po_id} is not approved."
            )
        expected = self._known_tokens.get(draft.supplier_id)
        if expected is not None and api_token != expected:
            raise CredentialScopeError(
                f"Vendor API rejected token for supplier {draft.supplier_id}."
            )
        if not api_token or api_token.startswith("***"):
            raise CredentialScopeError("Vendor API rejected empty/redacted token.")

        ship = datetime.now(timezone.utc) + timedelta(days=draft.lead_time_days)
        return VendorReceipt(
            confirmation_id=f"VND-{uuid4().hex[:10].upper()}",
            po_id=draft.po_id,
            supplier_id=draft.supplier_id,
            status="accepted",
            accepted_quantity=draft.quantity,
            estimated_ship_date=ship.date().isoformat(),
            message=(
                f"PO {draft.po_id} accepted by {draft.supplier_name} "
                f"for {draft.quantity} x {draft.sku_id}."
            ),
        )
