#!/usr/bin/env python3
"""
attio-vc-leavers-radar: who just left the companies you watch, ranked, with contact paths.

Pipeline:  detect (search) -> extract (LLM) -> rank -> enrich -> report -> sinks

Commands
  run          detect + extract + finish, end to end (what a routine calls)
  detect       search only, writes raw_hits.json
  extract      raw_hits.json -> candidates.json using ANTHROPIC_API_KEY
  finish       candidates.json -> rank, enrich, report, optional Attio / HeyReach / CSV
  setup-attio  create the "Leavers Radar" list and its attributes (dry-run by default)

The default is a report only. A write needs BOTH a flag that names the target (--attio, --heyreach,
--emails for paid lookups) AND --yes. Saved setup answers alone never write. Nothing here sends a message or starts a campaign.
"""

from __future__ import annotations

import argparse
import calendar
import datetime as dt
import json
import os
import re
import sys
import unicodedata
from pathlib import Path

import requests

import _email
import _extract
import _keys
import _sinks
import _sources

HERE = Path(__file__).resolve().parent
RESERVED_X = {"home", "i", "search", "intent", "hashtag", "share", "explore", "settings", "login"}


# ---------------------------------------------------------------- config / io

def load_config(path: str | None) -> dict:
    p = Path(path) if path else HERE / "config.json"
    if not p.exists():
        p = HERE / "config.example.json"
        print(f"note: no config.json found, using {p.name}", file=sys.stderr)
    return json.loads(p.read_text())


DEFAULT_SETUP = {"search": ["parallel"], "extract_backend": "auto", "email": {"provider": None},
                 "sequencer": None, "crm": None}


def config_path(path: str | None) -> Path:
    return Path(path) if path else HERE / "config.json"


def save_config(cfg: dict, path: str | None) -> Path:
    p = config_path(path)
    p.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n")
    return p


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, list) and data and isinstance(data[0], dict):
        data = [{k: v for k, v in d.items() if not k.startswith("_")} | (
            {"sources": d["_sources"]} if d.get("_sources") else {}) for d in data]
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def parse_date(s: str | None) -> dt.date | None:
    """YYYY-MM-DD, or YYYY-MM which means the END of that month (so a month-only date is never too old)."""
    if not s:
        return None
    s = str(s).strip()
    try:
        return dt.datetime.strptime(s[:10], "%Y-%m-%d").date()
    except ValueError:
        pass
    try:
        d = dt.datetime.strptime(s[:7], "%Y-%m")
        return dt.date(d.year, d.month, calendar.monthrange(d.year, d.month)[1])
    except ValueError:
        return None


def name_key(name: str) -> str:
    """Unicode-safe identity key: accents folded, case folded, CJK and other letters kept."""
    n = unicodedata.normalize("NFKD", name or "")
    n = "".join(ch for ch in n if not unicodedata.combining(ch))
    return re.sub(r"[\W_]+", "", n.casefold())


def person_key(c: dict) -> str:
    return f"{name_key(c['name'])}|{name_key(c['ex_company'])}"


def days_ago(c: dict, today: dt.date) -> int | None:
    d = parse_date(c.get("left_date")) or parse_date(c.get("post_date"))
    return (today - d).days if d else None


# ---------------------------------------------------------------- detect

def cmd_detect(cfg: dict, args) -> list[dict]:
    providers = _sources.available_providers(
        args.providers.split(",") if args.providers else cfg.get("providers")
    )
    if not providers:
        sys.exit(
            "No search key found. Set at least one of PARALLEL_API_KEY, EXA_API_KEY, FIRECRAWL_API_KEY."
        )
    watch = cfg["watchlist"]
    if args.company:
        watch = [w for w in watch if w["company"].lower() == args.company.lower()] or [
            {"company": args.company, "weight": 1.0}
        ]
    lookback = args.lookback_days or cfg["lookback_days"]
    print(f"searching {len(watch)} compan(ies) via {', '.join(providers)}, lookback {lookback} days", file=sys.stderr)
    hits: dict[str, dict] = {}
    for w in watch:
        total = 0
        for provider in providers:  # every provider you have a key for, results merged by URL
            try:
                rows = _sources.detect_company(
                    w["company"], provider, cfg["query_templates"], lookback, cfg.get("results_per_query", 8)
                )
            except Exception as exc:  # one provider failing must not kill the routine
                print(f"  {w['company']} via {provider}: search failed ({exc})", file=sys.stderr)
                continue
            total += len(rows)
            for r in rows:
                if r["url"] and r["url"] not in hits:
                    hits[r["url"]] = r
        print(f"  {w['company']}: {total} hits", file=sys.stderr)
    out = list(hits.values())
    write_json(Path(args.out_dir) / "raw_hits.json", out)
    print(f"{len(out)} unique hits -> {Path(args.out_dir) / 'raw_hits.json'}", file=sys.stderr)
    return out


