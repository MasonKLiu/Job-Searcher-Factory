"""Command-line interface for Job-Searcher-Factory."""

from __future__ import annotations

import typer
from rich.console import Console
from rich.table import Table

from job_factory.agents.council import (
    ROLES,
    Council,
    council_settings,
    evaluate_pending_with_council,
)
from job_factory.agents.evaluator import EvaluatorAgent
from job_factory.core.autopilot import AutopilotRunner
from job_factory.core.config import (
    FactorySettings,
    load_master_profile,
    load_stealth_blocklist,
)
from job_factory.core.db import CouncilSessionRecord, Database, EmailRecord, JobRecord
from job_factory.core.providers import LLMRouter, ProviderUnavailableError
from job_factory.core.stealth import StealthGuard
from job_factory.discovery.pipeline import DiscoveryPipeline
from job_factory.discovery.reporter import export_shortlist
from job_factory.documents.renderer import DocumentFactory
from job_factory.execution.dispatcher import ApplicationDispatcher
from job_factory.inbox.watcher import InboxWatcher
from job_factory.integrations.telegram_bot import TelegramControlBot
from job_factory.ui.dashboard import serve_dashboard

app = typer.Typer(help="Job-Searcher-Factory: AI-driven multilingual career-ops factory.")
console = Console()


@app.command()
def init() -> None:
    """Initialize SQLite database and verify local profile & stealth guardrails."""
    settings = FactorySettings()
    db = Database(settings.factory_db_path)
    db.init_db()
    console.print(f"[green]OK[/green] Database initialized at: {settings.factory_db_path}")


@app.command()
def doctor() -> None:
    """Run Phase 0 healthchecks (SSOT profile, stealth blocklist, DB, LLM config)."""
    settings = FactorySettings()
    table = Table(title="Job-Searcher-Factory Healthcheck")
    table.add_column("Component", style="cyan")
    table.add_column("Status", style="bold")
    table.add_column("Details")

    # 1. Master Profile
    try:
        profile = load_master_profile(settings)
        name = profile.get("identity", {}).get("full_name_en", "Unknown")
        primary = profile.get("targeting", {}).get("primary_market", "?")
        backup = profile.get("targeting", {}).get("backup_market", "?")
        table.add_row(
            "Master Profile SSOT",
            "[green]OK[/green]",
            f"{name} (primary={primary}, backup={backup})",
        )
    except (FileNotFoundError, OSError, ValueError) as exc:
        table.add_row("Master Profile SSOT", "[red]MISSING[/red]", str(exc))

    # 2. Stealth Blocklist
    try:
        bl = load_stealth_blocklist(settings)
        n_comp = len(bl.get("blocked_companies", []))
        n_dom = len(bl.get("blocked_domains", []))
        table.add_row(
            "Stealth Blocklist",
            "[green]OK[/green]",
            f"{n_comp} companies, {n_dom} domains protected",
        )
    except (FileNotFoundError, OSError, ValueError) as exc:
        table.add_row("Stealth Blocklist", "[red]MISSING[/red]", str(exc))

    # 3. Database
    db_exists = settings.factory_db_path.exists()
    table.add_row(
        "SQLite DB",
        "[green]OK[/green]" if db_exists else "[yellow]NOT INIT[/yellow]",
        str(settings.factory_db_path),
    )

    # 4. LLM Provider
    router = LLMRouter(settings)
    for role in ("evaluator", "tailor", "comms"):
        usable = [p.name for p in router.available_chain(role)]
        table.add_row(
            f"LLM role: {role}",
            "[green]READY[/green]" if usable else "[yellow]RULES ONLY[/yellow]",
            " → ".join(usable) or "no usable provider (see `jobfactory providers`)",
        )

    # 5. HITL Guardrail
    hitl = not settings.auto_send_without_approval
    table.add_row(
        "HITL Approval Gate",
        "[green]ENFORCED[/green]" if hitl else "[red]DISABLED[/red]",
        f"auto_send_without_approval={settings.auto_send_without_approval}",
    )

    console.print(table)


