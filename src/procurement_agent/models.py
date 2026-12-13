"""Shared Pydantic models for the procurement agent."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, field_validator


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class WorkflowStep(str, Enum):
    DETECT_LOW_STOCK = "detect_low_stock"
    GRAPH_SOURCING = "graph_sourcing"
    DRAFT_PO = "draft_po"
    AWAIT_APPROVAL = "await_approval"
    EXECUTE_PO = "execute_po"


WORKFLOW_STEPS: tuple[WorkflowStep, ...] = (
    WorkflowStep.DETECT_LOW_STOCK,
    WorkflowStep.GRAPH_SOURCING,
    WorkflowStep.DRAFT_PO,
    WorkflowStep.AWAIT_APPROVAL,
    WorkflowStep.EXECUTE_PO,
)

# Steps that can be used with --crash-after (await_approval is a pause, not crashable).
CRASHABLE_STEPS: tuple[WorkflowStep, ...] = (
    WorkflowStep.DETECT_LOW_STOCK,
    WorkflowStep.GRAPH_SOURCING,
    WorkflowStep.DRAFT_PO,
    WorkflowStep.EXECUTE_PO,
)


class RunStatus(str, Enum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    WAITING_APPROVAL = "WAITING_APPROVAL"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    COMPLETED = "COMPLETED"
    CRASHED = "CRASHED"
    FAILED = "FAILED"
    NO_RESTOCK = "NO_RESTOCK"


class SpanStatus(str, Enum):
    COMPLETED = "completed"
    SKIPPED_FROM_CHECKPOINT = "skipped_from_checkpoint"
    CRASHED = "crashed"
    PAUSED = "paused"
    REJECTED = "rejected"
    STARTED = "started"
    NO_RESTOCK = "no_restock"


class SKURecord(BaseModel):
    id: str
    name: str
    category: str
    unit: str = "each"
    on_hand: int
    reorder_point: int
    safety_stock: int
    max_stock: int
    warehouse: str
    status: str = "ok"
    urgency: str = "none"
    primary_supplier_issue: str | None = None


class SupplierRecord(BaseModel):
    id: str
    name: str
    region: str
    reliability_score: float
    payment_terms: str = "Net30"


class SupplyRelationship(BaseModel):
    id: str
    sku_id: str
    supplier_id: str
    role: str
    unit_cost: float
    currency: str = "USD"
    lead_time_days: int
    moq: int
    available: bool = True
    issue: str | None = None


class SubstituteRecord(BaseModel):
    id: str
    sku_id: str
    substitute_sku_id: str
    approved: bool
    rationale: str
    edge_id: str
    alternate_supplier_id: str | None = None


class DecisionRecord(BaseModel):
    id: str
    sku_id: str
    supplier_id: str
    relationship_id: str
    quantity: int
    unit_cost: float
    rationale: str
    approver: str | None = None
    status: str = "drafted"
    created_at: datetime = Field(default_factory=utc_now)
    citations: list[str] = Field(default_factory=list)
    run_id: str | None = None


class InventoryAssessment(BaseModel):
    sku_id: str
    on_hand: int
    reorder_point: int
    safety_stock: int
    deficit: int
    recommended_qty: int
    urgency: str
    trigger_reason: str
    needs_restock: bool
    citations: list[str] = Field(default_factory=list)


class SourcingOption(BaseModel):
    relationship_id: str
    supplier_id: str
    supplier_name: str
    unit_cost: float
    lead_time_days: int
    moq: int
    reliability_score: float
    available: bool
    role: str
    is_substitute: bool = False
    substitute_rationale: str | None = None
    citations: list[str] = Field(default_factory=list)


class SourcingResult(BaseModel):
    sku_id: str
    selected: SourcingOption
    alternatives: list[SourcingOption] = Field(default_factory=list)
    used_substitute: bool = False
    primary_issue: str | None = None
    rationale: str
    citations: list[str] = Field(default_factory=list)


class PurchaseOrderDraft(BaseModel):
    """Structured PO draft with explicit graph citations."""

    po_id: str
    run_id: str
    sku_id: str
    sku_name: str
    supplier_id: str
    supplier_name: str
    relationship_id: str
    quantity: int
    unit_cost: float
    currency: str = "USD"
    lead_time_days: int
    total_cost: float
    warehouse: str
    urgency: str
    rationale: str
    substitution_rationale: str | None = None
    citations: list[str] = Field(
        ...,
        description="Exact graph node/edge IDs grounding this draft",
        min_length=1,
    )
    created_at: datetime = Field(default_factory=utc_now)
    approved: bool = False
    approver: str | None = None
    approved_at: datetime | None = None

    @field_validator("citations")
    @classmethod
    def _non_empty_citations(cls, value: list[str]) -> list[str]:
        cleaned = [c.strip() for c in value if c and c.strip()]
        if not cleaned:
            raise ValueError("PurchaseOrderDraft requires at least one graph citation")
        return cleaned


class VendorReceipt(BaseModel):
    confirmation_id: str
    po_id: str
    supplier_id: str
    status: str
    accepted_quantity: int
    estimated_ship_date: str
    message: str


class TraceSpan(BaseModel):
    run_id: str
    step_name: str
    attempt: int = 1
    status: SpanStatus
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    latency_ms: float = 0.0
    tokens_used: int = 0
    message: str | None = None
    timestamp: datetime = Field(default_factory=utc_now)
    metadata: dict[str, Any] = Field(default_factory=dict)


class RecoverySummary(BaseModel):
    run_id: str
    completed_before_crash: list[str]
    executed_after_resume: list[str]
    skipped_from_checkpoint: list[str]
    duplicate_step_executions: int
    tokens_before_crash: int
    tokens_after_resume: int
    duplicate_tokens_on_resumed_steps: int
    proof: str


class WorkflowState(BaseModel):
    run_id: str
    sku_id: str
    status: RunStatus = RunStatus.PENDING
    completed_steps: list[str] = Field(default_factory=list)
    current_step: str | None = None
    crash_after: str | None = None
    assessment: InventoryAssessment | None = None
    sourcing: SourcingResult | None = None
    draft: PurchaseOrderDraft | None = None
    receipt: VendorReceipt | None = None
    rejection_reason: str | None = None
    approver: str | None = None
    error: str | None = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)
    step_outputs: dict[str, Any] = Field(default_factory=dict)

    def mark_updated(self) -> None:
        self.updated_at = utc_now()