# ---------------------------------------------------------------- rank

def dedupe(cands: list[dict]) -> list[dict]:
    """Merge hits about the same person. Match on name+company, or on LinkedIn URL."""
    merged: dict[str, dict] = {}
    by_li: dict[str, str] = {}
    for c in cands:
        li = _sinks.norm_linkedin(c.get("linkedin_url"))
        key = person_key(c)
        if key not in merged and li in by_li:
            key = by_li[li]
        if key not in merged:
            c = dict(c)
            c["_sources"] = [c["source_url"]] if c.get("source_url") else []
            merged[key] = c
            if li:
                by_li[li] = key
            continue
        m = merged[key]
        if c.get("source_url") and c["source_url"] not in m["_sources"]:
            m["_sources"].append(c["source_url"])
        if li and li not in by_li:
            by_li[li] = key
        for field in ("ex_role", "left_date", "post_date", "new_company", "linkedin_url", "twitter_handle", "email", "evidence"):
            if not m.get(field) and c.get(field):
                m[field] = c[field]
        m["seniority"] = max(m.get("seniority") or 1, c.get("seniority") or 1)
        if m.get("intent") in (None, "unknown") and c.get("intent"):
            m["intent"] = c["intent"]
    return list(merged.values())


def score(c: dict, cfg: dict, weights: dict[str, float], today: dt.date) -> dict:
    s = cfg["scoring"]
    lookback = cfg["lookback_days"]
    seniority = max(1, min(5, int(c.get("seniority") or 1)))
    sen_pts = seniority * s["seniority_points"]
    intent = c.get("intent") or "unknown"
    int_pts = s["intent_points"].get(intent, s["intent_points"]["unknown"])
    age = days_ago(c, today)
    if age is None:
        rec_pts = s["recency_max_points"] / 2
    else:
        rec_pts = max(0.0, s["recency_max_points"] * (1 - age / max(lookback, 1)))
    extra = min(s["extra_source_cap"], s["extra_source_points"] * max(0, len(c.get("_sources", [])) - 1))
    reach = s["reach_points"] * (1 if (c.get("linkedin_url") or c.get("twitter_handle")) else 0)
    reach += s["reach_points"] * (1 if c.get("email") else 0)
    w = weights.get(c["ex_company"].lower(), 1.0)
    total = round((sen_pts + int_pts + rec_pts + extra + reach) * w, 1)
    c["score"] = total
    c["_why"] = (
        f"seniority {seniority}/5, signal {intent}, "
        + (f"{age} days ago" if age is not None else "date unknown")
        + f", {max(1, len(c.get('_sources', [])))} source(s)"
    )
    return c


# ---------------------------------------------------------------- enrich

def _words(text: str) -> set[str]:
    n = unicodedata.normalize("NFKD", text or "")
    n = "".join(ch for ch in n if not unicodedata.combining(ch))
    return set(re.findall(r"[^\W_]+", n.casefold()))


def slug_matches(slug: str, first: str, last: str) -> bool:
    """LinkedIn slug must contain the person's first and last name (or a common short form)."""
    parts = [p for p in re.split(r"[-_.]", slug.casefold()) if p and not re.fullmatch(r"[0-9a-f]{6,}|\d+", p)]
    if first in parts and last in parts:
        return True
    forms = {first + last, first[0] + last, last + first, last + first[0], first + last[0]}
    return any(p in forms for p in parts)


def _name_tokens(name: str) -> list[str]:
    n = unicodedata.normalize("NFKD", name or "")
    n = "".join(ch for ch in n if not unicodedata.combining(ch))
    return [t for t in re.findall(r"[^\W_]+", n.casefold()) if len(t) > 1]