@app.command()
def providers() -> None:
    """Show every LLM provider (API keys + Claude Code / Antigravity CLIs) and each role's chain."""
    settings = FactorySettings()
    router = LLMRouter(settings)
    ptable = Table(title="LLM Providers")
    ptable.add_column("Name", style="cyan")
    ptable.add_column("Kind")
    ptable.add_column("Model")
    ptable.add_column("Status")
    ptable.add_column("Used today")
    for name, prov in router.providers.items():
        reason = router.skip_reason(name)
        limit = prov.spec.daily_limit
        ptable.add_row(
            name,
            prov.spec.kind,
            prov.spec.model or "(default)",
            "[green]usable[/green]" if reason is None else f"[yellow]{reason}[/yellow]",
            f"{router.ledger.count(name)}" + (f" / {limit}" if limit else ""),
        )
    console.print(ptable)
    rtable = Table(title="Role routing (fallback order)")
    rtable.add_column("Role", style="cyan")
    rtable.add_column("Chain")
    for role in sorted(set(router.config.roles) | {"evaluator", "tailor", "comms"}):
        chain = router.config.chain_for(role)
        rtable.add_row(
            role,
            " → ".join(n if router.skip_reason(n) is None else f"[dim]{n}[/dim]" for n in chain),
        )
    console.print(rtable)
    console.print(f"Config: {settings.providers_config_path} (dim = currently skipped)")


@app.command("llm-test")
def llm_test(
    role: str = typer.Option("strong", "--role", "-r", help="Role to route, e.g. evaluator / tailor / critic"),
    prompt: str = typer.Option("用一句繁體中文自我介紹你是哪個模型。", "--prompt", "-p"),
) -> None:
    """Send one tiny prompt through a role's chain to verify a subscription CLI or API key works."""
    router = LLMRouter(FactorySettings())
    try:
        resp = router.generate(role, prompt)
    except ProviderUnavailableError as exc:
        console.print(f"[red]FAILED[/red] {exc}")
        raise typer.Exit(code=1) from exc
    console.print(f"[green]OK[/green] provider={resp.provider} model={resp.model}\n{resp.content.strip()[:800]}")


@app.command("council")
def council_evaluate(
    job_id: int | None = typer.Option(None, "--job", "-j", help="Convene a meeting for one job only"),
    limit: int = typer.Option(5, "--limit", "-l", help="Max meetings this run (~6 LLM calls each)"),
) -> None:
    """Convene Agent Council evaluation meetings (researcher, matcher, critic debate; captain decides)."""
    settings = FactorySettings()
    agent = EvaluatorAgent.from_settings(settings)
    council = Council(db=agent.db, profile=agent.profile, router=LLMRouter(settings))
    if not council.is_available("evaluate"):
        console.print("[yellow]No usable provider for captain/matcher. Run `jobfactory providers`.[/yellow]")
        raise typer.Exit(code=1)
    min_baseline, _ = council_settings(agent.rubric)
    outcomes = evaluate_pending_with_council(
        council,
        qualify_min_score=float(agent.rubric.get("thresholds", {}).get("qualify_min_score", 70)),
        min_baseline=min_baseline,
        limit=limit,
        job_id=job_id,
    )
    if not outcomes:
        console.print("No jobs waiting for a council meeting.")
    for o in outcomes:
        console.print(f"[cyan]{o.verdict or o.status}[/cyan] score={o.score} calls={o.llm_calls} — {o.summary}")


@app.command("council-log")
def council_log(job_id: int = typer.Argument(..., help="Job ID whose council meetings to print")) -> None:
    """Print every Agent Council meeting transcript for a job."""
    db = Database(FactorySettings().factory_db_path)
    db.init_db()
    with db.session() as session:
        meetings = (
            session.query(CouncilSessionRecord)
            .filter_by(job_id=job_id)
            .order_by(CouncilSessionRecord.created_at)
            .all()
        )
        if not meetings:
            console.print(f"No council meetings for job #{job_id}.")
            return
        for m in meetings:
            console.rule(f"{m.meeting} · {m.verdict or m.status} · score={m.score} · {m.llm_calls} calls")
            for msg in m.messages:
                title = ROLES[msg.role].title_zh if msg.role in ROLES else msg.role
                console.print(
                    f"[bold]R{msg.round} {title}[/bold] [dim]{msg.kind} {msg.provider}[/dim]\n  {msg.content}"
                )


@app.command("check-stealth")
def check_stealth(
    company: str = typer.Argument(..., help="Company name to test against stealth blocklist"),
    title: str = typer.Option("", "--title", "-t", help="Optional job title"),
    url: str = typer.Option("", "--url", "-u", help="Optional job URL"),
) -> None:
    """Verify whether a job would be blocked by the in-job Stealth Guard."""
    settings = FactorySettings()
    guard = StealthGuard.from_yaml(settings.stealth_blocklist_path)
    result = guard.check_job(company=company, title=title, url=url)
    if result.allowed:
        console.print(f"[green]ALLOWED[/green] '{company}' passed stealth checks.")
    else:
        console.print(f"[red]BLOCKED[/red] {result.reason}")


