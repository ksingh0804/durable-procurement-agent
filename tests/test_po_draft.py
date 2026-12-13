"""Graph-grounded PO generation with verified citations."""

from __future__ import annotations

from procurement_agent.crew.agents import InventoryAnalyst, PODrafter, SourcingAgent
from procurement_agent.graph.local import LocalGraphAdapter


def test_po_draft_citations_reference_graph_ids(graph: LocalGraphAdapter) -> None:
    assessment, _ = InventoryAnalyst().assess(graph, "SKU-WIDGET-100")
    sourcing, _ = SourcingAgent().source(graph, "SKU-WIDGET-100", assessment.recommended_qty)
    draft, _ = PODrafter().draft(graph, "run-test", assessment, sourcing)

    assert draft.citations
    assert "SKU-WIDGET-100" in draft.citations
    assert draft.supplier_id in draft.citations
    assert draft.relationship_id in draft.citations
    assert any(c.startswith("lead_time:") for c in draft.citations)
    assert any(c.startswith("unit_price:") for c in draft.citations)
    # Selected primary Acme for widget (available).
    assert draft.supplier_id == "SUP-ACME-PARTS"
    assert draft.relationship_id == "REL-WIDGET-ACME"
    assert draft.quantity >= graph.get_relationship("REL-WIDGET-ACME").moq
    assert draft.total_cost == round(draft.quantity * draft.unit_cost, 2)


def test_substitute_selected_on_primary_stockout(graph: LocalGraphAdapter) -> None:
    assessment, _ = InventoryAnalyst().assess(graph, "SKU-GASKET-R12")
    assert assessment.needs_restock
    sourcing, _ = SourcingAgent().source(graph, "SKU-GASKET-R12", assessment.recommended_qty)
    assert sourcing.used_substitute is True
    assert sourcing.primary_issue == "stockout"
    # Approved substitute prefers Nordic over unapproved Budget path via substitute edge.
    assert sourcing.selected.supplier_id == "SUP-NORDIC-SUPPLY"
    draft, _ = PODrafter().draft(graph, "run-gasket", assessment, sourcing)
    assert draft.substitution_rationale
    assert "SUB-GASKET-ALT" in draft.citations or "REL-SUB-GASKET-NORDIC" in draft.citations


def test_substitute_on_delayed_shipment(graph: LocalGraphAdapter) -> None:
    assessment, _ = InventoryAnalyst().assess(graph, "SKU-BEARING-220")
    sourcing, _ = SourcingAgent().source(graph, "SKU-BEARING-220", assessment.recommended_qty)
    assert sourcing.used_substitute is True
    assert sourcing.selected.supplier_id == "SUP-PACIFIC-COMP"
    assert "REL-BEARING-PACIFIC" == sourcing.selected.relationship_id
