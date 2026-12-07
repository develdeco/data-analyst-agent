"""Tracing-only settings. `analyst.config.Settings` ignores unknown keys (and is a contract
file), so the extra Langfuse variables are read here from the same sources it uses: the
process environment first, then the same env files (`.env`, `ENV_FILE`)."""

from __future__ import annotations

from typing import Any

from pydantic_settings import BaseSettings, SettingsConfigDict

from analyst.config import Settings

_OFF = {"0", "false", "no", "off"}


class TracingSettings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    langfuse_tracing_enabled: str | None = None
    langfuse_public_url: str | None = None
    langfuse_project_id: str | None = None
    langfuse_host: str | None = None  # legacy name of the base URL

    @property
    def disabled(self) -> bool:
        return (self.langfuse_tracing_enabled or "").strip().lower() in _OFF


def load_tracing_settings(env_file: Any = ...) -> TracingSettings:
    """`env_file=...` means the files `Settings` reads; pass None or a path to override."""
    if env_file is ...:
        env_file = Settings.model_config.get("env_file")
    return TracingSettings(_env_file=env_file)  # type: ignore[call-arg]