@app.command()
def status() -> None:
    """Show job pipeline counts by state."""
    settings = FactorySettings()
    db = Database(settings.factory_db_path)
    db.init_db()
    with db.session() as session:
        rows = session.query(JobRecord.status).all()
    counts: dict[str, int] = {}
    for (st,) in rows:
        counts[st] = counts.get(st, 0) + 1
    if not counts:
        console.print("[yellow]No jobs tracked yet. Ready for Phase 1 discovery.[/yellow]")
        return
    table = Table(title="Job Pipeline Status")
    table.add_column("Status")
    table.add_column("Count", justify="right")
    for k, v in sorted(counts.items()):
        table.add_row(k, str(v))
    console.print(table)


@app.command()
def discover(
    market: str = typer.Option("all", "--market", "-m", help="Target market: jp | tw | uk | all"),
    source: str | None = typer.Option(None, "--source", "-s", help="Specific adapter (e.g. tokyodev, 104)"),
    limit: int = typer.Option(15, "--limit", "-l", help="Max jobs fetched per source"),
) -> None:
    """Run regional job scrapers, deduplicate, and enforce StealthGuard."""
    pipeline = DiscoveryPipeline.from_settings()
    summary = pipeline.run(market_filter=market, source_filter=source, limit_per_source=limit)
    console.print(
        f"[green]Discovery done[/green] fetched={summary.fetched} "
        f"new={summary.new_discovered} stealth_blocked={summary.stealth_blocked} "
        f"duplicates={summary.duplicates_skipped}"
    )
    for err in summary.errors:
        console.print(f"[yellow]WARN[/yellow] {err}")


@app.command()
def score(
    limit: int = typer.Option(50, "--limit", "-l", help="Max jobs to evaluate"),
    no_llm: bool = typer.Option(False, "--no-llm", help="Use deterministic rule-based scoring only"),
    rescore: bool = typer.Option(False, "--rescore", help="Re-evaluate already scored non-stealth-blocked jobs"),
) -> None:
    """Score discovered jobs using EvaluatorAgent (LLM + deterministic fallback)."""
    agent = EvaluatorAgent.from_settings()
    summary = agent.score_pending_jobs(limit=limit, use_llm=not no_llm, rescore=rescore)
    console.print(
        f"[green]Scoring done[/green] evaluated={summary.evaluated} "
        f"qualified={summary.qualified} filtered_out={summary.filtered_out} "
        f"llm_calls={summary.llm_calls}"
    )


@app.command()
def shortlist(
    min_score: float = typer.Option(70.0, "--min-score", help="Minimum score for recommended shortlist"),
    export: bool = typer.Option(True, "--export/--no-export", help="Write daily Markdown report"),
) -> None:
    """Display qualified jobs and optionally export daily Markdown shortlist."""
    settings = FactorySettings()
    db = Database(settings.factory_db_path)
    db.init_db()
    out_path, jobs = export_shortlist(db, min_score=min_score)
    if not jobs:
        console.print("[yellow]No qualified jobs above threshold yet.[/yellow]")
        return

    table = Table(title=f"Qualified Shortlist (score >= {min_score:.0f})")
    table.add_column("ID", justify="right")
    table.add_column("Mkt")
    table.add_column("Score", justify="right", style="bold green")
    table.add_column("Company")
    table.add_column("Title")
    table.add_column("Visa / Lang")
    for job in jobs[:25]:
        table.add_row(
            str(job.id),
            job.market.upper(),
            f"{job.score or 0:.1f}",
            job.company[:28],
            job.title[:40],
            f"{job.visa_sponsorship}/{job.language_requirement}",
        )
    console.print(table)
    if export:
        console.print(f"[cyan]Exported Markdown shortlist:[/cyan] {out_path}")


