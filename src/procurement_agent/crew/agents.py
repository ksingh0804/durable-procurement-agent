"""Multi-agent roles: Inventory Analyst, Sourcing Agent, PO Drafter."""

from __future__ import annotations

from uuid import uuid4

from procurement_agent.exceptions import GraphLookupError, WorkflowStateError
from procurement_agent.graph.store import GraphStore
from procurement_agent.models import (
    InventoryAssessment,
    PurchaseOrderDraft,
    SourcingOption,
    SourcingResult,
)


class InventoryAnalyst:
    """Evaluates low-stock / delayed-shipment triggers against ROP & safety stock."""

    ROLE = "inventory_analyst"
    TOKENS_PER_CALL = 120

    def assess(self, graph: GraphStore, sku_id: str) -> tuple[InventoryAssessment, int]:
        sku = graph.get_sku(sku_id)
        deficit = max(0, sku.reorder_point - sku.on_hand)
        # Restock toward max_stock, at least covering safety stock gap.
        target = max(sku.safety_stock + deficit, sku.reorder_point - sku.on_hand)
        recommended = max(0, min(sku.max_stock - sku.on_hand, max(target, deficit)))

        reasons: list[str] = []
        if sku.on_hand <= 0 or sku.status == "stockout":
            reasons.append("stockout")
        elif sku.on_hand < sku.safety_stock:
            reasons.append("below_safety_stock")
        elif sku.on_hand < sku.reorder_point:
            reasons.append("below_reorder_point")

        if sku.primary_supplier_issue:
            reasons.append(sku.primary_supplier_issue)

        needs_restock = bool(reasons) or sku.on_hand < sku.reorder_point
        if not needs_restock:
            reasons.append("within_policy")

        assessment = InventoryAssessment(
            sku_id=sku.id,
            on_hand=sku.on_hand,
            reorder_point=sku.reorder_point,
            safety_stock=sku.safety_stock,
            deficit=deficit,
            recommended_qty=recommended if needs_restock else 0,
            urgency=sku.urgency if needs_restock else "none",
            trigger_reason=",".join(reasons),
            needs_restock=needs_restock,
            citations=[
                sku.id,
                (
                    f"WH-{sku.warehouse}"
                    if not sku.warehouse.startswith("WH-")
                    else sku.warehouse
                ),
            ],
        )
        # Prefer exact warehouse id citation from seed data.
        assessment.citations = [sku.id, sku.warehouse]
        return assessment, self.TOKENS_PER_CALL


