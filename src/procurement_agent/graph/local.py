"""Local in-memory/JSON GraphStore — Phase 1 default when Neo4j is unavailable."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

from procurement_agent.exceptions import GraphLookupError
from procurement_agent.models import (
    DecisionRecord,
    SKURecord,
    SubstituteRecord,
    SupplierRecord,
    SupplyRelationship,
)


class LocalGraphAdapter:
    """Embedded graph seeded from ``data/seed_graph.json``."""

    def __init__(
        self,
        seed_path: Path | str | None = None,
        data: dict[str, Any] | None = None,
    ) -> None:
        if data is not None:
            payload = deepcopy(data)
        else:
            path = Path(seed_path) if seed_path else Path("data/seed_graph.json")
            if not path.exists():
                raise FileNotFoundError(f"Seed graph not found: {path}")
            payload = json.loads(path.read_text(encoding="utf-8"))
        self._skus: dict[str, SKURecord] = {
            item["id"]: SKURecord.model_validate(item) for item in payload.get("skus", [])
        }
        self._suppliers: dict[str, SupplierRecord] = {
            item["id"]: SupplierRecord.model_validate(item)
            for item in payload.get("suppliers", [])
        }
        self._relationships: dict[str, SupplyRelationship] = {
            item["id"]: SupplyRelationship.model_validate(item)
            for item in payload.get("supply_relationships", [])
        }
        self._substitutes: dict[str, SubstituteRecord] = {
            item["id"]: SubstituteRecord.model_validate(item)
            for item in payload.get("substitutes", [])
        }
        self._decisions: dict[str, DecisionRecord] = {
            item["id"]: DecisionRecord.model_validate(item)
            for item in payload.get("decisions", [])
        }

    def get_sku(self, sku_id: str) -> SKURecord:
        try:
            return self._skus[sku_id]
        except KeyError as exc:
            raise GraphLookupError(f"SKU not found: {sku_id}") from exc

    def list_skus(self) -> list[SKURecord]:
        return list(self._skus.values())

    def get_supplier(self, supplier_id: str) -> SupplierRecord:
        try:
            return self._suppliers[supplier_id]
        except KeyError as exc:
            raise GraphLookupError(f"Supplier not found: {supplier_id}") from exc

    def get_supplier_options(
        self, sku_id: str
    ) -> list[tuple[SupplyRelationship, SupplierRecord]]:
        self.get_sku(sku_id)  # validate exists
        options: list[tuple[SupplyRelationship, SupplierRecord]] = []
        for rel in self._relationships.values():
            if rel.sku_id == sku_id:
                options.append((rel, self.get_supplier(rel.supplier_id)))
        options.sort(
            key=lambda pair: (
                0 if pair[0].role == "primary" else 1,
                pair[0].lead_time_days,
            )
        )
        return options

    def get_approved_substitutes(self, sku_id: str) -> list[SubstituteRecord]:
        return [s for s in self.get_all_substitutes(sku_id) if s.approved]

    def get_all_substitutes(self, sku_id: str) -> list[SubstituteRecord]:
        self.get_sku(sku_id)
        return [s for s in self._substitutes.values() if s.sku_id == sku_id]

    def get_relationship(self, relationship_id: str) -> SupplyRelationship:
        try:
            return self._relationships[relationship_id]
        except KeyError as exc:
            raise GraphLookupError(f"Relationship not found: {relationship_id}") from exc

    def persist_decision(self, decision: DecisionRecord) -> DecisionRecord:
        self._decisions[decision.id] = decision
        return decision

    def list_decisions(self, sku_id: str | None = None) -> list[DecisionRecord]:
        decisions = list(self._decisions.values())
        if sku_id is not None:
            decisions = [d for d in decisions if d.sku_id == sku_id]
        return sorted(decisions, key=lambda d: d.created_at)

    def to_dict(self) -> dict[str, Any]:
        return {
            "skus": [s.model_dump(mode="json") for s in self._skus.values()],
            "suppliers": [s.model_dump(mode="json") for s in self._suppliers.values()],
            "supply_relationships": [
                r.model_dump(mode="json") for r in self._relationships.values()
            ],
            "substitutes": [s.model_dump(mode="json") for s in self._substitutes.values()],
            "decisions": [d.model_dump(mode="json") for d in self._decisions.values()],
        }