@app.command()
def draft(
    job_id: int = typer.Argument(..., help="Database Job ID to generate tailored resume & cover letter for"),
    lang: str | None = typer.Option(None, "--lang", help="Override language: en | ja | zh_tw"),
    no_llm: bool = typer.Option(False, "--no-llm", help="Skip LLM motivation rewrite and use SSOT directly"),
    no_pdf: bool = typer.Option(False, "--no-pdf", help="Skip headless browser PDF rendering (HTML only)"),
    council: bool = typer.Option(
        True, "--council/--no-council", help="Let the Agent Council write, review and revise the cover letter"
    ),
) -> None:
    """Generate compliant tailored resume PDF(s) + cover letter and run AuditorAgent checks."""
    factory = DocumentFactory.from_settings()
    result = factory.generate_for_job(
        job_id=job_id,
        language_override=lang,
        use_llm=not no_llm,
        render_pdf=not no_pdf,
        use_council=council,
    )
    if result.council_session_id:
        console.print(
            f"[cyan]Agent Council[/cyan] verdict={result.council_verdict} "
            f"(see `jobfactory council-log {job_id}`)"
        )
    status_badge = "[green]AUDIT PASSED[/green]" if result.audit.passed else "[red]AUDIT FAILED[/red]"
    console.print(
        f"{status_badge} Job #{job_id} ({result.package.company} — {result.package.job_title}) "
        f"[lang={result.package.language}]"
    )
    for art in result.artifacts:
        target = art.pdf_path or art.text_path or art.html_path
        console.print(f"  - {art.doc_type}: {target}")
    for finding in result.audit.findings:
        color = "red" if finding.severity == "error" else "yellow"
        console.print(f"  [{color}]{finding.severity.upper()}[/{color}] {finding.code}: {finding.message}")


@app.command()
def approve(
    job_id: int = typer.Argument(..., help="Job ID in PENDING_APPROVAL state to approve"),
    comment: str = typer.Option("Approved via CLI", "--comment", "-c", help="Approval note"),
) -> None:
    """Approve a drafted job application (Human-in-the-Loop gate)."""
    dispatcher = ApplicationDispatcher.from_settings()
    job = dispatcher.approve_job(job_id, comment=comment)
    console.print(f"[green]APPROVED[/green] Job #{job.id} ({job.company} — {job.title})")


@app.command()
def skip(
    job_id: int = typer.Argument(..., help="Job ID to skip"),
    comment: str = typer.Option("Skipped via CLI", "--comment", "-c", help="Skip reason"),
) -> None:
    """Skip a job so it will not be applied to."""
    dispatcher = ApplicationDispatcher.from_settings()
    job = dispatcher.skip_job(job_id, comment=comment)
    console.print(f"[yellow]SKIPPED[/yellow] Job #{job.id} ({job.company} — {job.title})")


