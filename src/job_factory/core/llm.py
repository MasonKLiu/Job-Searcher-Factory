"""Backward-compatible LLM client facade over the role-based multi-provider router."""

from __future__ import annotations

from typing import Any, Literal, TypeVar

from pydantic import BaseModel

from job_factory.core.config import FactorySettings
from job_factory.core.providers import LLMResponse, LLMRouter

ModelTier = Literal["fast", "strong"]
T = TypeVar("T", bound=BaseModel)

__all__ = ["LLMClient", "LLMResponse", "ModelTier"]


class LLMClient:
    """Agent-facing client. `role` picks the provider chain from config/providers.yaml.

    Without a role, the legacy `tier` ("fast" / "strong") is used as the role name.
    """

    def __init__(
        self,
        settings: FactorySettings | None = None,
        timeout: float = 60.0,
        *,
        role: str | None = None,
        router: LLMRouter | None = None,
    ) -> None:
        self.settings = settings or FactorySettings()
        self.timeout = timeout
        self.role = role
        self.router = router or LLMRouter(self.settings)

    @classmethod
    def for_role(cls, settings: FactorySettings, role: str) -> LLMClient | None:
        """Client for a role, or None when no provider in its chain is usable."""
        client = cls(settings, role=role)
        return client if client.router.is_available(role) else None

    def resolve_model(self, tier: ModelTier = "fast") -> str:
        return self.settings.llm_fast_model if tier == "fast" else self.settings.llm_strong_model

    def generate(
        self,
        prompt: str,
        *,
        system_prompt: str = "",
        tier: ModelTier = "fast",
        temperature: float = 0.2,
    ) -> LLMResponse:
        return self.router.generate(
            self.role or tier, prompt, system_prompt=system_prompt, temperature=temperature
        )

    def generate_structured(
        self,
        prompt: str,
        schema: type[T],
        *,
        system_prompt: str = "",
        tier: ModelTier = "fast",
        temperature: float = 0.1,
    ) -> tuple[T, LLMResponse]:
        return self.router.generate_structured(
            self.role or tier, prompt, schema, system_prompt=system_prompt, temperature=temperature
        )

    def describe(self) -> dict[str, Any]:
        role = self.role or "strong"
        return {
            "role": role,
            "chain": self.router.config.chain_for(role),
            "available": [p.name for p in self.router.available_chain(role)],
        }
