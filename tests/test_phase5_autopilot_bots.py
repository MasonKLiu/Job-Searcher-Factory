"""Phase 5 tests: Autopilot runner, Discord/Telegram notifiers, and Telegram Control Bot."""

from __future__ import annotations

from pathlib import Path

from job_factory.core.autopilot import AutopilotRunner
from job_factory.core.config import FactorySettings
from job_factory.core.db import Database, JobRecord
from job_factory.core.state_machine import JobStatus
from job_factory.integrations.notifier import DiscordNotifier, TelegramNotifier
from job_factory.integrations.telegram_bot import TelegramControlBot


def test_discord_and_telegram_notifiers_dry_run() -> None:
    job = JobRecord(
        id=1,
        dedup_hash="n1",
        source="tokyodev",
        market="jp",
        company="Meetsmore",
        title="Senior Software Engineer",
        url="https://example.com/mm",
        salary_raw="¥10M ~ ¥13M",
        score=89.8,
    )
    discord = DiscordNotifier("https://discord.com/api/webhooks/test/token")
    res_d = discord.send_digest(title="Digest", summary_text="1 job", top_jobs=[job], dry_run=True)
    assert res_d.sent is True
    assert "dry_run" in res_d.detail

    tg = TelegramNotifier(bot_token="123:abc", chat_id="99999")
    res_t = tg.send_job_card(job, dry_run=True)
    assert res_t.sent is True


def test_telegram_control_bot_auth_and_callbacks(tmp_path: Path) -> None:
    db_path = tmp_path / "bot.db"
    settings = FactorySettings(
        factory_db_path=db_path,
        master_profile_path=Path("config/examples/master_profile.example.yaml"),
        stealth_blocklist_path=Path("config/examples/stealth_blocklist.example.yaml"),
        telegram_bot_token="123:fake",
        telegram_allowed_chat_id="777888",
    )
    db = Database(db_path)
    db.init_db()
    with db.session() as session:
        job = JobRecord(
            dedup_hash="tg1",
            source="tokyodev",
            market="jp",
            company="Synspective",
            title="FullStack Engineer",
            url="https://example.com/syn",
            score=85.0,
            status=JobStatus.PENDING_APPROVAL.value,
        )
        session.add(job)
        session.commit()
        job_id = job.id

    bot = TelegramControlBot(settings)
    assert bot.is_authorized("777888") is True
    assert bot.is_authorized("111222") is False

    status_out = bot.handle_command("/status")
    assert "pending_approval: 1" in status_out

    cb_out = bot.handle_callback(f"approve:{job_id}")
    assert "APPROVED" in cb_out

    with db.session() as session:
        updated = session.get(JobRecord, job_id)
        assert updated is not None
        assert updated.status == JobStatus.APPROVED.value


def test_autopilot_runner_cycle_offline(tmp_path: Path) -> None:
    db_path = tmp_path / "auto.db"
    settings = FactorySettings(
        factory_db_path=db_path,
        master_profile_path=Path("config/examples/master_profile.example.yaml"),
        stealth_blocklist_path=Path("config/examples/stealth_blocklist.example.yaml"),
        discord_webhook_url="https://discord.com/api/webhooks/mock/mock",
        telegram_bot_token="123:mock",
        telegram_allowed_chat_id="555",
    )
    db = Database(db_path)
    db.init_db()
    with db.session() as session:
        session.add(
            JobRecord(
                dedup_hash="ap1",
                source="tokyodev",
                market="jp",
                company="TopTokyo AI",
                title="Senior Full-Stack & AI Engineer",
                url="https://example.com/top",
                work_mode="hybrid",
                salary_raw="¥12M ~ ¥15M",
                visa_sponsorship="yes",
                language_requirement="english",
                description="Next.js, TypeScript, Go, Python, LLM, RAG, MCP, Docker.",
                status=JobStatus.DISCOVERED.value,
            )
        )
        session.commit()

    runner = AutopilotRunner(settings)
    report = runner.run_cycle(
        use_llm=False,
        skip_discovery=True,
        skip_inbox=True,
        notify=True,
        dry_run_notify=True,
    )
    assert report.evaluated == 1
    assert report.qualified == 1
    assert report.shortlist_count == 1
    assert len(report.notifications) == 2
    assert all(n.sent for n in report.notifications)
