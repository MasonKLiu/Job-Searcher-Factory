"""Phase 5 Autopilot Runner: daily discovery -> scoring -> shortlist -> inbox sync -> notifications."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from job_factory.agents.council import Council, council_settings, evaluate_pending_with_council
from job_factory.agents.evaluator import EvaluatorAgent
from job_factory.core.config import FactorySettings
from job_factory.core.db import Database
from job_factory.core.providers import LLMRouter
from job_factory.discovery.pipeline import DiscoveryPipeline, DiscoverySummary
from job_factory.discovery.reporter import export_shortlist
from job_factory.inbox.watcher import InboxSyncSummary, InboxWatcher
from job_factory.integrations.notifier import DiscordNotifier, NotificationResult, TelegramNotifier


@dataclass
class AutopilotReport:
    discovery: DiscoverySummary = field(default_factory=DiscoverySummary)
    evaluated: int = 0
    qualified: int = 0
    council_meetings: int = 0
    council_pursue: int = 0
    shortlist_path: Path | None = None
    shortlist_count: int = 0
    inbox: InboxSyncSummary = field(default_factory=InboxSyncSummary)
    due_followups: int = 0
    notifications: list[NotificationResult] = field(default_factory=list)


class AutopilotRunner:
    """Executes one complete daily career-ops cycle safely (never auto-sends applications)."""

    def __init__(self, settings: FactorySettings | None = None) -> None:
        self.settings = settings or FactorySettings()
        self.db = Database(self.settings.factory_db_path)
        self.db.init_db()

    def run_cycle(
        self,
        *,
        market: str = "all",
        limit_per_source: int = 15,
        min_score: float = 70.0,
        use_llm: bool = True,
        skip_discovery: bool = False,
        skip_inbox: bool = False,
        notify: bool = True,
        dry_run_notify: bool = False,
        use_council: bool = True,
    ) -> AutopilotReport:
        report = AutopilotReport()

        # 1. Discovery (Bot Team)
        if not skip_discovery:
            pipeline = DiscoveryPipeline.from_settings(self.settings)
            report.discovery = pipeline.run(market_filter=market, limit_per_source=limit_per_source)

        # 2. Opportunity Scoring (EvaluatorAgent)
        evaluator = EvaluatorAgent.from_settings(self.settings)
        score_summary = evaluator.score_pending_jobs(limit=100, use_llm=use_llm)
        report.evaluated = score_summary.evaluated
        report.qualified = score_summary.qualified

        # 2b. Agent Council: debate the most promising jobs (only when an LLM is usable)
        if use_llm and use_council:
            council = Council(db=self.db, profile=evaluator.profile, router=LLMRouter(self.settings))
            if council.is_available("evaluate"):
                min_baseline, max_jobs = council_settings(evaluator.rubric)
                outcomes = evaluate_pending_with_council(
                    council,
                    qualify_min_score=float(evaluator.rubric.get("thresholds", {}).get("qualify_min_score", 70)),
                    min_baseline=min_baseline,
                    limit=max_jobs,
                )
                report.council_meetings = len(outcomes)
                report.council_pursue = sum(1 for o in outcomes if o.verdict == "pursue")

        # 3. Export Daily Shortlist
        out_path, top_jobs = export_shortlist(self.db, min_score=min_score)
        report.shortlist_path = out_path
        report.shortlist_count = len(top_jobs)

        # 4. Inbox Sync & Follow-ups (Phase 4)
        watcher = InboxWatcher.from_settings(self.settings)
        if not skip_inbox:
            report.inbox = watcher.sync_from_gmail(use_llm=use_llm)
        report.due_followups = len(watcher.find_due_followups(days=7))

        # 5. Mobile / Chat Push Digest (Discord + Telegram)
        if notify:
            summary_text = (
                f"New Discovered: {report.discovery.new_discovered} (Stealth Blocked: {report.discovery.stealth_blocked})\n"
                f"Newly Qualified: {report.qualified} | Total Shortlist (>={min_score:.0f}): {report.shortlist_count}\n"
                f"Agent Council: {report.council_meetings} meetings, {report.council_pursue} worth pursuing\n"
                f"Inbox New: {report.inbox.new_emails} | Replies Drafted: {report.inbox.replies_drafted} | "
                f"Follow-ups Due: {report.due_followups}"
            )
            discord = DiscordNotifier(self.settings.discord_webhook_url)
            if discord.is_configured():
                report.notifications.append(
                    discord.send_digest(
                        title="Job-Searcher-Factory Daily Autopilot Digest",
                        summary_text=summary_text,
                        top_jobs=top_jobs,
                        dry_run=dry_run_notify,
                    )
                )

            tg = TelegramNotifier.from_settings(self.settings)
            if tg.is_configured():
                report.notifications.append(
                    tg.send_message(
                        f"Job-Searcher-Factory Daily Digest\n\n{summary_text}",
                        dry_run=dry_run_notify,
                    )
                )
                for job in top_jobs[:3]:
                    tg.send_job_card(job, dry_run=dry_run_notify)

        return report