class SourcingAgent:
    """Queries GraphStore for approved suppliers, lead times, pricing, substitutes."""

    ROLE = "sourcing_agent"
    TOKENS_PER_CALL = 180

    def source(
        self,
        graph: GraphStore,
        sku_id: str,
        quantity: int,
    ) -> tuple[SourcingResult, int]:
        sku = graph.get_sku(sku_id)
        options = graph.get_supplier_options(sku_id)
        if not options:
            raise GraphLookupError(f"No supplier options for SKU {sku_id}")

        primary_issue = sku.primary_supplier_issue
        available: list[SourcingOption] = []
        unavailable_primary: SourcingOption | None = None

        for rel, supplier in options:
            option = SourcingOption(
                relationship_id=rel.id,
                supplier_id=supplier.id,
                supplier_name=supplier.name,
                unit_cost=rel.unit_cost,
                lead_time_days=rel.lead_time_days,
                moq=rel.moq,
                reliability_score=supplier.reliability_score,
                available=rel.available,
                role=rel.role,
                citations=[sku.id, supplier.id, rel.id],
            )
            if rel.role == "primary" and not rel.available:
                unavailable_primary = option
                primary_issue = rel.issue or primary_issue or "unavailable"
            if rel.available:
                available.append(option)

        used_substitute = False
        substitute_rationale: str | None = None
        selected: SourcingOption | None = None

        # Prefer available primary.
        for opt in available:
            if opt.role == "primary":
                selected = opt
                break

        # If primary unavailable / delayed / stockout → approved substitute supplier.
        if selected is None:
            approved_subs = graph.get_approved_substitutes(sku_id)
            for sub in approved_subs:
                alt_supplier = sub.alternate_supplier_id
                if not alt_supplier:
                    continue
                for opt in available:
                    if opt.supplier_id == alt_supplier:
                        selected = opt.model_copy(
                            update={
                                "is_substitute": True,
                                "substitute_rationale": sub.rationale,
                                "citations": list(
                                    dict.fromkeys(
                                        opt.citations + [sub.id, sub.edge_id]
                                    )
                                ),
                            }
                        )
                        used_substitute = True
                        substitute_rationale = sub.rationale
                        break
                if selected:
                    break

        # Fallback: best available by reliability then lead time.
        if selected is None:
            if not available:
                raise GraphLookupError(
                    f"No available suppliers for {sku_id}"
                    + (f" (primary issue: {primary_issue})" if primary_issue else "")
                )
            ranked = sorted(
                available,
                key=lambda o: (-o.reliability_score, o.lead_time_days, o.unit_cost),
            )
            selected = ranked[0]
            if unavailable_primary is not None:
                used_substitute = True
                substitute_rationale = (
                    f"Primary supplier unavailable ({primary_issue}); "
                    f"selected {selected.supplier_id}"
                )
                selected = selected.model_copy(
                    update={
                        "is_substitute": True,
                        "substitute_rationale": substitute_rationale,
                    }
                )

        # Ensure quantity meets MOQ.
        order_qty = max(quantity, selected.moq)

        citations = list(
            dict.fromkeys(
                [sku.id, selected.supplier_id, selected.relationship_id]
                + selected.citations
            )
        )
        rationale_parts = [
            (
                f"Selected {selected.supplier_name} ({selected.supplier_id}) "
                f"via {selected.relationship_id}"
            ),
            (
                f"unit_cost={selected.unit_cost}, "
                f"lead_time_days={selected.lead_time_days}, moq={selected.moq}"
            ),
            f"order_qty={order_qty}",
        ]
        if used_substitute:
            rationale_parts.append(
                f"substitution: {substitute_rationale or selected.substitute_rationale}"
            )
            if primary_issue:
                rationale_parts.append(f"primary_issue={primary_issue}")

        alternatives = [o for o in available if o.relationship_id != selected.relationship_id]

        result = SourcingResult(
            sku_id=sku_id,
            selected=selected,
            alternatives=alternatives,
            used_substitute=used_substitute,
            primary_issue=primary_issue,
            rationale="; ".join(rationale_parts),
            citations=citations,
        )
        # Attach resolved qty onto selected via a small convention in citations metadata
        # (quantity is finalized by PO Drafter using assessment + MOQ).
        _ = order_qty
        return result, self.TOKENS_PER_CALL


class PODrafter:
    """Generates a structured PurchaseOrderDraft with graph citations."""

    ROLE = "po_drafter"
    TOKENS_PER_CALL = 150

    def draft(
        self,
        graph: GraphStore,
        run_id: str,
        assessment: InventoryAssessment,
        sourcing: SourcingResult,
    ) -> tuple[PurchaseOrderDraft, int]:
        sku = graph.get_sku(assessment.sku_id)
        selected = sourcing.selected
        # MOQ floor applies only when restock is actually needed.
        if not assessment.needs_restock or assessment.recommended_qty <= 0:
            raise WorkflowStateError(
                f"Cannot draft PO for {assessment.sku_id}: needs_restock="
                f"{assessment.needs_restock}, recommended_qty={assessment.recommended_qty}. "
                "Healthy-stock SKUs must terminate as NO_RESTOCK without a PO."
            )
        quantity = max(assessment.recommended_qty, selected.moq)

        citations = list(
            dict.fromkeys(
                [
                    sku.id,
                    selected.supplier_id,
                    selected.relationship_id,
                    *assessment.citations,
                    *sourcing.citations,
                    *selected.citations,
                ]
            )
        )
        # Ensure relationship lead-time / unit-price edges are cited explicitly.
        citations.append(f"lead_time:{selected.relationship_id}:{selected.lead_time_days}d")
        citations.append(f"unit_price:{selected.relationship_id}:{selected.unit_cost}")

        draft = PurchaseOrderDraft(
            po_id=f"PO-{uuid4().hex[:8].upper()}",
            run_id=run_id,
            sku_id=sku.id,
            sku_name=sku.name,
            supplier_id=selected.supplier_id,
            supplier_name=selected.supplier_name,
            relationship_id=selected.relationship_id,
            quantity=quantity,
            unit_cost=selected.unit_cost,
            currency="USD",
            lead_time_days=selected.lead_time_days,
            total_cost=round(quantity * selected.unit_cost, 2),
            warehouse=sku.warehouse,
            urgency=assessment.urgency,
            rationale=sourcing.rationale,
            substitution_rationale=selected.substitute_rationale
            if sourcing.used_substitute
            else None,
            citations=citations,
        )
        return draft, self.TOKENS_PER_CALL
