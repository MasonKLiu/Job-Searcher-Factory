"""Configuration, settings, and YAML loaders for Job-Searcher-Factory."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class FactorySettings(BaseSettings):
    """Runtime settings loaded from environment variables and .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    llm_provider: str = Field(default="gemini")
    llm_fast_model: str = Field(default="gemini-2.5-flash")
    llm_strong_model: str = Field(default="gemini-2.5-pro")

    gemini_api_key: str = Field(default="")
    openai_api_key: str = Field(default="")
    anthropic_api_key: str = Field(default="")
    ollama_base_url: str = Field(default="http://localhost:11434")

    # Multi-provider routing (API keys + Claude Code / Antigravity CLI subscriptions).
    # When this file is missing, the single LLM_PROVIDER above is used for every role.
    providers_config_path: Path = Field(default=Path("config/providers.yaml"))
    llm_usage_path: Path = Field(default=Path("data/llm_usage.json"))

    factory_db_path: Path = Field(default=Path("data/factory.db"))
    master_profile_path: Path = Field(default=Path("data/profile/master_profile.yaml"))
    stealth_blocklist_path: Path = Field(default=Path("data/profile/stealth_blocklist.yaml"))

    gmail_credentials_path: Path = Field(default=Path("data/secrets/gmail_credentials.json"))
    gmail_token_path: Path = Field(default=Path("data/secrets/gmail_token.json"))
    gmail_job_label: str = Field(default="JobFactory")

    # Phase 5: Mobile Bot Control & Notifications
    telegram_bot_token: str = Field(default="")
    telegram_allowed_chat_id: str = Field(default="")
    discord_webhook_url: str = Field(default="")

    auto_send_without_approval: bool = Field(default=False)

    def has_active_llm_credentials(self, role: str = "strong") -> bool:
        """True when at least one provider in the role's chain is usable (key set or CLI installed)."""
        from job_factory.core.providers import LLMRouter  # local import: avoids a cycle

        try:
            return LLMRouter(self).is_available(role)
        except Exception:  # noqa: BLE001 - malformed providers.yaml should not crash doctor
            return self._legacy_has_credentials()

    def _legacy_has_credentials(self) -> bool:
        provider = self.llm_provider.lower()
        if provider == "gemini":
            return bool(self.gemini_api_key.strip())
        if provider == "openai":
            return bool(self.openai_api_key.strip())
        if provider == "anthropic":
            return bool(self.anthropic_api_key.strip())
        if provider == "ollama":
            return bool(self.ollama_base_url.strip())
        return False


def load_yaml_file(path: Path) -> dict[str, Any]:
    """Load a UTF-8 YAML file into a dictionary."""
    if not path.exists():
        raise FileNotFoundError(f"YAML file not found: {path}")
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    return data if isinstance(data, dict) else {}


def load_master_profile(settings: FactorySettings | None = None) -> dict[str, Any]:
    cfg = settings or FactorySettings()
    return load_yaml_file(cfg.master_profile_path)


def load_stealth_blocklist(settings: FactorySettings | None = None) -> dict[str, Any]:
    cfg = settings or FactorySettings()
    return load_yaml_file(cfg.stealth_blocklist_path)


def load_region_rules(region: str, config_dir: Path = Path("config/regions")) -> dict[str, Any]:
    return load_yaml_file(config_dir / f"{region.lower()}.yaml")
