"""Compose local-first adapters from settings (swappable for Phase 2/3 backends)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from procurement_agent.adapters.diagrid import LiveDiagridAdapter, LocalDiagridAdapter
from procurement_agent.adapters.nasiko import LiveNasikoAdapter, LocalNasikoAdapter
from procurement_agent.adapters.notifications import (
    EmailNotificationAdapter,
    LocalNotificationAdapter,
    NotificationAdapter,
    SlackNotificationAdapter,
    WebhookNotificationAdapter,
)
from procurement_agent.adapters.onepassword import (
    LiveOnePasswordAdapter,
    LocalOnePasswordAdapter,
)
from procurement_agent.adapters.vendor import VendorClient
from procurement_agent.config import (
    DIAGRID_BACKENDS_LIVE,
    DIAGRID_BACKENDS_LOCAL,
    GRAPH_BACKENDS_LIVE,
    GRAPH_BACKENDS_LOCAL,
    LLM_BACKENDS_LIVE,
    LLM_BACKENDS_LOCAL,
    NASIKO_BACKENDS_LIVE,
    NASIKO_BACKENDS_LOCAL,
    ONEPASSWORD_BACKENDS_LIVE,
    ONEPASSWORD_BACKENDS_LOCAL,
    Settings,
    get_settings,
    resolve_backend_mode,
    resolve_notification_backend,
)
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
    notifications: NotificationAdapter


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

    graph_mode = resolve_backend_mode(
        cfg.graph_backend,
        name="GRAPH_BACKEND",
        local_values=GRAPH_BACKENDS_LOCAL,
        live_values=GRAPH_BACKENDS_LIVE,
    )
    graph: GraphStore
    if graph_mode == "live":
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

    diagrid_mode = resolve_backend_mode(
        cfg.diagrid_backend,
        name="DIAGRID_BACKEND",
        local_values=DIAGRID_BACKENDS_LOCAL,
        live_values=DIAGRID_BACKENDS_LIVE,
    )
    if diagrid_mode == "live":
        workflow: LocalDiagridAdapter | LiveDiagridAdapter = LiveDiagridAdapter(
            api_url=cfg.resolved_diagrid_api_url(),
            api_token=cfg.resolved_diagrid_token(),
            api_key=cfg.diagrid_api_key,
            app_id=cfg.diagrid_app_id,
            state_store=cfg.diagrid_state_store,
        )
    else:
        workflow = LocalDiagridAdapter(state_dir=cfg.state_dir)

    nasiko_mode = resolve_backend_mode(
        cfg.nasiko_backend,
        name="NASIKO_BACKEND",
        local_values=NASIKO_BACKENDS_LOCAL,
        live_values=NASIKO_BACKENDS_LIVE,
    )
    if nasiko_mode == "live":
        tracer: LocalNasikoAdapter | LiveNasikoAdapter = LiveNasikoAdapter(
            api_key=cfg.nasiko_api_key,
            api_url=cfg.resolved_nasiko_url(),
            endpoint=cfg.nasiko_endpoint,
            buffer_dir=cfg.trace_dir / "nasiko-live",
        )
    else:
        tracer = LocalNasikoAdapter(trace_dir=cfg.trace_dir)

    op_mode = resolve_backend_mode(
        cfg.onepassword_backend,
        name="ONEPASSWORD_BACKEND",
        local_values=ONEPASSWORD_BACKENDS_LOCAL,
        live_values=ONEPASSWORD_BACKENDS_LIVE,
    )
    if op_mode == "live":
        secrets: LocalOnePasswordAdapter | LiveOnePasswordAdapter = LiveOnePasswordAdapter(
            service_account_token=cfg.op_service_account_token,
            vault_id=cfg.op_vault_id,
            connect_host=cfg.op_connect_host,
            connect_token=cfg.op_connect_token,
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

    llm_mode = resolve_backend_mode(
        cfg.llm_mode,
        name="LLM_MODE",
        local_values=LLM_BACKENDS_LOCAL,
        live_values=LLM_BACKENDS_LIVE,
    )
    if llm_mode == "live":
        crew: LocalCrewRunner | CrewAIRunner = CrewAIRunner(
            model=cfg.crewai_model,
            api_key=cfg.openai_api_key or cfg.anthropic_api_key,
        )
    else:
        crew = LocalCrewRunner()

    notif_backend = resolve_notification_backend(cfg.notification_backend)
    if notif_backend == "webhook":
        notifications: NotificationAdapter = WebhookNotificationAdapter(
            webhook_url=cfg.notification_webhook_url,
            webhook_secret=cfg.notification_webhook_secret,
            state_dir=cfg.state_dir,
        )
    elif notif_backend == "slack":
        notifications = SlackNotificationAdapter(
            webhook_url=cfg.slack_webhook_url,
            state_dir=cfg.state_dir,
        )
    elif notif_backend == "email":
        notifications = EmailNotificationAdapter(
            smtp_host=cfg.smtp_host,
            smtp_port=cfg.smtp_port,
            smtp_from=cfg.smtp_from,
            smtp_to=cfg.smtp_to,
            smtp_username=cfg.smtp_username,
            smtp_password=cfg.smtp_password,
            smtp_use_tls=cfg.smtp_use_tls,
            state_dir=cfg.state_dir,
        )
    else:
        notifications = LocalNotificationAdapter(state_dir=cfg.state_dir)

    return AppServices(
        settings=cfg,
        graph=graph,
        workflow=workflow,
        tracer=tracer,
        secrets=secrets,
        vendor=vendor,
        crew=crew,
        notifications=notifications,
    )
