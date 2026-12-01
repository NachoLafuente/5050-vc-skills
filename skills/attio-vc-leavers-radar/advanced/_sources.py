"""
Search adapters for attio-vc-leavers-radar.

Each adapter takes a company and returns a flat list of hits:
    {"company", "provider", "title", "url", "date", "text"}

Three providers, pick whichever key you have (set one or more):
    PARALLEL_API_KEY   Parallel Search   (fresh web, excerpts, cheap)
    EXA_API_KEY        Exa Search        (date filter + domain filter)
    FIRECRAWL_API_KEY  Firecrawl Search  (time filter, optional scrape)

No page is fetched from LinkedIn directly. Hits come from the search
index of the provider you pay for, never from a logged-in scrape.
"""

from __future__ import annotations

import datetime as dt
import os
import time
from typing import Any

import requests

TIMEOUT = 60
SOCIAL_DOMAINS = ["x.com", "twitter.com", "linkedin.com"]

PROVIDER_KEYS = {
    "parallel": "PARALLEL_API_KEY",
    "exa": "EXA_API_KEY",
    "firecrawl": "FIRECRAWL_API_KEY",
}


def available_providers(order: list[str] | None = None) -> list[str]:
    order = order or list(PROVIDER_KEYS)
    return [p for p in order if os.environ.get(PROVIDER_KEYS.get(p, ""), "").strip()]


def _post(url: str, headers: dict, body: dict, retries: int = 2) -> Any:
    last: Exception | None = None
    for attempt in range(retries + 1):
        try:
            resp = requests.post(url, headers=headers, json=body, timeout=TIMEOUT)
            if resp.status_code == 429:
                time.sleep(2 * (attempt + 1))
                last = RuntimeError("429 rate limited")
                continue
            resp.raise_for_status()
            return resp.json()
        except requests.RequestException as exc:
            last = exc
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"search call to {url} failed: {last}")


def _tbs(lookback_days: int) -> str:
    if lookback_days <= 1:
        return "qdr:d"
    if lookback_days <= 7:
        return "qdr:w"
    if lookback_days <= 31:
        return "qdr:m"
    return "qdr:y"


def _parallel(company: str, queries: list[str], objective: str, n: int) -> list[dict]:
    key = os.environ["PARALLEL_API_KEY"]
    data = _post(
        "https://api.parallel.ai/v1beta/search",
        {"x-api-key": key, "Content-Type": "application/json"},
        {"objective": objective, "search_queries": queries, "mode": "fast"},
    )
    hits = []
    for r in (data.get("results") or [])[:n]:
        hits.append(
            {
                "title": r.get("title") or "",
                "url": r.get("url") or "",
                "date": (r.get("publish_date") or "")[:10],
                "text": "\n".join(r.get("excerpts") or []),
            }
        )
    return hits


def _exa(company: str, queries: list[str], lookback_days: int, n: int) -> list[dict]:
    key = os.environ["EXA_API_KEY"]
    start = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=lookback_days)).strftime(
        "%Y-%m-%dT00:00:00.000Z"
    )
    hits = []
    for q in queries:
        body = {
            "query": q,
            "numResults": n,
            "type": "auto",
            "startPublishedDate": start,
            "includeDomains": SOCIAL_DOMAINS,
            "contents": {"text": {"maxCharacters": 1500}},
        }
        data = _post(
            "https://api.exa.ai/search",
            {"x-api-key": key, "Content-Type": "application/json"},
            body,
        )
        for r in data.get("results") or []:
            hits.append(
                {
                    "title": r.get("title") or "",
                    "url": r.get("url") or "",
                    "date": (r.get("publishedDate") or "")[:10],
                    "text": r.get("text") or "",
                }
            )
    return hits


def _firecrawl(company: str, queries: list[str], lookback_days: int, n: int) -> list[dict]:
    key = os.environ["FIRECRAWL_API_KEY"]
    hits = []
    for q in queries:
        body = {"query": q[:490], "limit": n, "tbs": _tbs(lookback_days)}
        data = _post(
            "https://api.firecrawl.dev/v2/search",
            {"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            body,
        )
        payload = data.get("data") or {}
        rows = payload.get("web") if isinstance(payload, dict) else payload
        for r in rows or []:
            hits.append(
                {
                    "title": r.get("title") or "",
                    "url": r.get("url") or "",
                    "date": "",
                    "text": r.get("description") or "",
                }
            )
    return hits


def detect_company(
    company: str,
    provider: str,
    templates: list[str],
    lookback_days: int,
    results_per_query: int,
) -> list[dict]:
    now = dt.date.today()
    prev = (now.replace(day=1) - dt.timedelta(days=1))
    fmt = {
        "company": company,
        "days": lookback_days,
        "month_year": now.strftime("%B %Y"),
        "prev_month_year": prev.strftime("%B %Y"),
    }
    queries = [t.format(**fmt) for t in templates]
    objective = (
        f"Find public posts, profiles or news from the last {lookback_days} days where a named "
        f"person says they left {company} (or is reported to have left it), with their former "
        f"role. Prefer X and LinkedIn posts, personal blogs and news."
    )
    if provider == "parallel":
        raw = _parallel(company, queries, objective, results_per_query * len(queries))
    elif provider == "exa":
        raw = _exa(company, queries, lookback_days, results_per_query)
    elif provider == "firecrawl":
        raw = _firecrawl(company, queries, lookback_days, results_per_query)
    else:
        raise ValueError(f"unknown provider {provider}")
    for h in raw:
        h["company"] = company
        h["provider"] = provider
    return raw


def search_person(name: str, company: str, provider: str) -> list[dict]:
    """One targeted lookup used by the enrich step: find a person's profile URLs."""
    q = f'{name} {company} linkedin OR x.com'
    if provider == "parallel":
        return _parallel(
            company,
            [q],
            f"Find the LinkedIn profile or X account of {name}, formerly at {company}.",
            8,
        )
    if provider == "exa":
        return _exa(company, [q], 3650, 8)
    if provider == "firecrawl":
        return _firecrawl(company, [q], 3650, 8)
    return []
