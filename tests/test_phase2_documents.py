"""Phase 2 tests: TailorAgent, AuditorAgent anti-hallucination/compliance, and DocumentFactory."""

from __future__ import annotations

from pathlib import Path

from job_factory.agents.auditor import AuditorAgent
from job_factory.agents.tailor import TailorAgent, TailoredHighlight, TailoredPackage
from job_factory.core.config import load_region_rules, load_yaml_file
from job_factory.core.db import Database, DocumentRecord, JobRecord
from job_factory.core.state_machine import JobStatus
from job_factory.documents.renderer import DocumentFactory

EXAMPLE_PROFILE = Path("config/examples/master_profile.example.yaml")


def _seed_job(db: Database, *, market: str, company: str, title: str, lang_req: str) -> int:
    with db.session() as session:
        job = JobRecord(
            dedup_hash=f"{market}-{company}-{title}",
            source="test",
            market=market,
            company=company,
            title=title,
            url="https://example.com/job",
            language_requirement=lang_req,
            description="Next.js, TypeScript, Go, Python, Rust, LLM, MCP, RAG, Docker.",
            score=89.0,
            status=JobStatus.QUALIFIED.value,
        )
        session.add(job)
        session.commit()
        return job.id


def test_generate_en_ats_cv_and_state_transition(tmp_path: Path) -> None:
    db = Database(Path(":memory:"))
    db.init_db()
    job_id = _seed_job(
        db,
        market="jp",
        company="Meetsmore",
        title="Senior Software Engineer - Platform",
        lang_req="english",
    )
    profile = load_yaml_file(EXAMPLE_PROFILE)
    factory = DocumentFactory(
        db=db,
        profile=profile,
        tailor_agent=TailorAgent(profile=profile, llm_client=None),
        output_root=tmp_path,
    )
    res = factory.generate_for_job(job_id, use_llm=False, render_pdf=False)
    assert res.audit.passed is True
    assert res.package.language == "en"
    doc_types = {a.doc_type for a in res.artifacts}
    assert doc_types == {"ats_cv", "cover_letter"}

    # Verify DB transitioned QUALIFIED -> DRAFTING -> PENDING_APPROVAL and saved DocumentRecords
    with db.session() as session:
        job = session.get(JobRecord, job_id)
        assert job is not None
        assert job.status == JobStatus.PENDING_APPROVAL.value
        docs = session.query(DocumentRecord).filter_by(job_id=job_id).all()
        assert len(docs) == 2


def test_generate_jp_dual_documents_rirekisho_and_shokumu(tmp_path: Path) -> None:
    db = Database(Path(":memory:"))
    db.init_db()
    job_id = _seed_job(
        db,
        market="jp",
        company="Synspective",
        title="フルスタックエンジニア",
        lang_req="ja_n2",
    )
    profile = load_yaml_file(EXAMPLE_PROFILE)
    factory = DocumentFactory(
        db=db,
        profile=profile,
        tailor_agent=TailorAgent(profile=profile, llm_client=None),
        output_root=tmp_path,
    )
    res = factory.generate_for_job(job_id, language_override="ja", use_llm=False, render_pdf=False)
    assert res.audit.passed is True
    doc_types = {a.doc_type for a in res.artifacts}
    assert doc_types == {"rirekisho", "shokumu_keirekisho", "cover_letter"}

    rirekisho_html = (res.output_dir / "rirekisho_ja.html").read_text(encoding="utf-8")
    shokumu_html = (res.output_dir / "shokumu_keirekisho_ja.html").read_text(encoding="utf-8")
    cover_md = (res.output_dir / "cover_letter_ja.md").read_text(encoding="utf-8")

    assert "履 歴 書" in rirekisho_html
    assert "N2レベル（独学、JLPT受験準備中）" in rirekisho_html
    assert "職 務 経 歴 書" in shokumu_html
    assert "よろしくお願い申し上げます" in cover_md


def test_generate_tw_resume(tmp_path: Path) -> None:
    db = Database(Path(":memory:"))
    db.init_db()
    job_id = _seed_job(
        db,
        market="tw",
        company="數匯智控",
        title="AI應用工程師",
        lang_req="zh_tw",
    )
    profile = load_yaml_file(EXAMPLE_PROFILE)
    factory = DocumentFactory(
        db=db,
        profile=profile,
        tailor_agent=TailorAgent(profile=profile, llm_client=None),
        output_root=tmp_path,
    )
    res = factory.generate_for_job(job_id, use_llm=False, render_pdf=False)
    assert res.audit.passed is True
    assert {a.doc_type for a in res.artifacts} == {"modern_resume", "cover_letter"}


def test_auditor_blocks_hallucinations_unverified_jlpt_and_uk_pii() -> None:
    profile = load_yaml_file(EXAMPLE_PROFILE)
    uk_rules = load_region_rules("uk")
    auditor = AuditorAgent()

    bad_pkg = TailoredPackage(
        job_id=99,
        company="London AI",
        job_title="Senior Engineer",
        market="uk",
        language="en",
        doc_types=["ats_cv"],
        headline="Certified JLPT N2 Engineer",
        summary="Passed JLPT N2 and built fake rocket.",
        selected_highlights=[
            TailoredHighlight(source_id="fabricated-metric-999", text="Invented 1000x speedup")
        ],
    )
    report = auditor.audit(
        package=bad_pkg,
        rendered_texts={"ats_cv": '<html><body><img src="face.jpg"/></body></html>'},
        profile=profile,
        region_rules=uk_rules,
    )
    assert report.passed is False
    codes = {f.code for f in report.findings}
    assert "UNGROUNDED_HIGHLIGHT" in codes
    assert "UNVERIFIED_JLPT_CLAIM" in codes
    assert "FORBIDDEN_PHOTO_PII" in codes
