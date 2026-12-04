"""TailorAgent: SSOT-grounded multilingual resume & cover letter tailoring."""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, Field

from job_factory.core.config import FactorySettings, load_master_profile
from job_factory.core.db import JobRecord
from job_factory.core.llm import LLMClient


class TailoredHighlight(BaseModel):
    source_id: str
    text: str
    relevance_score: int = 0


class TailoredProject(BaseModel):
    source_id: str
    name: str
    url: str
    description: str
    relevance_score: int = 0


class TailoredPackage(BaseModel):
    """Structured content package produced by TailorAgent and consumed by Renderer Bot."""

    job_id: int
    company: str
    job_title: str
    market: str  # jp | tw | uk
    language: str  # en | ja | zh_tw
    doc_types: list[str]
    headline: str
    summary: str
    selected_highlights: list[TailoredHighlight] = Field(default_factory=list)
    selected_projects: list[TailoredProject] = Field(default_factory=list)
    skills_grouped: dict[str, list[str]] = Field(default_factory=dict)
    motivation_text: str = ""
    cover_letter_subject: str = ""
    cover_letter_body: str = ""
    used_llm: bool = False


def resolve_language_and_docs(job: JobRecord, language_override: str | None = None) -> tuple[str, list[str]]:
    """Choose target language and required document set based on market & JD language."""
    if language_override:
        lang = language_override.lower()
    elif job.market == "tw":
        lang = "zh_tw"
    elif job.market == "uk":
        lang = "en"
    else:
        # Japan: English-first boards (TokyoDev / English JD) default to EN ATS CV;
        # Japanese-required roles default to JP dual-document set.
        lang = "en" if job.language_requirement == "english" else "ja"

    if lang == "ja":
        return "ja", ["rirekisho", "shokumu_keirekisho", "cover_letter"]
    if lang == "zh_tw":
        return "zh_tw", ["modern_resume", "cover_letter"]
    return "en", ["ats_cv", "cover_letter"]


def _relevance_hits(tags: list[str], text: str, jd_lower: str) -> int:
    score = 0
    for tag in tags:
        if re.search(rf"(?<!\w){re.escape(tag.lower())}(?!\w)", jd_lower):
            score += 3
    for token in ("next.js", "typescript", "react", "vue", "go", "python", "rust", ".net", "graphql", "llm", "ai", "rag", "mcp", "docker"):
        if token in text.lower() and token in jd_lower:
            score += 2
    return score