def valid_profile(hit: dict, name: str, company: str) -> tuple[str | None, str | None]:
    """Strict identity check on whole words. Returns (linkedin_url, x_handle). Blank beats wrong."""
    toks = _name_tokens(name)
    if len(toks) < 2:
        return None, None
    first, last = toks[0], toks[-1]
    title = hit.get("title", "")
    head = (hit.get("text", "") or "")[:600]
    title_words, head_words = _words(title), _words(head)
    comp_words = _words(company)
    company_ok = comp_words <= (title_words | head_words | _words(hit.get("text", "")))
    url = hit.get("url", "")
    m_li = re.search(r"linkedin\.com/in/([^/?#\s]+)", url, re.I)
    if m_li:
        slug_ok = slug_matches(m_li.group(1), first, last)
        name_ok = {first, last} <= (title_words | head_words)
        if slug_ok and company_ok and (name_ok or slug_ok):
            return _sinks.norm_linkedin(url), None
        return None, None
    m = re.search(r"(?:x|twitter)\.com/([A-Za-z0-9_]{1,15})(?:/|$|\?)", url)
    if m and m.group(1).lower() not in RESERVED_X and {first, last} <= title_words and company_ok:
        return None, m.group(1)
    return None, None


def enrich(cands: list[dict], provider: str | None) -> None:
    if not provider:
        return
    for c in cands:
        if c.get("linkedin_url") and c.get("twitter_handle"):
            continue
        try:
            hits = _sources.search_person(c["name"], c["ex_company"], provider)
        except Exception as exc:
            print(f"  enrich {c['name']}: search failed ({exc})", file=sys.stderr)
            continue
        for h in hits:
            li, x = valid_profile(h, c["name"], c["ex_company"])
            if li and not c.get("linkedin_url"):
                c["linkedin_url"] = li
            if x and not c.get("twitter_handle"):
                c["twitter_handle"] = x


# ---------------------------------------------------------------- sanitise

def sanitize(cands: list[dict], hits: list[dict]) -> list[dict]:
    """Anything the LLM returns must be provable from the hits. Otherwise it is dropped.
    An email, profile or handle must appear in a hit that also names the person. This stops values
    that are in no hit. It cannot tell whether a page that names the person is telling the truth."""
    urls = {h["url"].rstrip("/") for h in hits}
    corpus: dict[str, list[str]] = {}
    for h in hits:
        corpus.setdefault(h["company"], []).append(f"{h['url']} {h.get('title', '')} {h.get('text', '')}")

    def shown(value: str, texts: list[str], extra: str = "") -> bool:
        """Whole-token match, so a@b.co is not proven by a@b.com."""
        pat = rf"(?<![\w.@+-]){extra}{re.escape(value)}(?![\w-]|\.\w|@)"
        return any(re.search(pat, t, re.I) for t in texts)

    out = []
    for c in cands:
        toks = _name_tokens(c["name"])
        about = [t for t in corpus.get(c["ex_company"], [])
                 if len(toks) >= 2 and {toks[0], toks[-1]} <= _words(t)]
        src = (c.get("source_url") or "").rstrip("/")
        if src not in urls:
            print(f"  dropped {c['name']}: source_url is not one of the search hits", file=sys.stderr)
            continue
        li = _sinks.norm_linkedin(c.get("linkedin_url"))
        if li:
            slug = li.rsplit("/", 1)[-1]
            if not shown(slug, about, r"(?:[\w.]*linkedin\.com/in/)") or not slug_matches(slug, toks[0], toks[-1]):
                li = None
        c["linkedin_url"] = li
        h = (c.get("twitter_handle") or "").lstrip("@")
        if h and not (shown(h, about, r"(?:https?://)?(?:www\.|mobile\.)?(?:x|twitter)\.com/") or shown("@" + h, about)):
            h = ""
        c["twitter_handle"] = h or None
        em = (c.get("email") or "").strip()
        if em and not shown(em, about):
            em = ""
        c["email"] = em or None
        out.append(c)
    return out


# ---------------------------------------------------------------- report

