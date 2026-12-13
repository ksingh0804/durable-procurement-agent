"""Neo4j / Relate-compatible GraphStore for Phase 2 live backends."""

from __future__ import annotations

import json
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


class Neo4jGraphAdapter:
    """Bolt-driver GraphStore ready for Relate by Neo4j (Phase 2).

    Requires the optional ``neo4j`` extra: ``pip install procurement-agent[neo4j]``.
    Activate with ``GRAPH_BACKEND=neo4j`` plus URI/credentials in the environment.
    """

    def __init__(
        self,
        uri: str,
        user: str,
        password: str,
        database: str = "neo4j",
        seed_path: Path | str | None = None,
        auto_seed: bool = False,
    ) -> None:
        try:
            from neo4j import GraphDatabase  # type: ignore[import-not-found]
        except ImportError as exc:  # pragma: no cover - optional dependency
            raise ImportError(
                "Neo4jGraphAdapter requires the 'neo4j' package. "
                "Install with: pip install procurement-agent[neo4j]"
            ) from exc

        self._database = database
        self._driver = GraphDatabase.driver(uri, auth=(user, password))
        self._seed_path = Path(seed_path) if seed_path else None
        if auto_seed and self._seed_path:
            self.seed_from_json(self._seed_path)

    def close(self) -> None:
        self._driver.close()

    def _run(self, query: str, **params: Any) -> list[dict[str, Any]]:
        with self._driver.session(database=self._database) as session:
            result = session.run(query, **params)
            return [dict(record) for record in result]

    def seed_from_json(self, path: Path | str) -> None:
        """Upsert seed graph nodes/edges via Cypher (Phase 2 helper)."""
        payload = json.loads(Path(path).read_text(encoding="utf-8"))

        for sku in payload.get("skus", []):
            self._run(
                """
                MERGE (s:SKU {id: $id})
                SET s += $props
                """,
                id=sku["id"],
                props={k: v for k, v in sku.items() if k != "id"},
            )

        for supplier in payload.get("suppliers", []):
            self._run(
                """
                MERGE (sup:Supplier {id: $id})
                SET sup += $props
                """,
                id=supplier["id"],
                props={k: v for k, v in supplier.items() if k != "id"},
            )

        for rel in payload.get("supply_relationships", []):
            self._run(
                """
                MATCH (s:SKU {id: $sku_id})
                MATCH (sup:Supplier {id: $supplier_id})
                MERGE (s)-[r:SUPPLIED_BY {id: $id}]->(sup)
                SET r += $props
                """,
                id=rel["id"],
                sku_id=rel["sku_id"],
                supplier_id=rel["supplier_id"],
                props={
                    k: v
                    for k, v in rel.items()
                    if k not in {"id", "sku_id", "supplier_id"}
                },
            )

        for sub in payload.get("substitutes", []):
            self._run(
                """
                MATCH (s:SKU {id: $sku_id})
                MATCH (alt:SKU {id: $substitute_sku_id})
                MERGE (s)-[r:SUBSTITUTE {id: $id}]->(alt)
                SET r += $props
                """,
                id=sub["id"],
                sku_id=sub["sku_id"],
                substitute_sku_id=sub["substitute_sku_id"],
                props={
                    k: v
                    for k, v in sub.items()
                    if k not in {"id", "sku_id", "substitute_sku_id"}
                },
            )

        for decision in payload.get("decisions", []):
            self.persist_decision(DecisionRecord.model_validate(decision))

    def get_sku(self, sku_id: str) -> SKURecord:
        rows = self._run(
            "MATCH (s:SKU {id: $id}) RETURN s {. *} AS props",
            id=sku_id,
        )
        if not rows:
            raise GraphLookupError(f"SKU not found: {sku_id}")
        props = dict(rows[0]["props"])
        props["id"] = sku_id
        return SKURecord.model_validate(props)

    def list_skus(self) -> list[SKURecord]:
        rows = self._run("MATCH (s:SKU) RETURN s {. *} AS props, s.id AS id")
        results: list[SKURecord] = []
        for row in rows:
            props = dict(row["props"])
            props["id"] = row["id"]
            results.append(SKURecord.model_validate(props))
        return results

    def get_supplier(self, supplier_id: str) -> SupplierRecord:
        rows = self._run(
            "MATCH (sup:Supplier {id: $id}) RETURN sup {. *} AS props",
            id=supplier_id,
        )
        if not rows:
            raise GraphLookupError(f"Supplier not found: {supplier_id}")
        props = dict(rows[0]["props"])
        props["id"] = supplier_id
        return SupplierRecord.model_validate(props)

    def get_supplier_options(
        self, sku_id: str
    ) -> list[tuple[SupplyRelationship, SupplierRecord]]:
        self.get_sku(sku_id)
        rows = self._run(
            """
            MATCH (s:SKU {id: $sku_id})-[r:SUPPLIED_BY]->(sup:Supplier)
            RETURN r {. *} AS rel, r.id AS rel_id, s.id AS sku_id,
                   sup {. *} AS supplier, sup.id AS supplier_id
            ORDER BY CASE r.role WHEN 'primary' THEN 0 ELSE 1 END, r.lead_time_days
            """,
            sku_id=sku_id,
        )
        options: list[tuple[SupplyRelationship, SupplierRecord]] = []
        for row in rows:
            rel_props = dict(row["rel"])
            rel_props.update(
                {
                    "id": row["rel_id"],
                    "sku_id": row["sku_id"],
                    "supplier_id": row["supplier_id"],
                }
            )
            sup_props = dict(row["supplier"])
            sup_props["id"] = row["supplier_id"]
            options.append(
                (
                    SupplyRelationship.model_validate(rel_props),
                    SupplierRecord.model_validate(sup_props),
                )
            )
        return options

    def get_approved_substitutes(self, sku_id: str) -> list[SubstituteRecord]:
        return [s for s in self.get_all_substitutes(sku_id) if s.approved]

    def get_all_substitutes(self, sku_id: str) -> list[SubstituteRecord]:
        self.get_sku(sku_id)
        rows = self._run(
            """
            MATCH (s:SKU {id: $sku_id})-[r:SUBSTITUTE]->(alt:SKU)
            RETURN r {. *} AS props, r.id AS id, s.id AS sku_id, alt.id AS substitute_sku_id
            """,
            sku_id=sku_id,
        )
        results: list[SubstituteRecord] = []
        for row in rows:
            props = dict(row["props"])
            props.update(
                {
                    "id": row["id"],
                    "sku_id": row["sku_id"],
                    "substitute_sku_id": row["substitute_sku_id"],
                }
            )
            results.append(SubstituteRecord.model_validate(props))
        return results

    def get_relationship(self, relationship_id: str) -> SupplyRelationship:
        rows = self._run(
            """
            MATCH (s:SKU)-[r:SUPPLIED_BY {id: $id}]->(sup:Supplier)
            RETURN r {. *} AS props, r.id AS id, s.id AS sku_id, sup.id AS supplier_id
            """,
            id=relationship_id,
        )
        if not rows:
            raise GraphLookupError(f"Relationship not found: {relationship_id}")
        props = dict(rows[0]["props"])
        props.update(
            {
                "id": rows[0]["id"],
                "sku_id": rows[0]["sku_id"],
                "supplier_id": rows[0]["supplier_id"],
            }
        )
        return SupplyRelationship.model_validate(props)

    def persist_decision(self, decision: DecisionRecord) -> DecisionRecord:
        payload = decision.model_dump(mode="json")
        self._run(
            """
            MERGE (d:DecisionRecord {id: $id})
            SET d += $props
            WITH d
            MATCH (s:SKU {id: $sku_id})
            MERGE (d)-[:FOR_SKU]->(s)
            WITH d
            MATCH (sup:Supplier {id: $supplier_id})
            MERGE (d)-[:FROM_SUPPLIER]->(sup)
            """,
            id=decision.id,
            sku_id=decision.sku_id,
            supplier_id=decision.supplier_id,
            props={k: v for k, v in payload.items() if k != "id"},
        )
        return decision

    def list_decisions(self, sku_id: str | None = None) -> list[DecisionRecord]:
        if sku_id:
            rows = self._run(
                """
                MATCH (d:DecisionRecord)-[:FOR_SKU]->(s:SKU {id: $sku_id})
                RETURN d {. *} AS props, d.id AS id
                ORDER BY d.created_at
                """,
                sku_id=sku_id,
            )
        else:
            rows = self._run(
                """
                MATCH (d:DecisionRecord)
                RETURN d {. *} AS props, d.id AS id
                ORDER BY d.created_at
                """
            )
        results: list[DecisionRecord] = []
        for row in rows:
            props = dict(row["props"])
            props["id"] = row["id"]
            results.append(DecisionRecord.model_validate(props))
        return results
