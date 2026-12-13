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

    diagrid_api_key: str | None = Field(default=None, alias="DIAGRID_API_KEY")
    diagrid_app_id: str = Field(default="procurement-agent", alias="DIAGRID_APP_ID")

    nasiko_api_key: str | None = Field(default=None, alias="NASIKO_API_KEY")
    nasiko_endpoint: str = Field(
        default="https://api.nasiko.ai/v1/traces",
        alias="NASIKO_ENDPOINT",
    )

    op_service_account_token: str | None = Field(
        default=None, alias="OP_SERVICE_ACCOUNT_TOKEN"
    )
    op_vault_id: str = Field(default="procurement", alias="OP_VAULT_ID")

    demo_sku: str = Field(default="SKU-WIDGET-100", alias="DEMO_SKU")
    demo_approver: str = Field(default="Ops Manager", alias="DEMO_APPROVER")

    def ensure_dirs(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.trace_dir.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    return Settings()
