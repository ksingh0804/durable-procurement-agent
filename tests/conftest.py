"""Shared pytest fixtures — isolated state/trace dirs per test."""

from __future__ import annotations

from pathlib import Path

import pytest

from procurement_agent.adapters.diagrid import LocalDiagridAdapter
from procurement_agent.adapters.nasiko import LocalNasikoAdapter
from procurement_agent.adapters.notifications import LocalNotificationAdapter
from procurement_agent.adapters.onepassword import LocalOnePasswordAdapter
from procurement_agent.adapters.vendor import VendorClient
from procurement_agent.config import Settings
from procurement_agent.crew.local_llm import LocalCrewRunner
from procurement_agent.factory import AppServices
from procurement_agent.graph.local import LocalGraphAdapter
from procurement_agent.orchestrator import ProcurementOrchestrator

REPO_ROOT = Path(__file__).resolve().parents[1]
SEED = REPO_ROOT / "data" / "seed_graph.json"
SECRETS = REPO_ROOT / "data" / "local_secrets.json"


@pytest.fixture
def seed_path() -> Path:
    return SEED


@pytest.fixture
def graph(seed_path: Path) -> LocalGraphAdapter:
    return LocalGraphAdapter(seed_path=seed_path)


@pytest.fixture
def tmp_services(tmp_path: Path, seed_path: Path) -> AppServices:
    state_dir = tmp_path / "runs"
    trace_dir = tmp_path / "traces"
    state_dir.mkdir()
    trace_dir.mkdir()

    secrets = LocalOnePasswordAdapter(secrets_file=SECRETS)
    vendor = VendorClient()
    for supplier_id in (
        "SUP-ACME-PARTS",
        "SUP-NORDIC-SUPPLY",
        "SUP-PACIFIC-COMP",
        "SUP-RAPID-SOURCE",
        "SUP-BUDGET-BOLTS",
    ):
        ref = secrets.reference_for(supplier_id)
        token = secrets._secrets[ref]  # noqa: SLF001
        vendor.register_token(supplier_id, token)

    settings = Settings(
        GRAPH_BACKEND="local",
        LLM_MODE="local",
        DIAGRID_BACKEND="local",
        NASIKO_BACKEND="local",
        ONEPASSWORD_BACKEND="local",
        NOTIFICATION_BACKEND="local",
        PROCUREMENT_STATE_DIR=state_dir,
        PROCUREMENT_TRACE_DIR=trace_dir,
        PROCUREMENT_SEED_GRAPH=seed_path,
        PROCUREMENT_SECRETS_FILE=SECRETS,
    )

    return AppServices(
        settings=settings,
        graph=LocalGraphAdapter(seed_path=seed_path),
        workflow=LocalDiagridAdapter(state_dir=state_dir),
        tracer=LocalNasikoAdapter(trace_dir=trace_dir),
        secrets=secrets,
        vendor=vendor,
        crew=LocalCrewRunner(),
        notifications=LocalNotificationAdapter(state_dir=state_dir),
    )


@pytest.fixture
def orch(tmp_services: AppServices) -> ProcurementOrchestrator:
    return ProcurementOrchestrator(services=tmp_services)


@pytest.fixture
def secrets_file() -> Path:
    return SECRETS


def assert_no_raw_secrets(path: Path, known_secrets: list[str]) -> None:
    if path.suffix.lower() in {".sqlite3", ".db", ".sqlite"}:
        # Binary SQLite: decode as latin-1 so we can still scan for ASCII secrets.
        text = path.read_bytes().decode("latin-1", errors="ignore")
    else:
        text = path.read_text(encoding="utf-8")
    for secret in known_secrets:
        assert secret not in text, f"Raw secret leaked into {path}"
