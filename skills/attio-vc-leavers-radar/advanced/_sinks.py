"""
Where the top leavers go: Attio (People + note + optional list entry), a HeyReach lead
list, or a plain CSV for any other LinkedIn / X automation tool.

Hard rules baked in:
  - Nothing is written unless the caller passes apply=True (the CLI maps --attio --yes or --heyreach --yes to it).
  - HeyReach: leads are added to a LIST only. This module never starts a campaign and never
    sends a message. A human starts the campaign.
  - Attio: no schema is changed here except in setup_attio(), which is a separate command.
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import time
from typing import Any

import requests

ATTIO = "https://api.attio.com/v2"
HEYREACH_GET = "https://api.heyreach.io/api/public/list/GetById"
HEYREACH_ADD = "https://api.heyreach.io/api/public/list/AddLeadsToList"
TIMEOUT = 30

CSV_COLUMNS = [
    "first_name",
    "last_name",
    "full_name",
    "linkedin_url",
    "twitter_handle",
    "email",
    "ex_company",
    "ex_role",
    "left_date",
    "intent",
    "new_company",
    "score",
    "source_url",
]


def split_name(full: str) -> tuple[str, str]:
    parts = (full or "").strip().split()
    if not parts:
        return "", ""
    if len(parts) == 1:
        return parts[0], ""
    return parts[0], " ".join(parts[1:])


# ---------------------------------------------------------------- Attio

def _attio(method: str, path: str, key: str, body: dict | None = None) -> Any:
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    for attempt in range(3):
        resp = requests.request(method, ATTIO + path, headers=headers, json=body, timeout=TIMEOUT)
        if resp.status_code == 429:
            time.sleep(float(resp.headers.get("Retry-After", "2")) + attempt)
            continue
        if not resp.ok:
            raise RuntimeError(f"Attio {method} {path} -> {resp.status_code}: {resp.text[:300]}")
        return resp.json()
    raise RuntimeError(f"Attio {method} {path}: rate limited after 3 tries")


def attio_workspace(key: str) -> str:
    who = _attio("GET", "/self", key)
    return who.get("workspace_name") or who.get("workspace_slug") or "?"


def norm_linkedin(url: str | None) -> str | None:
    if not url:
        return None
    m = re.search(r"linkedin\.com/in/([^/?#\s]+)", url, re.I)
    return f"https://www.linkedin.com/in/{m.group(1).lower()}" if m else None


def find_person_in_attio(key: str, cand: dict) -> str | None:
    """Return record_id of an existing People record, matched on linkedin url or email."""
    li = norm_linkedin(cand.get("linkedin_url"))
    if li:
        data = _attio(
            "POST",
            "/objects/people/records/query",
            key,
            {"filter": {"linkedin": li}, "limit": 1},
        )
        rows = data.get("data") or []
        if rows:
            return rows[0]["id"]["record_id"]
    email = cand.get("email")
    if email:
        data = _attio(
            "POST",
            "/objects/people/records/query",
            key,
            {"filter": {"email_addresses": email}, "limit": 1},
        )
        rows = data.get("data") or []
        if rows:
            return rows[0]["id"]["record_id"]
    return None


def _person_values(cand: dict) -> dict:
    first, last = split_name(cand["name"])
    values: dict[str, Any] = {
        "name": [{"first_name": first, "last_name": last, "full_name": cand["name"]}]
    }
    li = norm_linkedin(cand.get("linkedin_url"))
    if li:
        values["linkedin"] = [{"value": li}]
    handle = (cand.get("twitter_handle") or "").lstrip("@").strip()
    if handle:
        values["twitter"] = [{"value": handle}]
    if cand.get("email"):
        values["email_addresses"] = [{"email_address": cand["email"]}]
    return values


def _note_text(cand: dict) -> str:
    bits = [
        f"Ex role: {cand.get('ex_role') or 'not stated'} at {cand['ex_company']}",
        f"Left: {cand.get('left_date') or cand.get('post_date') or 'date not stated'}",
        f"Signal: {cand.get('intent') or 'unknown'}"
        + (f" ({cand['new_company']})" if cand.get("new_company") else ""),
        f"Radar score: {cand.get('score')}",
        f"Why: {cand.get('evidence') or ''}",
        f"Source: {cand.get('source_url') or ''}",
    ]
    return "\n".join(bits)


def _note_exists(key: str, rid: str, source_url: str | None) -> bool:
    if not source_url:
        return False
    data = _attio("GET", f"/notes?parent_object=people&parent_record_id={rid}", key).get("data") or []
    return any(source_url in json.dumps(n) for n in data)


def _push_one(c: dict, key: str, list_slug: str | None, log: list[str]) -> None:
    label = f"{c['name']} (ex {c['ex_company']})"
    existing = find_person_in_attio(key, c)
    if existing:
        rid = existing
        log.append(f"{label}: already in Attio")
    else:
        if c.get("email"):
            data = _attio("PUT", "/objects/people/records?matching_attribute=email_addresses", key,
                          {"data": {"values": _person_values(c)}})
        else:
            data = _attio("POST", "/objects/people/records", key, {"data": {"values": _person_values(c)}})
        rid = data["data"]["id"]["record_id"]
        log.append(f"{label}: person created")
    if existing and _note_exists(key, rid, c.get("source_url")):
        log.append(f"{label}: note for this source already exists, skipped")
    else:
        _attio("POST", "/notes", key, {"data": {
            "parent_object": "people", "parent_record_id": rid,
            "title": f"Leaver: ex {c.get('ex_role') or 'role n/a'}, {c['ex_company']}",
            "format": "plaintext", "content": _note_text(c)}})
        log.append(f"{label}: note added")
    if list_slug:
        if existing:
            entries = _attio("GET", f"/objects/people/records/{rid}/entries", key).get("data") or []
            if any(e.get("list_api_slug") == list_slug for e in entries):
                log.append(f"{label}: already on list {list_slug}, not added twice")
                return
        values = {
            "ex_company": c["ex_company"], "ex_role": c.get("ex_role"),
            "left_on": c.get("left_date") or c.get("post_date"), "signal": c.get("intent") or "unknown",
            "source_url": c.get("source_url"), "score": c.get("score"),
        }
        _attio("POST", f"/lists/{list_slug}/entries", key, {"data": {
            "parent_record_id": rid, "parent_object": "people",
            "entry_values": {k: v for k, v in values.items() if v not in (None, "")}}})
        log.append(f"{label}: added to list {list_slug}")


def attio_push(cands: list[dict], key: str, list_slug: str | None, apply: bool) -> list[str]:
    log: list[str] = []
    for c in cands:
        label = f"{c['name']} (ex {c['ex_company']})"
        try:
            if not apply:
                existing = find_person_in_attio(key, c)
                action = "would add a note to the existing record" if existing else "would create person"
                log.append(f"[dry-run] {label}: {action}" + (f" + add to list {list_slug}" if list_slug else ""))
            else:
                _push_one(c, key, list_slug, log)
        except Exception as exc:  # one failure must not stop the others, and a re-run is safe (idempotent)
            hint = " (list missing? run setup-attio --yes)" if list_slug and "entries" in str(exc) else ""
            log.append(f"{label}: FAILED, {str(exc)[:160]}{hint}")
        time.sleep(0.2)
    return log


LIST_ATTRS = [
    ("ex_company", "Ex company", "text"),
    ("ex_role", "Ex role", "text"),
    ("left_on", "Left on", "text"),
    ("signal", "Signal", "text"),
    ("source_url", "Source URL", "text"),
    ("score", "Radar score", "number"),
]


def setup_attio(key: str, list_slug: str, list_name: str, apply: bool) -> list[str]:
    """Create the working list and its attributes. Separate command, dry-run by default."""
    log = []
    body = {
        "data": {
            "name": list_name,
            "api_slug": list_slug,
            "parent_object": "people",
            "workspace_access": "full-access",
            "workspace_member_access": [],
        }
    }
    if not apply:
        log.append(f"[dry-run] would create list '{list_name}' (slug {list_slug}) on People")
    else:
        _attio("POST", "/lists", key, body)
        log.append(f"created list '{list_name}' (slug {list_slug})")
    for slug, title, typ in LIST_ATTRS:
        attr = {
            "data": {
                "title": title,
                "description": "Written by attio-vc-leavers-radar",
                "api_slug": slug,
                "type": typ,
                "is_required": False,
                "is_unique": False,
                "is_multiselect": False,
                "config": {},
            }
        }
        if not apply:
            log.append(f"[dry-run] would add attribute {slug} ({typ})")
        else:
            _attio("POST", f"/lists/{list_slug}/attributes", key, attr)
            log.append(f"added attribute {slug} ({typ})")
    return log


# ---------------------------------------------------------------- HeyReach

def heyreach_payload(cands: list[dict], list_id: int) -> dict:
    leads = []
    for c in cands:
        li = norm_linkedin(c.get("linkedin_url"))
        if not li:
            continue  # HeyReach is LinkedIn only: no profile URL, no lead
        first, last = split_name(c["name"])
        lead = {
            "profileUrl": li,
            "firstName": first,
            "lastName": last,
            "position": c.get("ex_role") or "",
            "companyName": c.get("new_company") or c["ex_company"],
        }
        if c.get("email"):
            lead["emailAddress"] = c["email"]
        leads.append(lead)
    return {"listId": list_id, "leads": leads}


def heyreach_attached_campaigns(key: str, list_id: int) -> list | None:
    """Campaigns this list feeds. None if it could not be checked."""
    resp = requests.get(HEYREACH_GET, headers={"X-API-KEY": key}, params={"listId": list_id}, timeout=TIMEOUT)
    if not resp.ok:
        return None
    return (resp.json() or {}).get("campaigns") or []


def heyreach_push(cands: list[dict], key: str, list_id: int, apply: bool, allow_attached: bool = False) -> list[str]:
    payload = heyreach_payload(cands, list_id)
    skipped = len(cands) - len(payload["leads"])
    log = []
    if skipped:
        log.append(f"{skipped} leaver(s) skipped for HeyReach: no LinkedIn URL found")
    if not payload["leads"]:
        return log + ["nothing to send to HeyReach"]
    if key:
        attached = heyreach_attached_campaigns(key, list_id)
        if attached is None:
            log.append("could not check whether this HeyReach list feeds a campaign")
            if apply and not allow_attached:
                return log + ["refusing to write: unable to confirm the list is not attached to a campaign"]
        elif attached and not allow_attached:
            names = ", ".join(str(c.get("name") or c.get("id")) for c in attached)
            return log + [f"refusing: list {list_id} feeds campaign(s) [{names}], new leads could be messaged automatically. Use an empty, unattached list, or pass --allow-attached-list"]
    else:
        log.append("no HeyReach key: cannot check whether the list is attached to a campaign")
    if not apply:
        log.append(f"[dry-run] would add {len(payload['leads'])} lead(s) to HeyReach list {list_id} (no campaign is started)")
        return log
    resp = requests.post(HEYREACH_ADD, headers={"X-API-KEY": key, "Content-Type": "application/json"}, json=payload, timeout=TIMEOUT)
    if not resp.ok:
        raise RuntimeError(f"HeyReach AddLeadsToList -> {resp.status_code}: {resp.text[:300]}")
    log.append(f"added {len(payload['leads'])} lead(s) to HeyReach list {list_id}. Start the campaign yourself after sending one test message to your own profile.")
    return log


# ---------------------------------------------------------------- CSV

def _safe_cell(v):
    """Stop spreadsheet formula injection: a cell that starts with = + - @ is prefixed with an apostrophe."""
    if isinstance(v, str) and v and v[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


def to_csv(cands: list[dict]) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=CSV_COLUMNS, extrasaction="ignore")
    w.writeheader()
    for c in cands:
        first, last = split_name(c["name"])
        row = dict(c)
        row.update(first_name=first, last_name=last, full_name=c["name"])
        row["linkedin_url"] = norm_linkedin(c.get("linkedin_url")) or ""
        row["twitter_handle"] = (c.get("twitter_handle") or "").lstrip("@")
        w.writerow({k: _safe_cell(v) for k, v in row.items()})
    return buf.getvalue()
