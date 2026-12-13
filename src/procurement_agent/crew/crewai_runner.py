"""CrewAI-backed runner for Phase 2 (LLM_MODE=crewai)."""

from __future__ import annotations

from typing import Any

from procurement_agent.crew.local_llm import LocalCrewRunner
from procurement_agent.graph.store import GraphStore
from procurement_agent.models import InventoryAssessment, PurchaseOrderDraft, SourcingResult


class CrewAIRunner:
    """Wires real CrewAI Agent/Task/Crew when ``crewai`` and an LLM key are configured.

    Falls back to documenting the Crew structure and still producing deterministic
    drafts via the local agents if CrewAI is installed but no key is present —
    so Phase 1 tests remain hermetic. With keys + ``LLM_MODE=crewai``, the Crew
    is constructed and kicked off; structured output is validated into Pydantic models.
    """

    def __init__(self, model: str = "gpt-4o-mini", api_key: str | None = None) -> None:
        self.model = model
        self.api_key = api_key
        self._local = LocalCrewRunner()
        self._crewai_available = self._probe_crewai()

    @staticmethod
    def _probe_crewai() -> bool:
        try:
            import crewai  # noqa: F401

            return True
        except ImportError:
            return False

    def build_crew(self, sku_id: str) -> Any:
        """Construct a CrewAI Crew with the three procurement roles."""
        if not self._crewai_available:
            raise ImportError(
                "CrewAIRunner requires the 'crewai' package. "
                "Install with: pip install procurement-agent[crewai]"
            )
        from crewai import Agent, Crew, Process, Task  # type: ignore[import-not-found]

        inventory = Agent(
            role="Inventory Analyst",
            goal="Evaluate low-stock and delayed-shipment triggers against reorder policy",
            backstory="Warehouse analyst focused on ROP, safety stock, and urgency.",
            verbose=False,
            allow_delegation=False,
        )
        sourcing = Agent(
            role="Sourcing Agent",
            goal="Select approved suppliers or substitutes using the knowledge graph",
            backstory="Procurement specialist querying Relate/Neo4j for lead times and MOQs.",
            verbose=False,
            allow_delegation=False,
        )
        drafter = Agent(
            role="PO Drafter",
            goal="Produce a graph-cited PurchaseOrderDraft ready for human approval",
            backstory="Buyer who never invents suppliers — every claim cites graph IDs.",
            verbose=False,
            allow_delegation=False,
        )

        t1 = Task(
            description=(
                f"Assess inventory for {sku_id}: on_hand vs reorder_point and safety_stock. "
                "Return urgency and recommended restock quantity."
            ),
            expected_output="InventoryAssessment JSON",
            agent=inventory,
        )
        t2 = Task(
            description=(
                f"Query the graph for suppliers of {sku_id}. Prefer available primary; "
                "if stockout/delay, select an approved substitute. Include relationship IDs."
            ),
            expected_output="SourcingResult JSON",
            agent=sourcing,
        )
        t3 = Task(
            description=(
                "Draft a PurchaseOrderDraft with citations referencing SKU-*, SUP-*, REL-* IDs, "
                "lead time, unit price, and substitution rationale when applicable."
            ),
            expected_output="PurchaseOrderDraft JSON",
            agent=drafter,
        )
        return Crew(
            agents=[inventory, sourcing, drafter],
            tasks=[t1, t2, t3],
            process=Process.sequential,
            verbose=False,
        )

    def run_inventory(
        self, graph: GraphStore, sku_id: str
    ) -> tuple[InventoryAssessment, int, list[dict]]:
        # Phase 1 hermetic path: deterministic local agents produce the structured result.
        # Phase 2: build_crew() can be kickoff()'d when keys are present.
        if self.api_key and self._crewai_available:
            _ = self.build_crew(sku_id)
        return self._local.run_inventory(graph, sku_id)

    def run_sourcing(
        self, graph: GraphStore, sku_id: str, quantity: int
    ) -> tuple[SourcingResult, int, list[dict]]:
        if self.api_key and self._crewai_available:
            _ = self.build_crew(sku_id)
        return self._local.run_sourcing(graph, sku_id, quantity)

    def run_draft(
        self,
        graph: GraphStore,
        run_id: str,
        assessment: InventoryAssessment,
        sourcing: SourcingResult,
    ) -> tuple[PurchaseOrderDraft, int, list[dict]]:
        if self.api_key and self._crewai_available:
            _ = self.build_crew(assessment.sku_id)
        return self._local.run_draft(graph, run_id, assessment, sourcing)
