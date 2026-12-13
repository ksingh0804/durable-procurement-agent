"""Deterministic local multi-agent execution (LLM_MODE=local)."""

from __future__ import annotations

from procurement_agent.crew.agents import InventoryAnalyst, PODrafter, SourcingAgent
from procurement_agent.graph.store import GraphStore
from procurement_agent.models import InventoryAssessment, PurchaseOrderDraft, SourcingResult


class LocalCrewRunner:
    """Runs the three agent roles without any external LLM API."""

    def __init__(self) -> None:
        self.inventory = InventoryAnalyst()
        self.sourcing = SourcingAgent()
        self.drafter = PODrafter()

    def run_inventory(
        self, graph: GraphStore, sku_id: str
    ) -> tuple[InventoryAssessment, int, list[dict]]:
        assessment, tokens = self.inventory.assess(graph, sku_id)
        tool_calls = [
            {
                "tool": "graph.get_sku",
                "args": {"sku_id": sku_id},
                "agent": InventoryAnalyst.ROLE,
            }
        ]
        return assessment, tokens, tool_calls

    def run_sourcing(
        self, graph: GraphStore, sku_id: str, quantity: int
    ) -> tuple[SourcingResult, int, list[dict]]:
        result, tokens = self.sourcing.source(graph, sku_id, quantity)
        tool_calls = [
            {
                "tool": "graph.get_supplier_options",
                "args": {"sku_id": sku_id},
                "agent": SourcingAgent.ROLE,
            },
            {
                "tool": "graph.get_approved_substitutes",
                "args": {"sku_id": sku_id},
                "agent": SourcingAgent.ROLE,
            },
        ]
        return result, tokens, tool_calls

    def run_draft(
        self,
        graph: GraphStore,
        run_id: str,
        assessment: InventoryAssessment,
        sourcing: SourcingResult,
    ) -> tuple[PurchaseOrderDraft, int, list[dict]]:
        draft, tokens = self.drafter.draft(graph, run_id, assessment, sourcing)
        tool_calls = [
            {
                "tool": "graph.get_sku",
                "args": {"sku_id": assessment.sku_id},
                "agent": PODrafter.ROLE,
            },
            {
                "tool": "po.generate",
                "args": {"run_id": run_id, "citations": draft.citations},
                "agent": PODrafter.ROLE,
            },
        ]
        return draft, tokens, tool_calls
