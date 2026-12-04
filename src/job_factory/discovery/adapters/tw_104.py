"""Taiwan 104 Job Bank adapter via public search JSON endpoint."""

from __future__ import annotations

from typing import Any

import httpx

from job_factory.discovery.base import BaseJobSourceAdapter, RawJob

API_104_SEARCH = "https://www.104.com.tw/jobs/search/api/jobs"


def parse_104_json(payload: dict[str, Any], limit: int = 20) -> list[RawJob]:
    """Parse 104 public search JSON response into normalized RawJob items."""
    raw_data = payload.get("data", {})
    items = raw_data if isinstance(raw_data, list) else raw_data.get("list", [])
    jobs: list[RawJob] = []

    for item in items:
        company = str(item.get("custName", "")).strip()
        title = str(item.get("jobName", "")).strip()
        raw_link = str(item.get("link", {}).get("job", "")).strip()
        if not company or not title or not raw_link:
            continue
        url = f"https:{raw_link}" if raw_link.startswith("//") else raw_link
        location = str(item.get("jobAddrNoDesc", "Taipei, Taiwan")).strip()
        salary_raw = str(item.get("salaryDesc", "")).strip()
        desc = str(item.get("description", "")).strip()
        remote_flag = str(item.get("remoteWork", "")).lower()

        work_mode = "unknown"
        if "遠端" in desc or "remote" in desc.lower() or remote_flag in ("1", "2"):
            work_mode = "hybrid" if "部分" in desc or "hybrid" in desc.lower() else "remote"

        jobs.append(
            RawJob(
                source="104",
                market="tw",
                company=company,
                title=title,
                url=url,
                location=location,
                work_mode=work_mode,
                salary_raw=salary_raw,
                visa_sponsorship="not_needed",
                language_requirement="zh_tw",
                description=desc[:2000],
                apply_channel="assisted",
            )
        )
        if len(jobs) >= limit:
            break

    return jobs


class Taiwan104Adapter(BaseJobSourceAdapter):
    name = "104"
    market = "tw"

    def __init__(self, timeout: float = 20.0) -> None:
        self.timeout = timeout

    def _get_json(self, params: dict[str, str], headers: dict[str, str]) -> dict[str, Any]:
        """Fetch 104 JSON using curl_cffi Chrome TLS impersonation when available."""
        try:
            from curl_cffi import requests as cffi_requests

            resp = cffi_requests.get(
                API_104_SEARCH,
                params=params,
                headers=headers,
                impersonate="chrome",
                timeout=self.timeout,
            )
            resp.raise_for_status()
            return dict(resp.json())
        except ImportError:
            resp = httpx.get(API_104_SEARCH, params=params, headers=headers, timeout=self.timeout)
            resp.raise_for_status()
            return dict(resp.json())

    def fetch(self, queries: list[str], limit: int = 20) -> list[RawJob]:
        headers = {
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-TW,zh;q=0.9,en-US;q=0.8",
            "Referer": "https://www.104.com.tw/jobs/search/",
            "Origin": "https://www.104.com.tw",
        }
        collected: list[RawJob] = []
        seen: set[str] = set()
        per_query = max(5, limit // max(1, len(queries)))

        for query in queries:
            params = {
                "ro": "1",  # Full-time
                "keyword": query,
                "area": "6001001000,6001002000",  # Taipei & New Taipei
                "order": "15",  # Relevance
                "page": "1",
                "mode": "s",
            }
            payload = self._get_json(params=params, headers=headers)
            for job in parse_104_json(payload, limit=per_query):
                if job.dedup_hash not in seen:
                    seen.add(job.dedup_hash)
                    collected.append(job)
                if len(collected) >= limit:
                    return collected
        return collected
