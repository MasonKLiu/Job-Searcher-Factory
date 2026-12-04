"""Multi-provider LLM routing: API providers + subscription CLIs (Claude Code, Antigravity).

Each agent role (evaluator, tailor, critic, ...) is routed to an ordered fallback chain of
providers declared in `config/providers.yaml`. Subscription CLIs are driven by running the
official, unmodified binaries in headless mode (`claude -p`, `agy -p`) as subprocesses; this
module never reads or reuses their login tokens.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Literal, TypeVar

import httpx
import yaml
from pydantic import BaseModel, Field, ValidationError

from job_factory.core.config import FactorySettings

logger = logging.getLogger(__name__)

ProviderKind = Literal[
    "gemini", "openai", "anthropic", "ollama", "claude_cli", "antigravity_cli", "cli"
]
T = TypeVar("T", bound=BaseModel)

# Roles whose default tier is "fast" when providers.yaml does not route them explicitly.
FAST_ROLES = {"fast", "evaluator", "comms_triage", "researcher"}

CLI_KINDS = {"claude_cli", "antigravity_cli", "cli"}

# Keys stripped from a subscription CLI's environment so it bills the subscription, not an API key.
SUBSCRIPTION_STRIP_ENV = {
    "claude_cli": ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"),
    "antigravity_cli": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
}

DEFAULT_CLI_COMMANDS: dict[str, list[str]] = {
    # Prompt is sent on stdin; no tools, no saved session; JSON envelope on stdout.
    "claude_cli": ["claude", "-p", "--output-format", "json", "--tools", "", "--no-session-persistence"],
    "antigravity_cli": ["agy", "-p", "{prompt}", "--output-format", "json"],
}


@dataclass(frozen=True)
class LLMResponse:
    provider: str
    model: str
    content: str
    structured: dict[str, Any] | None = None


class ProviderUnavailableError(RuntimeError):
    """No provider in the role's chain could answer."""


class ProviderSpec(BaseModel):
    kind: ProviderKind
    model: str = ""
    # CLI-only settings
    command: list[str] = Field(default_factory=list)
    prompt_via: Literal["stdin", "arg"] | None = None
    system_via: Literal["flag", "prepend"] | None = None
    model_flag: str = "--model"
    json_schema_flag: str | None = None
    use_subscription: bool = True
    timeout_s: float = 180.0
    # Quota guard (0 = unlimited)
    daily_limit: int = 0


class ProvidersConfig(BaseModel):
    providers: dict[str, ProviderSpec] = Field(default_factory=dict)
    roles: dict[str, list[str]] = Field(default_factory=dict)

    def chain_for(self, role: str) -> list[str]:
        if role in self.roles:
            return list(self.roles[role])
        tier = "fast" if role in FAST_ROLES else "strong"
        return list(self.roles.get(tier) or self.roles.get("default") or list(self.providers))


def legacy_config(settings: FactorySettings) -> ProvidersConfig:
    """Map the old single-provider .env settings (LLM_PROVIDER + fast/strong models)."""
    kind = settings.llm_provider.lower()
    return ProvidersConfig(
        providers={
            "fast": ProviderSpec(kind=kind, model=settings.llm_fast_model),
            "strong": ProviderSpec(kind=kind, model=settings.llm_strong_model),
        },
        roles={"fast": ["fast"], "strong": ["strong"]},
    )


def load_providers_config(settings: FactorySettings) -> ProvidersConfig:
    path = Path(settings.providers_config_path)
    if path.exists():
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return ProvidersConfig.model_validate(data)
    return legacy_config(settings)


class UsageLedger:
    """Per-day call counter persisted to a small JSON file (quota guard for subscriptions)."""

    def __init__(self, path: Path | None) -> None:
        self.path = path
        self._lock = threading.Lock()

    def _load(self) -> dict[str, dict[str, int]]:
        if self.path is None or not self.path.exists():
            return {}
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}

    def count(self, provider: str) -> int:
        return int(self._load().get(date.today().isoformat(), {}).get(provider, 0))

    def add(self, provider: str) -> None:
        if self.path is None:
            return
        with self._lock:
            data = self._load()
            today = date.today().isoformat()
            data = {today: data.get(today, {})}  # keep only today
            data[today][provider] = int(data[today].get(provider, 0)) + 1
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(data), encoding="utf-8")


