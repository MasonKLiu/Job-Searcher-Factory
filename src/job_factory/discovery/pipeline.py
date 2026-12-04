"""Discovery ingestion pipeline: run adapters, deduplicate, enforce StealthGuard, store in DB."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from job_factory.core.config import FactorySettings, load_yaml_file
from job_factory.core.db import Database, JobRecord
from job_factory.core.state_machine import JobStatus
from job_factory.core.stealth import StealthGuard
from job_factory.discovery.base import BaseJobSourceAdapter, RawJob


@dataclass
class DiscoverySummary:
    fetched: int = 0
    new_discovered: int = 0
    stealth_blocked: int = 0
    duplicates_skipped: int = 0
    errors: list[str] = field(default_factory=list)


def build_adapter(market: str, spec: dict[str, Any]) -> BaseJobSourceAdapter | None:
    """Instantiate a concrete adapter from config/sources.yaml.

    Adapters are imported lazily so the core package works without the `discovery` extra.
    """
    from job_factory.discovery.adapters.japandev import JapanDevAdapter
    from job_factory.discovery.adapters.jobspy_adapter import JobSpyAdapter
    from job_factory.discovery.adapters.tokyodev import TokyoDevAdapter
    from job_factory.discovery.adapters.tw_104 import Taiwan104Adapter
    from job_factory.discovery.adapters.tw_cake import TaiwanCakeAdapter

    name = str(spec.get("name", ""))
    adapter_type = str(spec.get("type", ""))
    if adapter_type == "jobspy":
        return JobSpyAdapter(
            name=name,
            market=market,
            sites=list(spec.get("sites", ["indeed"])),
            country_indeed=str(spec.get("country_indeed", "Japan")),
            location=str(spec.get("location", "Tokyo")),
        )
    if name == "tokyodev":
        return TokyoDevAdapter()
    if name == "japandev":
        return JapanDevAdapter()
    if name == "104":
        return Taiwan104Adapter()
    if name == "cake":
        return TaiwanCakeAdapter()
    return None


class DiscoveryPipeline:
    """Orchestrates multi-region scraping with deduplication and StealthGuard enforcement."""

    def __init__(
        self,
        db: Database,
        stealth_guard: StealthGuard,
        sources_config_path: Path = Path("config/sources.yaml"),
    ) -> None:
        self.db = db
        self.stealth_guard = stealth_guard
        self.sources_config_path = sources_config_path

    @classmethod
    def from_settings(cls, settings: FactorySettings | None = None) -> DiscoveryPipeline:
        cfg = settings or FactorySettings()
        db = Database(cfg.factory_db_path)
        db.init_db()
        guard = StealthGuard.from_yaml(cfg.stealth_blocklist_path)
        return cls(db=db, stealth_guard=guard)

    def ingest_raw_jobs(self, raw_jobs: list[RawJob]) -> DiscoverySummary:
        """Persist raw jobs into SQLite with dedup and StealthGuard hard-blocking."""
        summary = DiscoverySummary(fetched=len(raw_jobs))
        with self.db.session() as session:
            for item in raw_jobs:
                dedup = item.dedup_hash
                exists = session.query(JobRecord.id).filter_by(dedup_hash=dedup).first()
                if exists:
                    summary.duplicates_skipped += 1
                    continue

                check = self.stealth_guard.check_job(
                    company=item.company,
                    title=item.title,
                    url=item.url,
                    contact_email=item.contact_email,
                )
                status = JobStatus.DISCOVERED.value if check.allowed else JobStatus.FILTERED_OUT.value
                record = JobRecord(
                    dedup_hash=dedup,
                    source=item.source,
                    market=item.market,
                    company=item.company,
                    title=item.title,
                    location=item.location,
                    work_mode=item.work_mode,
                    url=item.url,
                    apply_channel=item.apply_channel,
                    contact_email=item.contact_email,
                    salary_raw=item.salary_raw,
                    visa_sponsorship=item.visa_sponsorship,
                    language_requirement=item.language_requirement,
                    description=item.description,
                    status=status,
                    stealth_blocked_reason="" if check.allowed else check.reason,
                )
                session.add(record)
                if check.allowed:
                    summary.new_discovered += 1
                else:
                    summary.stealth_blocked += 1
            session.commit()
        return summary

    def run(
        self,
        *,
        market_filter: str | None = None,
        source_filter: str | None = None,
        limit_per_source: int = 20,
    ) -> DiscoverySummary:
        """Run all enabled adapters matching filters and ingest results."""
        cfg = load_yaml_file(self.sources_config_path)
        markets: dict[str, Any] = cfg.get("markets", {})
        total = DiscoverySummary()

        # Sort markets by priority ascending (jp=1, tw=2, uk=3)
        ordered = sorted(markets.items(), key=lambda kv: int(kv[1].get("priority", 99)))
        for market_key, m_cfg in ordered:
            if not m_cfg.get("enabled", False):
                continue
            if market_filter and market_filter.lower() != "all" and market_key != market_filter.lower():
                continue

            queries: list[str] = list(m_cfg.get("search_queries", []))
            for spec in m_cfg.get("adapters", []):
                if not spec.get("enabled", False):
                    continue
                name = str(spec.get("name", ""))
                if source_filter and name.lower() != source_filter.lower():
                    continue
                adapter = build_adapter(market_key, spec)
                if adapter is None:
                    continue
                try:
                    raw_jobs = adapter.fetch(queries=queries, limit=limit_per_source)
                    sub = self.ingest_raw_jobs(raw_jobs)
                    total.fetched += sub.fetched
                    total.new_discovered += sub.new_discovered
                    total.stealth_blocked += sub.stealth_blocked
                    total.duplicates_skipped += sub.duplicates_skipped
                except Exception as exc:  # noqa: BLE001
                    total.errors.append(f"[{market_key}/{name}] {exc}")
        return total
