"""Config + token storage.

config.json lives at the project root (next to the whoops/ package) and
holds provider credentials, calendar source and analysis knobs.
Tokens (OAuth access/refresh) are kept separately in .tokens.json so the
config can be shared/committed without leaking secrets.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = PROJECT_ROOT / "config.json"
TOKENS_PATH = PROJECT_ROOT / ".tokens.json"
HR_CACHE_DIR = PROJECT_ROOT / "data" / "hr_cache"
OUT_DIR = PROJECT_ROOT / "out"

DEFAULTS: dict[str, Any] = {
    "timezone": "Asia/Jakarta",
    "calendar": {
        # source: "json" (calendar_events.json), "ics" (exported .ics),
        # or "gcal" (Google Calendar API)
        "source": "json",
        "path": "data/samples/calendar_events.json",
    },
    "analysis": {
        "baseline_minutes": 90,       # window before/after each meeting
        "min_meeting_coverage": 0.5,  # fraction of meeting minutes needing HR
        "min_baseline_minutes": 30,
        "ridge_lambdas": [0.1, 0.3, 1.0, 3.0, 10.0, 30.0],
        "partial_wear_threshold": 0.9,  # of 1440 daily minutes
    },
    # Map raw attendee identities (emails) to masked labels for reports.
    # Unmapped attendees keep their email local-part.
    "anonymize": {},
    # Your own identity(ies) — stripped from attendee lists since you are
    # in every meeting you have HR data for.
    "self": [],
    "providers": {
        "whoop": {
            # official OAuth (aggregates only — no per-minute HR):
            "client_id": "",
            "client_secret": "",
            "redirect_uri": "http://localhost:8765/callback",
            # unofficial login for the per-minute HR stream:
            "email": "",
            "password": "",
            "mode": "unofficial",
        },
        "fitbit": {
            "client_id": "",
            "client_secret": "",
            "redirect_uri": "http://localhost:8765/callback",
        },
        "google": {
            "client_id": "",
            "client_secret": "",
            "redirect_uri": "http://localhost:8765/callback",
        },
        "gcal": {
            "client_id": "",
            "client_secret": "",
            "redirect_uri": "http://localhost:8765/callback",
            "calendar_id": "primary",
        },
    },
}


def _deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config() -> dict[str, Any]:
    if CONFIG_PATH.exists():
        try:
            user = json.loads(CONFIG_PATH.read_text())
        except json.JSONDecodeError as e:
            raise SystemExit(f"config.json is not valid JSON: {e}") from e
    else:
        user = {}
    return _deep_merge(DEFAULTS, user)


def write_default_config(force: bool = False) -> bool:
    if CONFIG_PATH.exists() and not force:
        return False
    CONFIG_PATH.write_text(json.dumps(DEFAULTS, indent=2) + "\n")
    return True


def tzinfo(cfg: dict[str, Any]) -> ZoneInfo:
    return ZoneInfo(cfg.get("timezone", "UTC"))


def load_tokens() -> dict[str, Any]:
    if TOKENS_PATH.exists():
        return json.loads(TOKENS_PATH.read_text())
    return {}


def save_tokens(tokens: dict[str, Any]) -> None:
    # atomic write: a crash mid-write must never leave a half-written or
    # stale token file (single-use refresh tokens are unrecoverable).
    import os

    tmp = TOKENS_PATH.with_suffix(TOKENS_PATH.suffix + ".tmp")
    tmp.write_text(json.dumps(tokens, indent=2) + "\n")
    tmp.chmod(0o600)
    os.replace(tmp, TOKENS_PATH)
