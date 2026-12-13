"""GraphStore interface — swappable between local JSON and Neo4j/Relate."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from procurement_agent.models import (
    DecisionRecord,
    SKURecord,
    SubstituteRecord,
    SupplierRecord,
    SupplyRelationship,
)


@runtime_checkable
class GraphStore(Protocol):
    """Relate-compatible graph operations used by sourcing agents."""

    def get_sku(self, sku_id: str) -> SKURecord:
        """Look up a SKU node by ID."""
        ...

    def list_skus(self) -> list[SKURecord]:
        """Return all SKU nodes."""
        ...

    def get_supplier(self, supplier_id: str) -> SupplierRecord:
        """Look up a supplier node by ID."""
        ...

    def get_supplier_options(self, sku_id: str) -> list[tuple[SupplyRelationship, SupplierRecord]]:
        """Return supply relationships with lead times, unit costs, MOQ, reliability."""
        ...

    def get_approved_substitutes(self, sku_id: str) -> list[SubstituteRecord]:
        """Return approved substitute edges for a SKU."""
        ...

    def get_all_substitutes(self, sku_id: str) -> list[SubstituteRecord]:
        """Return all substitute edges (approved and unapproved) for a SKU."""
        ...

    def get_relationship(self, relationship_id: str) -> SupplyRelationship:
        """Look up a supply relationship edge by ID."""
        ...

    def persist_decision(self, decision: DecisionRecord) -> DecisionRecord:
        """Persist a DecisionRecord node linked to SKU/supplier/relationship."""
        ...

    def list_decisions(self, sku_id: str | None = None) -> list[DecisionRecord]:
        """Return prior decision history, optionally filtered by SKU."""
        ...
