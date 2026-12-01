"""
Optional email finders. Off unless you pick one in setup (config.email.provider).

Every provider here takes a LinkedIn URL and returns an email or None:
    prospeo   POST https://api.prospeo.io/enrich-person        X-KEY header
    apollo    POST https://api.apollo.io/api/v1/people/match   x-api-key header
    hunter    GET  https://api.hunter.io/v2/email-finder       X-API-KEY header (linkedin_handle)

Rules:
  - Paid lookups only run with --yes, only for the top N, only when a LinkedIn URL was found.
  - Never the old work address. An email on the former employer's domain is dropped, because
    the mailbox is about to be switched off and it is not a personal channel.
  - Only emails the provider marks verified or valid are kept. "Catch-all" and "unknown" are dropped.
  - Test hook: LEAVERS_EMAIL_BASE_<PROVIDER> overrides the base URL (used by the mock tests).
"""

from __future__ import annotations

import os
import re
from typing import Any

import requests

TIMEOUT = 45
BASES = {
    "prospeo": "https://api.prospeo.io",
    "apollo": "https://api.apollo.io/api/v1",
    "hunter": "https://api.hunter.io/v2",
}
CREDIT_NOTE = {
    "prospeo": "about 1 credit per email found",
    "apollo": "1 credit per email found (more if you add phone)",
    "hunter": "1 credit per email found",
}


def _base(name: str) -> str:
    return os.environ.get(f"LEAVERS_EMAIL_BASE_{name.upper()}", BASES.get(name, ""))


def _handle(linkedin_url: str) -> str | None:
    m = re.search(r"linkedin\.com/in/([^/?#\s]+)", linkedin_url or "", re.I)
    return m.group(1) if m else None


def _former_employer_domain(email: str, ex_company: str) -> bool:
    domain = email.split("@")[-1].lower()
    token = re.sub(r"[^a-z0-9]", "", ex_company.lower())
    label = re.sub(r"[^a-z0-9]", "", domain.split(".")[0])
    return bool(token) and (token in label or (len(label) > 2 and label in token))


def _prospeo(url: str, key: str) -> dict:
    resp = requests.post(
        _base("prospeo") + "/enrich-person",
        headers={"X-KEY": key, "Content-Type": "application/json"},
        json={"only_verified_email": True, "data": {"linkedin_url": url}},
        timeout=TIMEOUT,
    )
    body = resp.json() if resp.content else {}
    if resp.status_code in (400, 404) and body.get("error_code") in ("NO_MATCH", "INVALID_DATAPOINTS"):
        return {"email": None, "status": "no match"}
    if not resp.ok or body.get("error"):
        raise RuntimeError(f"prospeo {resp.status_code}: {str(body)[:200]}")
    person = body.get("person") or {}
    em = person.get("email") or {}
    if isinstance(em, str):
        return {"email": em, "status": "unknown"}
    return {"email": em.get("email"), "status": (em.get("status") or "").lower()}


def _apollo(url: str, key: str) -> dict:
    resp = requests.post(
        _base("apollo") + "/people/match",
        headers={"x-api-key": key, "Content-Type": "application/json"},
        params={"linkedin_url": url, "reveal_personal_emails": "false"},
        json={},
        timeout=TIMEOUT,
    )
    if not resp.ok:
        raise RuntimeError(f"apollo {resp.status_code}: {resp.text[:200]}")
    person = (resp.json() or {}).get("person") or {}
    return {"email": person.get("email"), "status": (person.get("email_status") or "").lower()}


def _hunter(url: str, key: str) -> dict:
    handle = _handle(url)
    resp = requests.get(
        _base("hunter") + "/email-finder",
        headers={"X-API-KEY": key},
        params={"linkedin_handle": handle},
        timeout=TIMEOUT,
    )
    if resp.status_code == 404:
        return {"email": None, "status": "no match"}
    if not resp.ok:
        raise RuntimeError(f"hunter {resp.status_code}: {resp.text[:200]}")
    data = (resp.json() or {}).get("data") or {}
    return {"email": data.get("email"), "status": ((data.get("verification") or {}).get("status") or "").lower()}


OK_STATUS = {"verified", "valid"}


def find_email(cand: dict, provider: str) -> tuple[str | None, str]:
    """Return (email or None, note). Raises only on auth or network failure."""
    url = cand.get("linkedin_url")
    if not url:
        return None, "no LinkedIn URL"
    if provider == "prospeo":
        r = _prospeo(url, os.environ["PROSPEO_API_KEY"])
    elif provider == "apollo":
        r = _apollo(url, os.environ["APOLLO_API_KEY"])
    elif provider == "hunter":
        r = _hunter(url, os.environ["HUNTER_API_KEY"])
    else:
        raise ValueError(f"unknown email provider {provider}")
    email = r.get("email")
    if not email:
        return None, r.get("status") or "not found"
    if r.get("status") not in OK_STATUS:
        return None, f"dropped, status '{r.get('status') or 'unknown'}'"
    if _former_employer_domain(email, cand["ex_company"]):
        return None, "dropped, address is on the former employer's domain"
    return email, f"{provider} {r['status']}"