def _build_default_cover_letter(
    profile: dict[str, Any],
    job: JobRecord,
    lang: str,
    top_highlights: list[TailoredHighlight],
) -> tuple[str, str, str]:
    """Return (subject, motivation_text, cover_letter_body) strictly grounded in SSOT."""
    ident = profile.get("identity", {})
    name_en = ident.get("full_name_en", "Mason Liu")
    name_zh = ident.get("full_name_zh", "劉孟澤")
    name_ja = ident.get("full_name_ja", "劉 孟澤")
    github = ident.get("links", {}).get("github", "")
    portfolio = ident.get("links", {}).get("portfolio", "")

    bullet_lines = [f"- {h.text}" for h in top_highlights[:3]]

    if lang == "ja":
        subject = f"【中途採用応募】{job.title} の応募について（{name_ja}）"
        motivation = (
            f"貴社の「{job.title}」ポジションに強く惹かれ応募いたしました。"
            f"これまで5年間、日米欧中台の5拠点で稼働するERP/MESおよびeRMA基盤の刷新と"
            f"5名チームの技術リードを担当し、さらに社内オンプレミスLLM導入やマルチエージェント開発基盤の構築を推進してまいりました。"
            f"培ったフルスタック開発力とAIエンジニアリングの実績を活かし、貴社のプロダクト成長に貢献したいと考えております。"
        )
        body = "\n".join(
            [
                f"{job.company} 採用ご担当者様",
                "",
                f"初めてご連絡いたします。{name_ja}（Mason Liu）と申します。",
                f"このたび貴社の「{job.title}」の募集要項を拝見し、ぜひ応募させていただきたくご連絡いたしました。",
                "",
                motivation,
                "",
                "【主な実績】",
                *bullet_lines,
                "",
                "履歴書および職務経歴書を添付いたしましたので、ご査収いただけますと幸いです。",
                "現在在職中ですが、オンライン面談やカジュアル面談の機会を頂戴できましたら幸いです。",
                f"GitHub: {github} / Portfolio: {portfolio}",
                "",
                "お忙しいところ恐れ入りますが、何卒よろしくお願い申し上げます。",
                "",
                f"{name_ja}（{name_en}）",
                f"Email: {ident.get('email', '')}",
            ]
        )
        return subject, motivation, body

    if lang == "zh_tw":
        subject = f"應徵 {job.title} — {name_zh}（{name_en}）"
        motivation = (
            f"您好，看到貴公司招募「{job.title}」深感興趣。過去五年我帶領 5 人工程團隊，"
            f"負責橫跨台、中、美、法、日五據點的企業平台（eRMA / MES / ERP）現代化，"
            f"並實際落地地端 LLM、Multi-Agent 與 MCP/RAG 開發流程，期盼能將跨國系統架構與 AI 實戰經驗帶入貴團隊。"
        )
        body = "\n".join(
            [
                f"{job.company} 招募團隊 您好：",
                "",
                motivation,
                "",
                "核心實績摘要：",
                *bullet_lines,
                "",
                f"附上我的最新履歷，也歡迎參考我的開源作品與作品集（GitHub: {github} ｜ Portfolio: {portfolio}）。",
                "目前在職中，非常期待有機會進一步面談交流，謝謝您撥冗審閱！",
                "",
                "祝 商祺",
                f"{name_zh}（{name_en}）",
                f"Email: {ident.get('email', '')} ｜ Phone: {ident.get('phone_tw', '')}",
            ]
        )
        return subject, motivation, body

    # English (Tokyo English-first / UK / Global)
    subject = f"Application for {job.title} — {name_en}"
    motivation = (
        f"I am excited to apply for the {job.title} role at {job.company}. "
        f"Over the past five years, I have led a team of 5 engineers modernizing mission-critical "
        f"enterprise platforms across 5 global regions (TW/CN/US/FR/JP) while shipping production "
        f"AI/LLM systems, multi-agent frameworks, and MCP/RAG tooling."
    )
    body = "\n".join(
        [
            f"Dear {job.company} Hiring Team,",
            "",
            motivation,
            "",
            "Selected highlights relevant to this role:",
            *bullet_lines,
            "",
            f"I have attached my tailored CV for your review. You can also explore my open-source work at {github} and portfolio at {portfolio}.",
            "I would welcome the opportunity to discuss how my full-stack architecture and AI engineering experience can contribute to your team.",
            "",
            "Best regards,",
            name_en,
            f"Email: {ident.get('email', '')}",
        ]
    )
    return subject, motivation, body


