"""Compose local-first adapters from settings (swappable for Phase 2)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from procurement_agent.adapters.diagrid import LiveDiagridAdapter, LocalDiagridAdapter
from procurement_agent.adapters.nasiko import LiveNasikoAdapter, LocalNasikoAdapter
from procurement_agent.adapters.onepassword import (
    LiveOnePasswordAdapter,
    LocalOnePasswordAdapter,
)
from procurement_agent.adapters.vendor import VendorClient
from procurement_agent.config import Settings, get_settings
from procurement_agent.crew.crewai_runner import CrewAIRunner
from procurement_agent.crew.local_llm import LocalCrewRunner
from procurement_agent.graph.local import LocalGraphAdapter
from procurement_agent.graph.neo4j_adapter import Neo4jGraphAdapter
from procurement_agent.graph.store import GraphStore


@dataclass
class AppServices:
    settings: Settings
    graph: GraphStore
    workflow: LocalDiagridAdapter | LiveDiagridAdapter
    tracer: LocalNasikoAdapter | LiveNasikoAdapter
    secrets: LocalOnePasswordAdapter | LiveOnePasswordAdapter
    vendor: VendorClient
    crew: LocalCrewRunner | CrewAIRunner


def build_services(
    settings: Settings | None = None,
    *,
    state_dir: Path | str | None = None,
    trace_dir: Path | str | None = None,
) -> AppServices:
    cfg = settings or get_settings()
    if state_dir is not None:
        cfg.state_dir = Path(state_dir)
    if trace_dir is not None:
        cfg.trace_dir = Path(trace_dir)
    cfg.ensure_dirs()

    graph: GraphStore
    if cfg.graph_backend.lower() == "neo4j":
        graph = Neo4jGraphAdapter(
            uri=cfg.neo4j_uri,
            user=cfg.neo4j_user,
            password=cfg.neo4j_password,
            database=cfg.neo4j_database,
            seed_path=cfg.seed_graph,
            auto_seed=True,
        )
    else:
        graph = LocalGraphAdapter(seed_path=cfg.seed_graph)

    if cfg.diagrid_backend.lower() == "live":
        workflow: LocalDiagridAdapter | LiveDiagridAdapter = LiveDiagridAdapter(
            api_key=cfg.diagrid_api_key, app_id=cfg.diagrid_app_id
        )
    else:
        workflow = LocalDiagridAdapter(state_dir=cfg.state_dir)

    if cfg.nasiko_backend.lower() == "live":
        tracer: LocalNasikoAdapter | LiveNasikoAdapter = LiveNasikoAdapter(
            api_key=cfg.nasiko_api_key, endpoint=cfg.nasiko_endpoint
        )
    else:
        tracer = LocalNasikoAdapter(trace_dir=cfg.trace_dir)

    if cfg.onepassword_backend.lower() == "live":
        secrets: LocalOnePasswordAdapter | LiveOnePasswordAdapter = LiveOnePasswordAdapter(
            service_account_token=cfg.op_service_account_token,
            vault_id=cfg.op_vault_id,
        )
    else:
        secrets = LocalOnePasswordAdapter(secrets_file=cfg.secrets_file)

    vendor = VendorClient()
    # Pre-register local tokens for mock vendor validation (values stay in-memory).
    if isinstance(secrets, LocalOnePasswordAdapter):
        for supplier_id in (
            "SUP-ACME-PARTS",
            "SUP-NORDIC-SUPPLY",
            "SUP-PACIFIC-COMP",
            "SUP-RAPID-SOURCE",
            "SUP-BUDGET-BOLTS",
        ):
            # Peek without scope checks for test harness registration only —
            # production path always goes through get_vendor_token with scope.
            ref = secrets.reference_for(supplier_id)
            token = secrets._secrets.get(ref)  # noqa: SLF001 — intentional seed wiring
            if token:
                vendor.register_token(supplier_id, token)

    if cfg.llm_mode.lower() == "crewai":
        crew: LocalCrewRunner | CrewAIRunner = CrewAIRunner(
            model=cfg.crewai_model,
            api_key=cfg.openai_api_key or cfg.anthropic_api_key,
        )
    else:
        crew = LocalCrewRunner()

    return AppServices(
        settings=cfg,
        graph=graph,
        workflow=workflow,
        tracer=tracer,
        secrets=secrets,
        vendor=vendor,
        crew=crew,
    )