def render(top: list[dict], cfg: dict, n_watch: int, today: dt.date) -> str:
    lines = [
        f"# Leavers radar, {today.isoformat()}",
        f"Last {cfg['lookback_days']} days, {n_watch} companies watched. Top {len(top)}:",
        "",
    ]
    if not top:
        lines.append("Nobody new cleared the bar this run.")
    else:
        lines.append("Links are matched on name + employer in search results. Eyeball each one before outreach.")
        lines.append("")
    for i, c in enumerate(top, 1):
        paths = []
        if c.get("linkedin_url"):
            paths.append(f"LinkedIn {_sinks.norm_linkedin(c['linkedin_url'])}")
        if c.get("twitter_handle"):
            paths.append(f"X https://x.com/{c['twitter_handle'].lstrip('@')}")
        if c.get("email"):
            paths.append(f"Email {c['email']}")
        when = f"left {c['left_date']}" if c.get("left_date") else (
            f"posted {c['post_date']}" if c.get("post_date") else "date n/a")
        lines += [
            f"{i}. **{c['name']}**, ex {c.get('ex_role') or 'role n/a'} at {c['ex_company']} ({when}, score {c['score']})",
            f"   Signal: {c.get('intent') or 'unknown'}"
            + (f", now {c['new_company']}" if c.get("new_company") else "")
            + (f". {c['evidence']}" if c.get("evidence") else ""),
            "   Reach: " + (" | ".join(paths) if paths else "nothing matched (blank beats wrong)"),
            f"   Why ranked: {c['_why']}",
            f"   Proof: {c.get('source_url') or 'n/a'}",
            "",
        ]
    return "\n".join(lines)


# ---------------------------------------------------------------- finish

def cmd_finish(cfg: dict, args, cands: list[dict] | None = None, n_watch: int | None = None) -> int:
    today = dt.date.today()
    out_dir = Path(args.out_dir)
    if args.fixture and args.yes:
        print("--fixture is synthetic data: --yes is ignored, nothing is written to a CRM or list", file=sys.stderr)
        args.yes = False
    if cands is None:
        src = Path(args.candidates) if getattr(args, "candidates", None) else out_dir / "candidates.json"
        if args.fixture:
            src = HERE / "fixtures" / "candidates.json"
        if not src.exists():
            sys.exit(f"{src} not found. Run `run`, or `detect` then `extract`, or pass --candidates.")
        cands = json.loads(src.read_text())
        if args.fixture:  # fixture dates are relative so the demo never goes stale
            for c in cands:
                for field, days in (("left_date", "left_days_ago"), ("post_date", "post_days_ago")):
                    if days in c:
                        c[field] = (today - dt.timedelta(days=c.pop(days))).isoformat()
    if not args.fixture:  # every path, `run` included: check the extractor's output against the search hits
        hits_path = out_dir / "raw_hits.json"
        if not hits_path.exists():
            sys.exit(f"{hits_path} not found, so the candidates cannot be checked. Run `detect` first.")
        cands = sanitize(cands, json.loads(hits_path.read_text()))
    n_watch = n_watch or len(cfg["watchlist"])
    weights = {w["company"].lower(): w.get("weight", 1.0) for w in cfg["watchlist"]}
    lookback = args.lookback_days or cfg["lookback_days"]
    cfg = {**cfg, "lookback_days": lookback}
    resolve_sinks(args, cfg)

    cands = [c for c in dedupe(cands) if float(c.get("confidence") or 0.7) >= 0.5]
    keep, dropped = [], {"joined another employer": 0, "below score floor": 0, "outside window": 0}
    exclude = set(cfg.get("exclude_intents", ["joining_other"]))
    min_score = float(cfg.get("min_score", 40))
    for c in cands:
        age = days_ago(c, today)
        if age is not None and (age > lookback + 2 or age < -2):
            dropped["outside window"] += 1
            continue
        score(c, cfg, weights, today)
        if (c.get("intent") or "unknown") in exclude:
            dropped["joined another employer"] += 1
            continue
        if c["score"] < min_score:
            dropped["below score floor"] += 1
            continue
        keep.append(c)

    seen_path = out_dir / "seen.json"
    seen = set(json.loads(seen_path.read_text())) if seen_path.exists() else set()

    def keys(c):  # both identities, so a person is recognised whether or not a LinkedIn link was found
        ks = {person_key(c)}
        if _sinks.norm_linkedin(c.get("linkedin_url")):
            ks.add(_sinks.norm_linkedin(c["linkedin_url"]))
        return ks

    if not args.include_seen and not args.fixture:
        keep = [c for c in keep if not (keys(c) & seen)]
    keep.sort(key=lambda c: -c["score"])
    top = keep[: args.top or cfg["top_n"]]

    if not args.fixture and not args.no_enrich:
        providers = _sources.available_providers(args.providers.split(",") if args.providers else cfg.get("providers"))
        enrich(top, providers[0] if providers else None)
        email_step(top, cfg, args)
        for c in top:  # reach changed, rescore
            score(c, cfg, weights, today)
        top.sort(key=lambda c: -c["score"])

    report = render(top, cfg, n_watch, today)
    print(report)
    if any(dropped.values()):
        print("Filtered out: " + ", ".join(f"{n} {k}" for k, n in dropped.items() if n))
    write_json(out_dir / f"leavers-{today.isoformat()}.json", top)
    (out_dir / f"leavers-{today.isoformat()}.md").write_text(report + "\n")

    if args.csv:
        p = out_dir / f"leavers-{today.isoformat()}.csv"
        p.write_text(_sinks.to_csv(top))
        print(f"csv -> {p}")

    if args.attio:
        apply = args.yes and "attio" in args.write_targets
        key = os.environ.get("ATTIO_API_KEY", "").strip()
        if not key:
            if apply:
                sys.exit("ATTIO_API_KEY is not set.")
            for c in top:
                print(f"[dry-run, no key so existing records not checked] would create person {c['name']} + note")
        else:
            print(f"Attio workspace: {_sinks.attio_workspace(key)}")
            for line in _sinks.attio_push(top, key, cfg["attio"].get("list_slug") if args.list else None, apply):
                print(line)

    if args.heyreach:
        apply = args.yes and "heyreach" in args.write_targets
        key = os.environ.get("HEYREACH_API_KEY", "").strip()
        list_id = args.heyreach_list or cfg["heyreach"].get("list_id")
        if not list_id:
            sys.exit("HeyReach needs a list id: --heyreach-list 123 or heyreach.list_id in config.json")
        if apply and not key:
            sys.exit("HEYREACH_API_KEY is not set.")
        for line in _sinks.heyreach_push(top, key, int(list_id), apply, args.allow_attached_list):
            print(line)

    missing_email = [c["name"] for c in top if not c.get("email")]
    no_finder = not ((cfg.get("setup") or {}).get("email") or {}).get("provider")
    if missing_email and no_finder and (args.attio or args.heyreach):
        print(
            f"\nNo email for {len(missing_email)} of {len(top)}. For paid email lookup on the Attio records, "
            "use attio-deepline-enrich (it shows the credit cost and waits for your yes)."
        )

    preview = [t for t in ("attio", "heyreach") if getattr(args, t) and not (args.yes and t in args.write_targets)]
    if not args.fixture and not args.no_state and not preview:
        for c in top:
            seen |= keys(c)
        write_json(seen_path, sorted(seen))
    if preview:
        print("\nDry run for " + " and ".join(preview) + ". To write, pass " + " ".join(f"--{t}" for t in preview) + " --yes.")
    return 0



