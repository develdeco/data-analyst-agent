"""Runtime configuration, read from environment variables (and `.env`).

Model IDs, DSNs and guardrail limits all come from here; nothing else in the
codebase hard-codes them. `ENV_FILE` points at an alternative env file (used by
git worktrees that do not have their own `.env`).
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]


def _env_files() -> tuple[str, ...]:
    files = [str(REPO_ROOT / ".env")]
    extra = os.environ.get("ENV_FILE")
    if extra:
        files.append(extra)
    return tuple(files)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=_env_files(), extra="ignore")

    # --- Models -------------------------------------------------------------
    anthropic_api_key: SecretStr | None = None
    agent_model: str = "claude-opus-5-5"
    classifier_model: str = "claude-haiku-5-5"
    judge_model: str = "claude-opus-5-5"
    agent_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    classifier_effort: Literal["low", "medium", "high"] = "low"
    agent_max_tokens: int = 16000
    llm_timeout_s: float = 180.0
    llm_max_retries: int = 3

    # --- Warehouse ----------------------------------------------------------
    warehouse_admin_dsn: str = "postgresql://postgres:postgres@localhost:5433/warehouse"
    warehouse_finance_dsn: str = "postgresql://app_finance:finance-demo-pw@localhost:5433/warehouse"
    warehouse_regional_dsn: str = (
        "postgresql://app_regional_emea:regional-demo-pw@localhost:5433/warehouse"
    )
    warehouse_dialect: str = "postgres"

    # --- App state ----------------------------------------------------------
    appstate_dsn: str = "postgresql://postgres:postgres@localhost:5434/appstate"

    # --- Guardrails ---------------------------------------------------------
    sql_row_limit: int = Field(default=1000, ge=1, le=50_000)
    sql_statement_timeout_ms: int = Field(default=15_000, ge=100)
    agent_max_sql_attempts: int = Field(default=4, ge=1)
    agent_max_steps: int = Field(default=24, ge=2)
    rows_shown_to_model: int = Field(default=50, ge=1)

    # --- Semantic layer and retrieval --------------------------------------
    semantic_layer_path: Path = REPO_ROOT / "semantic" / "semantic_layer.yaml"
    embedding_backend: Literal["fastembed", "hash"] = "fastembed"
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    fastembed_cache_dir: Path = REPO_ROOT / ".cache" / "fastembed"

    # --- Tracing (optional) ------------------------------------------------
    langfuse_public_key: str | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_base_url: str | None = None

    # --- Web ----------------------------------------------------------------
    web_dist_dir: Path = REPO_ROOT / "web" / "dist"

    @property
    def langfuse_enabled(self) -> bool:
        return bool(self.langfuse_public_key and self.langfuse_secret_key)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