def extract_json_object(raw: str) -> dict[str, Any] | None:
    """Pull the first JSON object out of model text (handles ```json fences and chatter)."""
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw, re.DOTALL)
    candidates = [fenced.group(1)] if fenced else []
    match = re.search(r"\{.*\}", raw, re.DOTALL)
    if match:
        candidates.append(match.group(0))
    for text in candidates:
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


def parse_cli_output(stdout: str) -> tuple[str, dict[str, Any] | None]:
    """Normalise a CLI's JSON envelope to (text, structured_output)."""
    stdout = stdout.strip()
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError:
        # stream-json or plain text: use the last JSON line that has a result, else raw text
        for line in reversed(stdout.splitlines()):
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(data, dict) and ("result" in data or "response" in data):
                break
        else:
            return stdout, None
    if isinstance(data, dict):
        if data.get("is_error") or data.get("subtype", "success") not in ("success", None):
            raise RuntimeError(f"CLI reported an error: {str(data.get('result') or data)[:300]}")
        structured = data.get("structured_output")
        for key in ("result", "response", "text", "output", "content"):
            if isinstance(data.get(key), str):
                return data[key], structured if isinstance(structured, dict) else None
        if isinstance(structured, dict):
            return json.dumps(structured, ensure_ascii=False), structured
    return stdout, None


