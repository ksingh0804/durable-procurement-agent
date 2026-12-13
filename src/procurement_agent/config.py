"""Runtime configuration with local-first defaults."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    graph_backend: str = Field(default="local", alias="GRAPH_BACKEND")
    llm_mode: str = Field(default="local", alias="LLM_MODE")
    diagrid_backend: str = Field(default="local", alias="DIAGRID_BACKEND")
    nasiko_backend: str = Field(default="local", alias="NASIKO_BACKEND")
    onepassword_backend: str = Field(default="local", alias="ONEPASSWORD_BACKEND")
    notification_backend: str = Field(default="local", alias="NOTIFICATION_BACKEND")

    state_dir: Path = Field(default=Path(".runs"), alias="PROCUREMENT_STATE_DIR")
    trace_dir: Path = Field(default=Path(".traces"), alias="PROCUREMENT_TRACE_DIR")
    seed_graph: Path = Field(
        default=_repo_root() / "data" / "seed_graph.json",
        alias="PROCUREMENT_SEED_GRAPH",
    )
    secrets_file: Path = Field(
        default=_repo_root() / "data" / "local_secrets.json",
        alias="PROCUREMENT_SECRETS_FILE",
    )

    neo4j_uri: str = Field(default="bolt://localhost:7687", alias="NEO4J_URI")
    neo4j_user: str = Field(default="neo4j", alias="NEO4J_USER")
    neo4j_password: str = Field(default="changeme", alias="NEO4J_PASSWORD")
    neo4j_database: str = Field(default="neo4j", alias="NEO4J_DATABASE")

    openai_api_key: str | None = Field(default=None, alias="OPENAI_API_KEY")
    anthropic_api_key: str | None = Field(default=None, alias="ANTHROPIC_API_KEY")
    crewai_model: str = Field(default="gpt-4o-mini", alias="CREWAI_MODEL")

    # Diagrid / Dapr (live)
    diagrid_api_url: str | None = Field(default=None, alias="DIAGRID_API_URL")
    dapr_http_endpoint: str | None = Field(default=None, alias="DAPR_HTTP_ENDPOINT")
    diagrid_api_token: str | None = Field(default=None, alias="DIAGRID_API_TOKEN")
    diagrid_api_key: str | None = Field(default=None, alias="DIAGRID_API_KEY")
    diagrid_app_id: str = Field(default="procurement-agent", alias="DIAGRID_APP_ID")
    diagrid_state_store: str = Field(default="statestore", alias="DIAGRID_STATE_STORE")

    # Nasiko (live)
    nasiko_api_key: str | None = Field(default=None, alias="NASIKO_API_KEY")
    nasiko_api_url: str | None = Field(default=None, alias="NASIKO_API_URL")
    nasiko_endpoint: str = Field(
        default="https://api.nasiko.ai/v1/traces",
        alias="NASIKO_ENDPOINT",
    )

    # 1Password (live)
    op_service_account_token: str | None = Field(
        default=None, alias="OP_SERVICE_ACCOUNT_TOKEN"
    )
    op_vault_id: str = Field(default="procurement", alias="OP_VAULT_ID")
    op_connect_host: str | None = Field(default=None, alias="OP_CONNECT_HOST")
    op_connect_token: str | None = Field(default=None, alias="OP_CONNECT_TOKEN")

    # Notifications (Phase 3)
    notification_webhook_url: str | None = Field(
        default=None, alias="NOTIFICATION_WEBHOOK_URL"
    )
    notification_webhook_secret: str | None = Field(
        default=None, alias="NOTIFICATION_WEBHOOK_SECRET"
    )
    slack_webhook_url: str | None = Field(default=None, alias="SLACK_WEBHOOK_URL")
    smtp_host: str | None = Field(default=None, alias="SMTP_HOST")
    smtp_port: int = Field(default=587, alias="SMTP_PORT")
    smtp_from: str | None = Field(default=None, alias="SMTP_FROM")
    smtp_to: str | None = Field(default=None, alias="SMTP_TO")
    smtp_username: str | None = Field(default=None, alias="SMTP_USERNAME")
    smtp_password: str | None = Field(default=None, alias="SMTP_PASSWORD")
    smtp_use_tls: bool = Field(default=True, alias="SMTP_USE_TLS")

    # Approval HTTP callback server (Phase 3)
    approval_api_token: str | None = Field(default=None, alias="APPROVAL_API_TOKEN")
    approval_host: str = Field(default="127.0.0.1", alias="APPROVAL_HOST")
    approval_port: int = Field(default=8080, alias="APPROVAL_PORT")

    demo_sku: str = Field(default="SKU-WIDGET-100", alias="DEMO_SKU")
    demo_approver: str = Field(default="Ops Manager", alias="DEMO_APPROVER")

    def ensure_dirs(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.trace_dir.mkdir(parents=True, exist_ok=True)

    def resolved_diagrid_api_url(self) -> str | None:
        return self.diagrid_api_url or self.dapr_http_endpoint

    def resolved_diagrid_token(self) -> str | None:
        return self.diagrid_api_token or self.diagrid_api_key

    def resolved_nasiko_url(self) -> str:
        return (self.nasiko_api_url or self.nasiko_endpoint or "").strip()


# Allowed backend selectors (lowercase). Unknown values fail closed.
GRAPH_BACKENDS_LOCAL = frozenset({"local"})
GRAPH_BACKENDS_LIVE = frozenset({"neo4j"})
LLM_BACKENDS_LOCAL = frozenset({"local"})
LLM_BACKENDS_LIVE = frozenset({"crewai"})
DIAGRID_BACKENDS_LOCAL = frozenset({"local"})
DIAGRID_BACKENDS_LIVE = frozenset({"diagrid", "live"})
NASIKO_BACKENDS_LOCAL = frozenset({"local"})
NASIKO_BACKENDS_LIVE = frozenset({"nasiko", "live"})
ONEPASSWORD_BACKENDS_LOCAL = frozenset({"local"})
ONEPASSWORD_BACKENDS_LIVE = frozenset({"1password", "onepassword", "live"})
NOTIFICATION_BACKENDS_LOCAL = frozenset({"local"})
NOTIFICATION_BACKENDS_LIVE = frozenset({"webhook", "slack", "email"})
NOTIFICATION_BACKENDS_ALLOWED = NOTIFICATION_BACKENDS_LOCAL | NOTIFICATION_BACKENDS_LIVE


def resolve_notification_backend(value: str | None) -> str:
    """Validate ``NOTIFICATION_BACKEND`` and return the normalized backend name.

    Allowed: ``local``, ``webhook``, ``slack``, ``email``. Unrecognized values
    fail closed with :class:`AdapterConfigurationError`.
    """
    from procurement_agent.exceptions import AdapterConfigurationError

    normalized = (value or "local").strip().lower() or "local"
    if normalized not in NOTIFICATION_BACKENDS_ALLOWED:
        raise AdapterConfigurationError(
            f"Unrecognized NOTIFICATION_BACKEND={value!r}. "
            f"Allowed values: {sorted(NOTIFICATION_BACKENDS_ALLOWED)}. "
            "Refusing to silently fall back to local adapters."
        )
    # Also exercise the shared local/live validator used by other backends.
    resolve_backend_mode(
        normalized,
        name="NOTIFICATION_BACKEND",
        local_values=NOTIFICATION_BACKENDS_LOCAL,
        live_values=NOTIFICATION_BACKENDS_LIVE,
    )
    return normalized


def is_live_backend(value: str, *, aliases: set[str]) -> bool:
    """Return True when an env backend selects the live implementation.

    Prefer :func:`resolve_backend_mode` for fail-closed validation of unknown
    values. This helper remains for simple membership checks in tests.
    """
    return value.strip().lower() in {a.lower() for a in aliases} | {"live"}


def resolve_backend_mode(
    value: str,
    *,
    name: str,
    local_values: frozenset[str],
    live_values: frozenset[str],
) -> str:
    """Validate a backend env var and return ``\"local\"`` or ``\"live\"``.

    Raises :class:`AdapterConfigurationError` for unrecognized values instead of
    silently falling back to local adapters.
    """
    from procurement_agent.exceptions import AdapterConfigurationError

    normalized = (value or "").strip().lower()
    allowed = local_values | live_values
    if normalized not in allowed:
        raise AdapterConfigurationError(
            f"Unrecognized {name}={value!r}. "
            f"Allowed values: {sorted(allowed)}. "
            "Refusing to silently fall back to local adapters."
        )
    if normalized in live_values:
        return "live"
    return "local"


@lru_cache
def get_settings() -> Settings:
    return Settings()