# ---------------------------------------------------------------- setup answers -> behaviour

def resolve_sinks(args, cfg: dict) -> None:
    """If no sink flag was passed, preview the saved setup answers. Only a sink the user named with a
    flag on this run is in write_targets, so a saved answer plus --yes never writes to a CRM or a list."""
    args.write_targets = {t for t in ("attio", "heyreach") if getattr(args, t)}
    st = {**DEFAULT_SETUP, **(cfg.get("setup") or {})}
    explicit = args.attio or args.heyreach or args.csv
    if explicit:
        return
    if st.get("crm") == "attio":
        args.attio = True
        args.list = True
    if st.get("sequencer") == "heyreach":
        args.heyreach = True
    if st.get("sequencer") == "csv":
        args.csv = True


def email_step(top: list[dict], cfg: dict, args) -> None:
    st = {**DEFAULT_SETUP, **(cfg.get("setup") or {})}
    provider = (st.get("email") or {}).get("provider")
    if not provider:
        return
    todo = [c for c in top if c.get("linkedin_url") and not c.get("email")]
    if not todo:
        return
    if not (args.yes and args.emails):
        print(f"[dry-run] would look up {len(todo)} email(s) via {provider} ({_email.CREDIT_NOTE[provider]}). To spend, pass --emails --yes")
        return
    if not _keys.has(provider):
        print(f"email: {_keys.env_var_for(provider)} is not set, skipping email lookup", file=sys.stderr)
        return
    print(f"email: {len(todo)} lookup(s) via {provider} ({_email.CREDIT_NOTE[provider]})")
    for c in todo:
        try:
            email, note = _email.find_email(c, provider)
        except Exception as exc:
            print(f"  {c['name']}: lookup failed ({exc})", file=sys.stderr)
            continue
        if email:
            c["email"] = email
        print(f"  {c['name']}: {email or '-'} ({note})")