class Provider:
    """One configured backend (API or subscription CLI)."""

    def __init__(self, name: str, spec: ProviderSpec, settings: FactorySettings) -> None:
        self.name = name
        self.spec = spec
        self.settings = settings

    # ---------- availability ----------
    def unavailable_reason(self) -> str | None:
        kind = self.spec.kind
        if kind in CLI_KINDS:
            exe = self._command()[0] if self._command() else ""
            if not exe or shutil.which(exe) is None:
                return f"CLI '{exe or '?'}' not found on PATH"
            return None
        if kind == "gemini" and not self.settings.gemini_api_key.strip():
            return "GEMINI_API_KEY not set"
        if kind == "openai" and not self.settings.openai_api_key.strip():
            return "OPENAI_API_KEY not set"
        if kind == "anthropic" and not self.settings.anthropic_api_key.strip():
            return "ANTHROPIC_API_KEY not set"
        if kind == "ollama" and not self.settings.ollama_base_url.strip():
            return "OLLAMA_BASE_URL not set"
        return None

    # ---------- calls ----------
    def generate(
        self,
        prompt: str,
        *,
        system_prompt: str = "",
        temperature: float = 0.2,
        json_schema: dict[str, Any] | None = None,
    ) -> LLMResponse:
        kind = self.spec.kind
        if kind in CLI_KINDS:
            return self._call_cli(prompt, system_prompt, json_schema)
        if kind == "gemini":
            return self._call_gemini(prompt, system_prompt, temperature)
        if kind == "openai":
            return self._call_openai(prompt, system_prompt, temperature)
        if kind == "anthropic":
            return self._call_anthropic(prompt, system_prompt, temperature)
        if kind == "ollama":
            return self._call_ollama(prompt, system_prompt, temperature)
        raise ValueError(f"Unsupported provider kind: {kind}")

    def _command(self) -> list[str]:
        return list(self.spec.command or DEFAULT_CLI_COMMANDS.get(self.spec.kind, []))

    def _call_cli(
        self, prompt: str, system_prompt: str, json_schema: dict[str, Any] | None
    ) -> LLMResponse:
        kind = self.spec.kind
        is_claude = kind == "claude_cli"
        system_via = self.spec.system_via or ("flag" if is_claude else "prepend")
        schema_flag = self.spec.json_schema_flag or ("--json-schema" if is_claude else None)

        full_prompt = prompt
        if system_prompt and system_via == "prepend":
            full_prompt = f"[Instructions]\n{system_prompt}\n\n[Task]\n{prompt}"

        cmd = self._command()
        prompt_via = self.spec.prompt_via or ("arg" if "{prompt}" in cmd else "stdin")
        cmd = [full_prompt if part == "{prompt}" else part for part in cmd]
        if prompt_via == "arg" and full_prompt not in cmd:
            cmd.append(full_prompt)
        if self.spec.model and self.spec.model_flag:
            cmd += [self.spec.model_flag, self.spec.model]
        if system_prompt and system_via == "flag":
            cmd += ["--system-prompt", system_prompt]
        if json_schema and schema_flag:
            cmd += [schema_flag, json.dumps(json_schema, ensure_ascii=False)]

        exe = shutil.which(cmd[0]) or cmd[0]
        cmd[0] = exe
        env = dict(os.environ)
        if self.spec.use_subscription:
            for key in SUBSCRIPTION_STRIP_ENV.get(kind, ()):
                env.pop(key, None)

        # Run from an empty temp dir so project files (CLAUDE.md, .env, profile) are never loaded.
        with tempfile.TemporaryDirectory(prefix="jobfactory_llm_", ignore_cleanup_errors=True) as cwd:
            proc = subprocess.run(
                cmd,
                input=full_prompt if prompt_via == "stdin" else None,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.spec.timeout_s,
                cwd=cwd,
                env=env,
                check=False,
            )
        if proc.returncode != 0:
            raise RuntimeError(
                f"{self.name} exited {proc.returncode}: {(proc.stderr or proc.stdout).strip()[:300]}"
            )
        text, structured = parse_cli_output(proc.stdout)
        return LLMResponse(
            provider=self.name, model=self.spec.model or kind, content=text, structured=structured
        )

    def _call_gemini(self, prompt: str, system_prompt: str, temperature: float) -> LLMResponse:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.spec.model}:generateContent"
        payload: dict[str, Any] = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": temperature},
        }
        if system_prompt:
            payload["systemInstruction"] = {"parts": [{"text": system_prompt}]}
        resp = httpx.post(
            url,
            json=payload,
            headers={"x-goog-api-key": self.settings.gemini_api_key},  # never in the URL/logs
            timeout=self.spec.timeout_s,
        )
        resp.raise_for_status()
        text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
        return LLMResponse(provider=self.name, model=self.spec.model, content=text)

    def _call_openai(self, prompt: str, system_prompt: str, temperature: float) -> LLMResponse:
        messages = [{"role": "system", "content": system_prompt}] if system_prompt else []
        messages.append({"role": "user", "content": prompt})
        resp = httpx.post(
            "https://api.openai.com/v1/chat/completions",
            headers={"Authorization": f"Bearer {self.settings.openai_api_key}"},
            json={"model": self.spec.model, "messages": messages, "temperature": temperature},
            timeout=self.spec.timeout_s,
        )
        resp.raise_for_status()
        text = resp.json()["choices"][0]["message"]["content"]
        return LLMResponse(provider=self.name, model=self.spec.model, content=text)

    def _call_anthropic(self, prompt: str, system_prompt: str, temperature: float) -> LLMResponse:
        payload: dict[str, Any] = {
            "model": self.spec.model,
            "max_tokens": 4096,
            "temperature": temperature,
            "messages": [{"role": "user", "content": prompt}],
        }
        if system_prompt:
            payload["system"] = system_prompt
        resp = httpx.post(
            "https://api.anthropic.com/v1/messages",
            headers={"x-api-key": self.settings.anthropic_api_key, "anthropic-version": "2023-06-01"},
            json=payload,
            timeout=self.spec.timeout_s,
        )
        resp.raise_for_status()
        text = "".join(b.get("text", "") for b in resp.json()["content"] if b.get("type") == "text")
        return LLMResponse(provider=self.name, model=self.spec.model, content=text)

    def _call_ollama(self, prompt: str, system_prompt: str, temperature: float) -> LLMResponse:
        messages = [{"role": "system", "content": system_prompt}] if system_prompt else []
        messages.append({"role": "user", "content": prompt})
        resp = httpx.post(
            f"{self.settings.ollama_base_url.rstrip('/')}/api/chat",
            json={
                "model": self.spec.model,
                "messages": messages,
                "stream": False,
                "options": {"temperature": temperature},
            },
            timeout=self.spec.timeout_s,
        )
        resp.raise_for_status()
        return LLMResponse(provider=self.name, model=self.spec.model, content=resp.json()["message"]["content"])