@app.command("apply")
def apply_job(
    job_id: int = typer.Argument(..., help="APPROVED Job ID to dispatch"),
    send: bool = typer.Option(False, "--send", help="Send email live instead of creating a Gmail Draft"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Simulate Gmail delivery without calling API"),
) -> None:
    """Dispatch an APPROVED job via Channel Evaluator (Email / ATS manifest / Assisted Pack)."""
    dispatcher = ApplicationDispatcher.from_settings()
    res = dispatcher.dispatch(job_id, send_email_live=send, dry_run=dry_run)
    if dry_run:
        label = "[cyan]DRY-RUN[/cyan] (CRM unchanged)"
    elif res.mode == "gmail_sent":
        label = "[green]APPLIED[/green]"
    else:
        label = "[yellow]READY_TO_SUBMIT[/yellow] (send/submit it, then run `jobfactory submitted <id>`)"
    console.print(
        f"{label} Job #{res.job_id} channel={res.channel} mode={res.mode}\n"
        f"  artifact: {res.artifact_path}\n  notes: {res.notes}"
    )


@app.command("submitted")
def mark_submitted(
    job_id: int = typer.Argument(..., help="READY_TO_SUBMIT Job ID you have sent/submitted yourself"),
    comment: str = typer.Option("Submitted by human", "--comment", "-c"),
) -> None:
    """Confirm a prepared Gmail draft / apply pack was actually sent, moving the job to APPLIED."""
    dispatcher = ApplicationDispatcher.from_settings()
    job = dispatcher.mark_submitted(job_id, comment=comment)
    console.print(f"[green]APPLIED[/green] Job #{job.id} ({job.company} — {job.title})")


@app.command("inbox-sync")
def inbox_sync(
    query: str = typer.Option("in:inbox newer_than:14d", "--query", "-q", help="Gmail search query"),
    limit: int = typer.Option(20, "--limit", "-l", help="Max inbound messages to scan"),
    no_llm: bool = typer.Option(False, "--no-llm", help="Use template reply drafts only"),
) -> None:
    """Sync inbound recruiter emails from Gmail, update CRM status, and draft replies."""
    watcher = InboxWatcher.from_settings()
    summary = watcher.sync_from_gmail(query=query, max_results=limit, use_llm=not no_llm)
    console.print(
        f"[green]Inbox sync done[/green] scanned={summary.scanned} new={summary.new_emails} "
        f"matched_jobs={summary.matched_jobs} replies_drafted={summary.replies_drafted}"
    )


@app.command("inbox-list")
def inbox_list(limit: int = typer.Option(15, "--limit", "-l")) -> None:
    """List synced recruiter emails and their classifications."""
    settings = FactorySettings()
    db = Database(settings.factory_db_path)
    db.init_db()
    with db.session() as session:
        rows = session.query(EmailRecord).order_by(EmailRecord.received_at.desc()).limit(limit).all()
    if not rows:
        console.print("[yellow]No inbound emails synced yet.[/yellow]")
        return
    table = Table(title="Synced Career Inbox")
    table.add_column("ID", justify="right")
    table.add_column("Job")
    table.add_column("Category")
    table.add_column("From")
    table.add_column("Subject")
    for row in rows:
        table.add_row(
            str(row.id),
            f"#{row.job_id}" if row.job_id else "-",
            row.classification,
            row.sender[:28],
            row.subject[:42],
        )
    console.print(table)


@app.command()
def followups(days: int = typer.Option(7, "--days", "-d", help="Days since application with no reply")) -> None:
    """List APPLIED jobs due for a polite follow-up and print suggested drafts."""
    watcher = InboxWatcher.from_settings()
    items = watcher.find_due_followups(days=days)
    if not items:
        console.print(f"[green]No overdue applications (>={days} days) needing follow-up.[/green]")
        return
    for item in items:
        console.print(
            f"[cyan]Job #{item.job_id}[/cyan] {item.company} — {item.title} "
            f"({item.days_since_applied}d ago)\n{item.suggested_message}\n"
        )


@app.command()
def dashboard(
    port: int = typer.Option(8765, "--port", "-p", help="Local port for HITL Web UI"),
    host: str = typer.Option(
        "127.0.0.1", "--host", help="Bind address (use 0.0.0.0 only inside Docker with a 127.0.0.1 port map)"
    ),
) -> None:
    """Launch the local Human-in-the-Loop Approval & Career CRM Web Dashboard."""
    console.print(f"[green]Starting HITL Dashboard at http://127.0.0.1:{port}[/green] (Ctrl+C to stop)")
    serve_dashboard(port=port, host=host)


@app.command()
def autopilot(
    market: str = typer.Option("all", "--market", "-m", help="Target market: jp | tw | uk | all"),
    limit: int = typer.Option(15, "--limit", "-l", help="Max jobs per source"),
    min_score: float = typer.Option(70.0, "--min-score", help="Shortlist score threshold"),
    no_llm: bool = typer.Option(False, "--no-llm", help="Use deterministic scoring/replies only"),
    skip_discovery: bool = typer.Option(False, "--skip-discovery", help="Skip web scraping step"),
    skip_inbox: bool = typer.Option(False, "--skip-inbox", help="Skip Gmail inbox sync step"),
    no_notify: bool = typer.Option(False, "--no-notify", help="Disable Telegram/Discord push digest"),
    no_council: bool = typer.Option(False, "--no-council", help="Skip Agent Council evaluation meetings"),
) -> None:
    """Run one full daily career-ops cycle (discover -> score -> shortlist -> inbox -> notify)."""
    runner = AutopilotRunner()
    report = runner.run_cycle(
        market=market,
        limit_per_source=limit,
        min_score=min_score,
        use_llm=not no_llm,
        skip_discovery=skip_discovery,
        skip_inbox=skip_inbox,
        notify=not no_notify,
        use_council=not no_council,
    )
    console.print(
        f"[green]Autopilot cycle complete[/green]\n"
        f"  discovered={report.discovery.new_discovered} (stealth_blocked={report.discovery.stealth_blocked})\n"
        f"  evaluated={report.evaluated} qualified={report.qualified} shortlist_total={report.shortlist_count}\n"
        f"  council_meetings={report.council_meetings} pursue={report.council_pursue}\n"
        f"  inbox_new={report.inbox.new_emails} replies_drafted={report.inbox.replies_drafted} "
        f"due_followups={report.due_followups}"
    )
    if report.shortlist_path:
        console.print(f"  shortlist: {report.shortlist_path}")
    for notif in report.notifications:
        console.print(f"  notify[{notif.channel}]: sent={notif.sent} ({notif.detail})")


@app.command("telegram-bot")
def telegram_bot() -> None:
    """Start the personal Telegram Control Bot (locked to TELEGRAM_ALLOWED_CHAT_ID)."""
    console.print("[green]Starting Job-Searcher-Factory Telegram Control Bot...[/green] (Ctrl+C to stop)")
    bot = TelegramControlBot()
    bot.run_polling()


if __name__ == "__main__":
    app()
