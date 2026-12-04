"""Candidate persona helpers: every personal detail comes from master_profile.yaml, never source code."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class SignerNames:
    en: str
    zh_tw: str
    ja: str

    def for_lang(self, lang: str) -> str:
        """Signature line for a reply/cover letter in the given language."""
        if lang == "ja":
            return f"{self.ja}（{self.en}）" if self.ja and self.ja != self.en else self.en
        if lang == "zh_tw":
            return f"{self.zh_tw} ({self.en})" if self.zh_tw and self.zh_tw != self.en else self.en
        return self.en


def signer_names(profile: dict[str, Any] | None) -> SignerNames:
    ident = (profile or {}).get("identity", {}) or {}
    en = str(ident.get("full_name_en") or "").strip() or "Applicant"
    zh = str(ident.get("full_name_zh") or "").strip() or en
    ja = str(ident.get("full_name_ja") or "").strip() or en
    return SignerNames(en=en, zh_tw=zh, ja=ja)


def localized(profile: dict[str, Any] | None, section: str, lang: str) -> str:
    """Read `profile[section][lang]`, falling back to English."""
    block = (profile or {}).get(section, {}) or {}
    if not isinstance(block, dict):
        return ""
    return str(block.get(lang) or block.get("en") or "").strip()


def uncertified_language_notes(profile: dict[str, Any] | None) -> list[str]:
    """Human-readable notes like 'Japanese: N2 level (self-study) — NOT certified'."""
    notes: list[str] = []
    for lang in (profile or {}).get("languages", []) or []:
        if lang.get("certified"):
            continue
        name = str(lang.get("name", "")).strip()
        level = str(lang.get("level_en", "")).strip()
        if name:
            notes.append(f"{name}: {level} — NOT certified" if level else f"{name}: NOT certified")
    return notes


def candidate_brief(profile: dict[str, Any] | None) -> str:
    """One-paragraph candidate description for LLM system prompts, built only from the profile."""
    profile = profile or {}
    parts: list[str] = []
    headline = localized(profile, "headlines", "en")
    if headline:
        parts.append(f"Headline: {headline}.")
    summary = localized(profile, "summaries", "en")
    if summary:
        parts.append(f"Summary: {summary}")
    top_skills = (profile.get("skills", {}) or {}).get("top_skills", [])
    if top_skills:
        parts.append(f"Top skills: {', '.join(map(str, top_skills))}.")
    for lang in profile.get("languages", []) or []:
        name = str(lang.get("name", "")).strip()
        if name:
            cert = "certified" if lang.get("certified") else "not certified"
            parts.append(f"{name}: {lang.get('level_en', '')} ({cert}).")
    targeting = profile.get("targeting", {}) or {}
    for key, m in (targeting.get("markets", {}) or {}).items():
        if not m.get("enabled", True):
            continue
        locs = ", ".join(map(str, m.get("locations", [])))
        visa = "needs visa sponsorship" if m.get("visa_sponsorship_required") else "no visa needed"
        parts.append(f"Target market {key} (priority {m.get('priority', '?')}): {locs}; {visa}.")
    return " ".join(parts) or "No candidate profile loaded."