class TailorAgent:
    """Selects and tailors SSOT career content for a specific job and regional format."""

    def __init__(
        self,
        profile: dict[str, Any],
        llm_client: LLMClient | None = None,
    ) -> None:
        self.profile = profile
        self.llm_client = llm_client

    @classmethod
    def from_settings(cls, settings: FactorySettings | None = None) -> TailorAgent:
        cfg = settings or FactorySettings()
        profile = load_master_profile(cfg)
        llm = LLMClient(cfg) if cfg.has_active_llm_credentials() else None
        return cls(profile=profile, llm_client=llm)

    def tailor(
        self,
        job: JobRecord,
        *,
        language_override: str | None = None,
        use_llm: bool = True,
    ) -> TailoredPackage:
        lang, doc_types = resolve_language_and_docs(job, language_override)
        jd_lower = f"{job.title} {job.description}".lower()

        # 1. Rank & select highlights strictly from Master Profile SSOT
        raw_highlights: list[TailoredHighlight] = []
        for exp in self.profile.get("experiences", []):
            for h in exp.get("highlights", []):
                text = str(h.get(lang) or h.get("en") or "").strip()
                if not text:
                    continue
                rel = _relevance_hits(list(h.get("tags", [])), text, jd_lower)
                raw_highlights.append(
                    TailoredHighlight(source_id=str(h["id"]), text=text, relevance_score=rel)
                )
        raw_highlights.sort(key=lambda item: item.relevance_score, reverse=True)
        selected_highlights = raw_highlights[:7]

        # 2. Rank & select open-source projects strictly from Master Profile SSOT
        raw_projects: list[TailoredProject] = []
        for proj in self.profile.get("projects", []):
            desc = str(proj.get(lang) or proj.get("en") or "").strip()
            rel = _relevance_hits(list(proj.get("tags", [])), desc, jd_lower)
            raw_projects.append(
                TailoredProject(
                    source_id=str(proj["id"]),
                    name=str(proj["name"]),
                    url=str(proj.get("url", "")),
                    description=desc,
                    relevance_score=rel,
                )
            )
        raw_projects.sort(key=lambda item: item.relevance_score, reverse=True)
        selected_projects = raw_projects[:3]

        headline = str(self.profile.get("headlines", {}).get(lang) or self.profile.get("headlines", {}).get("en", ""))
        summary = str(self.profile.get("summaries", {}).get(lang) or self.profile.get("summaries", {}).get("en", ""))
        subject, motivation, cover_body = _build_default_cover_letter(
            self.profile, job, lang, selected_highlights
        )

        used_llm = False
        if use_llm and self.llm_client is not None:
            refined = self._refine_motivation_with_llm(job, lang, motivation)
            if refined:
                motivation = refined
                _, _, cover_body = _build_default_cover_letter(
                    self.profile, job, lang, selected_highlights
                )
                cover_body = cover_body.replace(
                    _build_default_cover_letter(self.profile, job, lang, selected_highlights)[1],
                    motivation,
                )
                used_llm = True

        skills = self.profile.get("skills", {})
        skills_grouped = {
            "AI / LLM": list(skills.get("ai_llm", [])),
            "Frontend": list(skills.get("frontend", [])),
            "Backend": list(skills.get("backend", [])),
            "Data & Infra": list(skills.get("data_infra", [])),
            "Leadership & Domain": list(skills.get("domain_leadership", [])),
        }

        return TailoredPackage(
            job_id=job.id or 0,
            company=job.company,
            job_title=job.title,
            market=job.market,
            language=lang,
            doc_types=doc_types,
            headline=headline,
            summary=summary,
            selected_highlights=selected_highlights,
            selected_projects=selected_projects,
            skills_grouped=skills_grouped,
            motivation_text=motivation,
            cover_letter_subject=subject,
            cover_letter_body=cover_body,
            used_llm=used_llm,
        )

    def _refine_motivation_with_llm(self, job: JobRecord, lang: str, draft: str) -> str | None:
        if self.llm_client is None:
            return None
        system_prompt = (
            "You are a career communications specialist. Rewrite the candidate's motivation paragraph "
            "to resonate specifically with the job description while staying 100% factual to the draft. "
            "NEVER invent metrics, degrees, or JLPT certificates (Japanese is N2 self-study, NOT yet certified). "
            f"Output ONLY the single polished paragraph in language='{lang}'."
        )
        prompt = f"Company: {job.company}\nRole: {job.title}\nJD:\n{job.description[:1200]}\n\nDraft:\n{draft}"
        try:
            resp = self.llm_client.generate(prompt, system_prompt=system_prompt, tier="strong", temperature=0.3)
            cleaned = resp.content.strip()
            return cleaned if len(cleaned) >= 40 else None
        except Exception:  # noqa: BLE001
            return None
