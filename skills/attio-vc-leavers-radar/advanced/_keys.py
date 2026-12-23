"""
Key store and setup answers for attio-vc-leavers-radar.

Keys live OUTSIDE the repo, in ~/.config/attio-vc-leavers-radar/env (mode 600 from the start), or in your
normal environment / password manager / CI secrets. They are never written to config.json and
never printed. `set-key` uses a hidden prompt so a key never has to be pasted into a chat.
"""

from __future__ import annotations

import getpass
import os
import tempfile
from pathlib import Path

STORE_DIR = Path(os.environ.get("LEAVERS_CONFIG_DIR", Path.home() / ".config" / "attio-vc-leavers-radar"))
STORE = STORE_DIR / "env"

# service -> (env var, where to get it, what it unlocks)
SERVICES = {
    "parallel": ("PARALLEL_API_KEY", "https://platform.parallel.ai", "search (cheapest, recommended)"),
    "exa": ("EXA_API_KEY", "https://dashboard.exa.ai/api-keys", "search with date and domain filters"),
    "firecrawl": ("FIRECRAWL_API_KEY", "https://www.firecrawl.dev/app/api-keys", "search with time filter"),
    "anthropic": ("ANTHROPIC_API_KEY", "https://console.anthropic.com/settings/keys", "headless extraction (optional)"),
    "attio": ("ATTIO_API_KEY", "Attio > Settings > Developers > API keys", "write people, notes, list entries"),
    "prospeo": ("PROSPEO_API_KEY", "https://app.prospeo.io/api", "email finder"),
    "apollo": ("APOLLO_API_KEY", "https://app.apollo.io/#/settings/integrations/api", "email finder"),
    "hunter": ("HUNTER_API_KEY", "https://hunter.io/api-keys", "email finder"),
    "heyreach": ("HEYREACH_API_KEY", "HeyReach > Settings > Integrations > API", "LinkedIn sequencer lead list"),
}

SEARCH = ["parallel", "exa", "firecrawl"]
EMAIL = ["prospeo", "apollo", "hunter"]
SEQUENCERS = ["heyreach", "csv"]


def load_user_env() -> None:
    """Load the key store into os.environ without overriding anything already set."""
    if not STORE.exists():
        return
    for line in STORE.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and v and k not in os.environ:
            os.environ[k] = v


def _read_store() -> dict[str, str]:
    out: dict[str, str] = {}
    if STORE.exists():
        for line in STORE.read_text().splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
    return out


def save_key(name: str, value: str) -> Path:
    STORE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    data = _read_store()
    data[name] = value
    # mkstemp creates the file with mode 600, so the key is never readable by others, not even briefly.
    fd, tmp = tempfile.mkstemp(dir=STORE_DIR, prefix=".env-")
    try:
        with os.fdopen(fd, "w") as f:
            f.write("".join(f"{k}={v}\n" for k, v in sorted(data.items())))
        os.replace(tmp, STORE)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return STORE


def prompt_key(name: str) -> None:
    value = getpass.getpass(f"{name} (input hidden, stored in {STORE}): ").strip()
    if not value:
        print("nothing entered, nothing saved")
        return
    save_key(name, value)
    print(f"saved {name} to {STORE} (chmod 600). It is not in the repo and not printed.")


def env_var_for(service: str) -> str:
    return SERVICES[service][0]


def has(service: str) -> bool:
    return bool(os.environ.get(env_var_for(service), "").strip())


def status(choices: dict) -> list[tuple[str, str, bool, str]]:
    """What the user's choices need, and whether each key is present. Names only, never values."""
    rows = []
    for svc in choices.get("search") or []:
        rows.append(("search", env_var_for(svc), has(svc), SERVICES[svc][1]))
    email = (choices.get("email") or {}).get("provider")
    if email:
        rows.append(("email finder", env_var_for(email), has(email), SERVICES[email][1]))
    if choices.get("sequencer") == "heyreach":
        rows.append(("LinkedIn sequencer", env_var_for("heyreach"), has("heyreach"), SERVICES["heyreach"][1]))
    if choices.get("crm") == "attio":
        rows.append(("CRM", env_var_for("attio"), has("attio"), SERVICES["attio"][1]))
    return rows
