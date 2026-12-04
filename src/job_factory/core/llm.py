"""Provider-agnostic LLM client with fast/strong tier routing."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import httpx

from job_factory.core.config import FactorySettings

ModelTier = Literal["fast", "strong"]


@dataclass(frozen=True)
class LLMResponse:
    provider: str
    model: str
    content: str


class LLMClient:
    """Minimal HTTP-based LLM client supporting Gemini, OpenAI, Anthropic, and Ollama."""

    def __init__(self, settings: FactorySettings | None = None, timeout: float = 60.0) -> None:
        self.settings = settings or FactorySettings()
        self.timeout = timeout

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
        provider = self.settings.llm_provider.lower()
        model = self.resolve_model(tier)

        if provider == "gemini":
            return self._call_gemini(model, prompt, system_prompt, temperature)
        if provider == "openai":
            return self._call_openai(model, prompt, system_prompt, temperature)
        if provider == "anthropic":
            return self._call_anthropic(model, prompt, system_prompt, temperature)
        if provider == "ollama":
            return self._call_ollama(model, prompt, system_prompt, temperature)
        raise ValueError(f"Unsupported LLM provider: {provider}")

    def _call_gemini(
        self, model: str, prompt: str, system_prompt: str, temperature: float
    ) -> LLMResponse:
        api_key = self.settings.gemini_api_key
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY is not configured.")
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model}:generateContent?key={api_key}"
        )
        payload: dict = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": temperature},
        }
        if system_prompt:
            payload["systemInstruction"] = {"parts": [{"text": system_prompt}]}
        resp = httpx.post(url, json=payload, timeout=self.timeout)
        resp.raise_for_status()
        data = resp.json()
        text = data["candidates"][0]["content"]["parts"][0]["text"]
        return LLMResponse(provider="gemini", model=model, content=text)

    def _call_openai(
        self, model: str, prompt: str, system_prompt: str, temperature: float
    ) -> LLMResponse:
        api_key = self.settings.openai_api_key
        if not api_key:
            raise RuntimeError("OPENAI_API_KEY is not configured.")
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})
        resp = httpx.post(
            "https://api.openai.com/v1/chat/completions",
            headers={"Authorization": f"Bearer {api_key}"},
            json={"model": model, "messages": messages, "temperature": temperature},
            timeout=self.timeout,
        )
        resp.raise_for_status()
        data = resp.json()
        text = data["choices"][0]["message"]["content"]
        return LLMResponse(provider="openai", model=model, content=text)

    def _call_anthropic(
        self, model: str, prompt: str, system_prompt: str, temperature: float
    ) -> LLMResponse:
        api_key = self.settings.anthropic_api_key
        if not api_key:
            raise RuntimeError("ANTHROPIC_API_KEY is not configured.")
        payload: dict = {
            "model": model,
            "max_tokens": 4096,
            "temperature": temperature,
            "messages": [{"role": "user", "content": prompt}],
        }
        if system_prompt:
            payload["system"] = system_prompt
        resp = httpx.post(
            "https://api.anthropic.com/v1/messages",
            headers={
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
            },
            json=payload,
            timeout=self.timeout,
        )
        resp.raise_for_status()
        data = resp.json()
        text = data["content"][0]["text"]
        return LLMResponse(provider="anthropic", model=model, content=text)

    def _call_ollama(
        self, model: str, prompt: str, system_prompt: str, temperature: float
    ) -> LLMResponse:
        url = f"{self.settings.ollama_base_url.rstrip('/')}/api/chat"
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})
        resp = httpx.post(
            url,
            json={
                "model": model,
                "messages": messages,
                "stream": False,
                "options": {"temperature": temperature},
            },
            timeout=self.timeout,
        )
        resp.raise_for_status()
        data = resp.json()
        return LLMResponse(provider="ollama", model=model, content=data["message"]["content"])