def cmd_configure(args) -> int:
    cfg = load_config(args.config)
    st = {**DEFAULT_SETUP, **(cfg.get("setup") or {})}
    if args.search:
        st["search"] = [x for x in args.search.split(",") if x in _keys.SEARCH]
    if args.extract:
        st["extract_backend"] = args.extract
    if args.email:
        st["email"] = {"provider": None if args.email == "none" else args.email}
    if args.sequencer:
        st["sequencer"] = None if args.sequencer == "none" else args.sequencer
    if args.crm:
        st["crm"] = None if args.crm == "none" else args.crm
    if args.heyreach_list:
        cfg.setdefault("heyreach", {})["list_id"] = args.heyreach_list
    cfg["setup"] = st
    cfg["providers"] = st["search"] or cfg.get("providers")
    path = save_config(cfg, args.config)
    print(f"saved choices to {path} (no keys in it)")
    return cmd_doctor(args, cfg)


def cmd_setup(args) -> int:
    """Interactive terminal wizard. In Claude Code the same questions come as a popup."""
    def ask(question: str, options: list[str]) -> str:
        print(f"\n{question}")
        for i, o in enumerate(options, 1):
            print(f"  {i}. {o}")
        while True:
            raw = input("> ").strip()
            if raw.isdigit() and 1 <= int(raw) <= len(options):
                return options[int(raw) - 1].split(" ")[0].lower()
            print("  type the number")

    print("attio-vc-leavers-radar setup. Keys are stored outside the repo, input hidden.")
    search = ask("Which search API do you have a key for?", ["parallel (cheapest)", "exa", "firecrawl"])
    email = ask("Do you want emails? Put your email finder key.", ["none (LinkedIn and X only)", "prospeo", "apollo", "hunter"])
    seq = ask("Do you want LinkedIn outreach lists? Put your sequencer key.", ["none", "heyreach (adds to a list, never sends)", "csv (for any other tool)"])
    crm = ask("Where should leavers land?", ["attio", "none (report only)"])
    ns = argparse.Namespace(config=args.config, search=search, extract=None,
                            email=email, sequencer=seq, crm=crm, heyreach_list=None)
    if seq == "heyreach":
        raw = input("\nHeyReach list id (create an empty list in HeyReach first, blank to skip): ").strip()
        ns.heyreach_list = int(raw) if raw.isdigit() else None
    cmd_configure(ns)
    cfg = load_config(args.config)
    for _kind, var, present, _src in _keys.status({**cfg["setup"]}):
        if not present:
            if input(f"\nEnter {var} now? [y/N] ").strip().lower() == "y":
                _keys.prompt_key(var)
    return 0


def cmd_doctor(args, cfg: dict | None = None) -> int:
    cfg = cfg or load_config(args.config)
    st = {**DEFAULT_SETUP, **(cfg.get("setup") or {})}
    rows = _keys.status(st)
    print("\nKey check (names only):")
    for kind, var, present, src in rows:
        print(f"  {'OK     ' if present else 'MISSING'} {var:<20} {kind}" + ("" if present else f"   get it: {src}  then: python leavers.py set-key {var}"))
    print(f"  extraction: {'ANTHROPIC_API_KEY set' if os.environ.get('ANTHROPIC_API_KEY') else ('claude CLI found' if _extract.find_claude() else 'none, Claude must extract in-session')}")
    if os.environ.get("ATTIO_API_KEY"):
        try:
            print(f"  Attio key works: workspace '{_sinks.attio_workspace(os.environ['ATTIO_API_KEY'])}'")
        except Exception as exc:
            print(f"  Attio key check failed: {exc}")
    return 0


# ---------------------------------------------------------------- main