class LLMRouter:
    """Routes each role to its provider chain, with fallback, cooldown and daily quota guard."""

    COOLDOWN_S = 300.0

    def __init__(
        self,
        settings: FactorySettings | None = None,
        config: ProvidersConfig | None = None,
        ledger: UsageLedger | None = None,
    ) -> None:
        self.settings = settings or FactorySettings()
        self.config = config or load_providers_config(self.settings)
        self.providers = {
            name: Provider(name, spec, self.settings) for name, spec in self.config.providers.items()
        }
        self.ledger = ledger or UsageLedger(Path(self.settings.llm_usage_path))
        self._cooldown_until: dict[str, float] = {}

    # ---------- introspection ----------
    def skip_reason(self, name: str) -> str | None:
        provider = self.providers.get(name)
        if provider is None:
            return "not defined in providers.yaml"
        reason = provider.unavailable_reason()
        if reason:
            return reason
        if self._cooldown_until.get(name, 0.0) > time.monotonic():
            return "cooling down after an error"
        limit = provider.spec.daily_limit
        if limit and self.ledger.count(name) >= limit:
            return f"daily limit {limit} reached"
        return None

    def available_chain(self, role: str) -> list[Provider]:
        return [self.providers[n] for n in self.config.chain_for(role) if self.skip_reason(n) is None]

    def is_available(self, role: str) -> bool:
        return bool(self.available_chain(role))

    # ---------- calls ----------
    def generate(
        self,
        role: str,
        prompt: str,
        *,
        system_prompt: str = "",
        temperature: float = 0.2,
        json_schema: dict[str, Any] | None = None,
    ) -> LLMResponse:
        errors: list[str] = []
        for provider in self.available_chain(role):
            try:
                resp = provider.generate(
                    prompt, system_prompt=system_prompt, temperature=temperature, json_schema=json_schema
                )
            except Exception as exc:  # noqa: BLE001 - try the next provider in the chain
                self._cooldown_until[provider.name] = time.monotonic() + self.COOLDOWN_S
                errors.append(f"{provider.name}: {exc}")
                logger.warning("LLM provider %s failed for role %s: %s", provider.name, role, exc)
                continue
            self.ledger.add(provider.name)
            return resp
        detail = "; ".join(errors) or "no provider configured/available"
        raise ProviderUnavailableError(f"No provider answered role '{role}': {detail}")

    def generate_structured(
        self,
        role: str,
        prompt: str,
        schema: type[T],
        *,
        system_prompt: str = "",
        temperature: float = 0.1,
    ) -> tuple[T, LLMResponse]:
        """Ask for JSON matching a Pydantic schema; validate, and fall back on invalid output."""
        json_schema = schema.model_json_schema()
        instructions = (
            f"{system_prompt}\n\nReturn ONLY one JSON object matching this JSON Schema, no prose:\n"
            f"{json.dumps(json_schema, ensure_ascii=False)}"
        ).strip()
        errors: list[str] = []
        for provider in self.available_chain(role):
            try:
                resp = provider.generate(
                    prompt, system_prompt=instructions, temperature=temperature, json_schema=json_schema
                )
                data = resp.structured or extract_json_object(resp.content)
                if data is None:
                    raise ValueError("response contained no JSON object")
                result = schema.model_validate(data)
            except (ValidationError, ValueError) as exc:
                # Bad output is not an outage: try the next provider without a cooldown.
                errors.append(f"{provider.name}: invalid output ({exc})")
                continue
            except Exception as exc:  # noqa: BLE001
                self._cooldown_until[provider.name] = time.monotonic() + self.COOLDOWN_S
                errors.append(f"{provider.name}: {exc}")
                continue
            self.ledger.add(provider.name)
            return result, resp
        raise ProviderUnavailableError(f"No valid structured answer for role '{role}': {'; '.join(errors)}")
