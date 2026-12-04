"""Multi-provider router: subscription CLI driving, fallback, quota guard, structured output."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from pydantic import BaseModel

from job_factory.core.config import FactorySettings
from job_factory.core.providers import (
    LLMRouter,
    ProvidersConfig,
    ProviderSpec,
    ProviderUnavailableError,
    UsageLedger,
    load_providers_config,
    parse_cli_output,
)

FAKE_CLI = r'''
import json, os, sys
prompt = sys.stdin.read()
mode = os.environ.get("FAKE_MODE", "ok")
if mode == "fail":
    sys.stderr.write("rate limited"); sys.exit(3)
args = sys.argv[1:]
structured = None
if "--json-schema" in args:
    structured = {"score": 88, "rationale": "fits"}
print(json.dumps({
    "type": "result", "subtype": "success", "is_error": False,
    "result": json.dumps({"prompt": prompt, "args": args,
                          "has_key": "ANTHROPIC_API_KEY" in os.environ}),
    "structured_output": structured,
}))
'''


class Score(BaseModel):
    score: float
    rationale: str


def _settings(tmp_path: Path) -> FactorySettings:
    return FactorySettings(
        _env_file=None,
        providers_config_path=tmp_path / "none.yaml",
        llm_usage_path=tmp_path / "usage.json",
        gemini_api_key="",
        openai_api_key="",
        anthropic_api_key="",
    )


def _fake_cli(tmp_path: Path) -> list[str]:
    script = tmp_path / "fake_claude.py"
    script.write_text(FAKE_CLI, encoding="utf-8")
    return [sys.executable, str(script), "-p", "--output-format", "json"]


def test_parse_cli_output_envelope_and_error() -> None:
    text, structured = parse_cli_output(
        json.dumps({"type": "result", "subtype": "success", "result": "hi", "structured_output": {"a": 1}})
    )
    assert text == "hi" and structured == {"a": 1}
    assert parse_cli_output("plain text answer") == ("plain text answer", None)
    with pytest.raises(RuntimeError):
        parse_cli_output(json.dumps({"is_error": True, "result": "Not logged in"}))


def test_claude_cli_uses_stdin_system_flag_and_strips_api_key(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-not-leak")
    cfg = ProvidersConfig(
        providers={"claude": ProviderSpec(kind="claude_cli", command=_fake_cli(tmp_path), model="opus")},
        roles={"tailor": ["claude"]},
    )
    router = LLMRouter(_settings(tmp_path), cfg)
    resp = router.generate("tailor", "write a letter", system_prompt="be polite")
    payload = json.loads(resp.content)
    assert payload["prompt"] == "write a letter"
    assert payload["args"][-4:] == ["--model", "opus", "--system-prompt", "be polite"]
    assert payload["has_key"] is False  # billed to the subscription, not the API key
    assert router.ledger.count("claude") == 1


def test_structured_output_uses_cli_json_schema(tmp_path: Path) -> None:
    cfg = ProvidersConfig(
        providers={"claude": ProviderSpec(kind="claude_cli", command=_fake_cli(tmp_path))},
        roles={"evaluator": ["claude"]},
    )
    result, resp = LLMRouter(_settings(tmp_path), cfg).generate_structured("evaluator", "score it", Score)
    assert result.score == 88 and resp.provider == "claude"


def test_fallback_cooldown_and_daily_limit(tmp_path: Path, monkeypatch) -> None:
    failing = ProviderSpec(kind="claude_cli", command=_fake_cli(tmp_path))
    backup = ProviderSpec(kind="antigravity_cli", command=_fake_cli(tmp_path), prompt_via="stdin", daily_limit=1)
    cfg = ProvidersConfig(providers={"a": failing, "b": backup}, roles={"critic": ["a", "b"]})
    router = LLMRouter(_settings(tmp_path), cfg)

    monkeypatch.setenv("FAKE_MODE", "fail")
    with pytest.raises(ProviderUnavailableError):
        router.generate("critic", "x")
    assert router.skip_reason("a") == "cooling down after an error"

    monkeypatch.setenv("FAKE_MODE", "ok")
    router._cooldown_until.clear()
    router.providers["a"].spec.command = [sys.executable, "-c", "import sys; sys.exit(1)"]
    resp = router.generate("critic", "x")
    assert resp.provider == "b"  # fell back
    assert router.skip_reason("b") == "daily limit 1 reached"
    assert not router.is_available("critic")


def test_invalid_structured_output_falls_through(tmp_path: Path) -> None:
    junk = tmp_path / "junk.py"
    junk.write_text("print('no json here')", encoding="utf-8")
    cfg = ProvidersConfig(
        providers={
            "junk": ProviderSpec(kind="cli", command=[sys.executable, str(junk)]),
            "good": ProviderSpec(kind="claude_cli", command=_fake_cli(tmp_path)),
        },
        roles={"evaluator": ["junk", "good"]},
    )
    router = LLMRouter(_settings(tmp_path), cfg)
    result, resp = router.generate_structured("evaluator", "x", Score)
    assert resp.provider == "good" and result.rationale == "fits"
    assert router.skip_reason("junk") is None  # bad output is not an outage


def test_missing_cli_and_keys_are_skipped(tmp_path: Path) -> None:
    cfg = ProvidersConfig(
        providers={
            "ghost": ProviderSpec(kind="antigravity_cli", command=["definitely-not-installed-agy"]),
            "gem": ProviderSpec(kind="gemini", model="gemini-2.5-flash"),
        },
        roles={"researcher": ["ghost", "gem"]},
    )
    router = LLMRouter(_settings(tmp_path), cfg)
    assert "not found" in (router.skip_reason("ghost") or "")
    assert router.skip_reason("gem") == "GEMINI_API_KEY not set"
    assert not router.is_available("researcher")


def test_legacy_env_config_and_role_tiers(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    cfg = load_providers_config(settings)
    assert cfg.chain_for("evaluator") == ["fast"]
    assert cfg.chain_for("tailor") == ["strong"]
    assert cfg.providers["strong"].model == settings.llm_strong_model


def test_repo_providers_yaml_is_valid() -> None:
    cfg = ProvidersConfig.model_validate(
        __import__("yaml").safe_load(Path("config/providers.yaml").read_text(encoding="utf-8"))
    )
    for role, chain in cfg.roles.items():
        assert all(name in cfg.providers for name in chain), role


def test_usage_ledger_keeps_only_today(tmp_path: Path) -> None:
    path = tmp_path / "u.json"
    path.write_text(json.dumps({"2000-01-01": {"claude": 99}}), encoding="utf-8")
    ledger = UsageLedger(path)
    ledger.add("claude")
    assert ledger.count("claude") == 1
    assert "2000-01-01" not in json.loads(path.read_text(encoding="utf-8"))