def main() -> int:
    _keys.load_user_env()
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", help="path to config.json (default: config.json next to this file)")
    common.add_argument("--out-dir", default="leavers-out")
    common.add_argument("--lookback-days", type=int)
    common.add_argument("--top", type=int)
    common.add_argument("--providers", help="comma list, e.g. parallel,exa")
    common.add_argument("--company", help="only this watchlist company (good for a first test)")

    sink = argparse.ArgumentParser(add_help=False)
    sink.add_argument("--attio", action="store_true", help="write People + note to Attio")
    sink.add_argument("--list", action="store_true", help="also add to the Attio Leavers Radar list")
    sink.add_argument("--heyreach", action="store_true", help="add to a HeyReach lead list (never starts a campaign)")
    sink.add_argument("--heyreach-list", type=int)
    sink.add_argument("--allow-attached-list", action="store_true", help="allow a HeyReach list that is attached to a campaign (leads may be messaged automatically)")
    sink.add_argument("--emails", action="store_true", help="allow paid email lookups with the finder from setup (needs --yes too)")
    sink.add_argument("--csv", action="store_true", help="write a CSV for any other LinkedIn/X tool")
    sink.add_argument("--yes", action="store_true", help="write to the targets named by --attio / --heyreach / --emails on this command. Without it everything is a dry run")
    sink.add_argument("--include-seen", action="store_true")
    sink.add_argument("--no-enrich", action="store_true", help="skip the link and email lookups")
    sink.add_argument("--no-state", action="store_true", help="do not remember who was shown")
    sink.add_argument("--fixture", action="store_true", help="use bundled synthetic data, no API keys needed")

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run", parents=[common, sink])
    sub.add_parser("detect", parents=[common])
    sub.add_parser("extract", parents=[common])
    fin = sub.add_parser("finish", parents=[common, sink])
    fin.add_argument("--candidates", help="candidates.json (default: <out-dir>/candidates.json)")
    st = sub.add_parser("setup-attio", parents=[common])
    st.add_argument("--yes", action="store_true")
    sub.add_parser("setup", parents=[common])
    sub.add_parser("doctor", parents=[common])
    sk = sub.add_parser("set-key")
    sk.add_argument("name", help="env var name, e.g. PROSPEO_API_KEY")
    cf = sub.add_parser("configure", parents=[common])
    cf.add_argument("--search", help="parallel,exa,firecrawl")
    cf.add_argument("--extract", choices=["auto", "api", "cli"])
    cf.add_argument("--email", choices=["none", "prospeo", "apollo", "hunter"])
    cf.add_argument("--sequencer", choices=["none", "heyreach", "csv"])
    cf.add_argument("--crm", choices=["none", "attio"])
    cf.add_argument("--heyreach-list", type=int)
    args = ap.parse_args()
    if args.cmd == "set-key":
        _keys.prompt_key(args.name)
        return 0
    if args.cmd == "setup":
        return cmd_setup(args)
    if args.cmd == "configure":
        return cmd_configure(args)
    if args.cmd == "doctor":
        return cmd_doctor(args)
    cfg = load_config(args.config)
    today = dt.date.today().isoformat()
    lookback = args.lookback_days or cfg["lookback_days"]

    if args.cmd == "setup-attio":
        key = os.environ.get("ATTIO_API_KEY", "").strip()
        if not key and args.yes:
            sys.exit("ATTIO_API_KEY is not set.")
        for line in _sinks.setup_attio(key, cfg["attio"]["list_slug"], cfg["attio"]["list_name"], args.yes):
            print(line)
        if not args.yes:
            print("\nDry run only. Add --yes to create.")
        return 0

    if args.cmd == "detect":
        cmd_detect(cfg, args)
        return 0

    if args.cmd == "extract":
        hits = json.loads((Path(args.out_dir) / "raw_hits.json").read_text())
        cands = _extract.extract(hits, lookback, today, (cfg.get('setup') or {}).get('extract_backend', 'auto'))
        write_json(Path(args.out_dir) / "candidates.json", cands)
        print(f"{len(cands)} candidates -> {Path(args.out_dir) / 'candidates.json'}")
        return 0

    if args.cmd == "finish":
        return cmd_finish(cfg, args)

    if args.cmd == "run":
        if args.fixture:
            return cmd_finish(cfg, args)
        hits = cmd_detect(cfg, args)
        n_watch = 1 if args.company else len(cfg["watchlist"])
        cands = _extract.extract(hits, lookback, today, (cfg.get('setup') or {}).get('extract_backend', 'auto'))
        write_json(Path(args.out_dir) / "candidates.json", cands)
        return cmd_finish(cfg, args, cands=cands, n_watch=n_watch)
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except requests.RequestException as exc:
        sys.exit(f"network error: {exc}")
