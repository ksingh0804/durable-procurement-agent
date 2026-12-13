"""Graph lookups: suppliers, lead times, substitutes, decision history."""

from __future__ import annotations

from procurement_agent.graph.local import LocalGraphAdapter
from procurement_agent.models import DecisionRecord, utc_now


def test_sku_lookup(graph: LocalGraphAdapter) -> None:
    sku = graph.get_sku("SKU-WIDGET-100")
    assert sku.on_hand < sku.reorder_point
    assert sku.warehouse == "WH-EAST-01"


def test_list_skus_seeded(graph: LocalGraphAdapter) -> None:
    skus = graph.list_skus()
    assert 6 <= len(skus) <= 10
    ids = {s.id for s in skus}
    assert "SKU-WIDGET-100" in ids
    assert "SKU-GASKET-R12" in ids
    assert "SKU-BEARING-220" in ids


def test_primary_supplier_and_lead_times(graph: LocalGraphAdapter) -> None:
    options = graph.get_supplier_options("SKU-WIDGET-100")
    assert options
    primary_rel, primary_sup = options[0]
    assert primary_rel.role == "primary"
    assert primary_rel.supplier_id == "SUP-ACME-PARTS"
    assert primary_rel.lead_time_days == 7
    assert primary_rel.unit_cost == 4.25
    assert primary_rel.moq == 100
    assert primary_sup.reliability_score >= 0.9


def test_delayed_shipment_primary_unavailable(graph: LocalGraphAdapter) -> None:
    options = graph.get_supplier_options("SKU-BEARING-220")
    primary = next(rel for rel, _ in options if rel.role == "primary")
    assert primary.available is False
    assert primary.issue == "delayed_shipment"
    available = [rel for rel, _ in options if rel.available]
    assert any(rel.supplier_id == "SUP-PACIFIC-COMP" for rel in available)


def test_approved_vs_unapproved_substitutes(graph: LocalGraphAdapter) -> None:
    all_subs = graph.get_all_substitutes("SKU-GASKET-R12")
    approved = graph.get_approved_substitutes("SKU-GASKET-R12")
    assert any(not s.approved for s in all_subs)
    assert all(s.approved for s in approved)
    assert any(s.alternate_supplier_id == "SUP-NORDIC-SUPPLY" for s in approved)
    unapproved_ids = {s.id for s in all_subs if not s.approved}
    assert "SUB-GASKET-UNAPPROVED" in unapproved_ids


def test_decision_history_logging(graph: LocalGraphAdapter) -> None:
    prior = graph.list_decisions("SKU-FILTER-HEPA")
    assert prior
    assert prior[0].supplier_id == "SUP-RAPID-SOURCE"

    decision = DecisionRecord(
        id="DEC-TEST-001",
        sku_id="SKU-WIDGET-100",
        supplier_id="SUP-ACME-PARTS",
        relationship_id="REL-WIDGET-ACME",
        quantity=150,
        unit_cost=4.25,
        rationale="pytest decision",
        status="drafted",
        created_at=utc_now(),
        citations=["SKU-WIDGET-100", "SUP-ACME-PARTS", "REL-WIDGET-ACME"],
    )
    graph.persist_decision(decision)
    logged = graph.list_decisions("SKU-WIDGET-100")
    assert any(d.id == "DEC-TEST-001" for d in logged)
