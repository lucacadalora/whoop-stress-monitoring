"""Google Calendar API reader (events.list with singleEvents=true).

Setup (one-time):
  1. console.cloud.google.com -> create project -> enable "Google Calendar API"
  2. OAuth consent screen (External, add yourself as test user)
  3. Credentials -> OAuth client ID -> Desktop app -> copy client_id/secret
     into config.json under providers.gcal
  4. python3 -m whoops auth gcal
"""

from __future__ import annotations

import urllib.parse
from datetime import datetime

from .. import oauth
from ..config import load_tokens, save_tokens
from ..models import Meeting
from .json_events import _from_gcal_items  # same item shape

AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPES = ["https://www.googleapis.com/auth/calendar.readonly"]
EVENTS_URL = "https://www.googleapis.com/calendar/v3/calendars/{cal}/events"


def auth(cfg: dict) -> None:
    p = cfg["providers"].get("gcal", {})
    if not p.get("client_id"):
        raise SystemExit(
            "providers.gcal.client_id missing in config.json — create a Desktop-app "
            "OAuth client in Google Cloud Console first (see whoops/calendars/gcal.py)."
        )
    tok = oauth.authorize_code_flow(
        AUTHORIZE_URL,
        TOKEN_URL,
        client_id=p["client_id"],
        client_secret=p.get("client_secret", ""),
        redirect_uri=p.get("redirect_uri", "http://localhost:8765/callback"),
        scopes=SCOPES,
        extra_authorize={"access_type": "offline", "prompt": "consent"},
    )
    tokens = load_tokens()
    tokens["gcal"] = tok
    save_tokens(tokens)
    print("gcal: tokens saved.")


def _access_token(cfg: dict) -> str:
    tokens = load_tokens()
    tok = tokens.get("gcal")
    if not tok:
        raise SystemExit("not authorized for Google Calendar — run: python3 -m whoops auth gcal")
    p = cfg["providers"].get("gcal", {})
    if tok.get("refresh_token"):
        fresh = oauth.refresh_token(
            TOKEN_URL, p["client_id"], tok["refresh_token"], p.get("client_secret", "")
        )
        fresh.setdefault("refresh_token", tok["refresh_token"])
        tokens["gcal"] = fresh
        save_tokens(tokens)
        return fresh["access_token"]
    return tok["access_token"]


def load_gcal(cfg: dict, start: datetime, end: datetime) -> list[Meeting]:
    access = _access_token(cfg)
    cal_id = cfg["providers"].get("gcal", {}).get("calendar_id", "primary")
    from ..config import tzinfo

    tz = tzinfo(cfg)
    items: list[dict] = []
    page_token = None
    while True:
        params = {
            "timeMin": start.isoformat(),
            "timeMax": end.isoformat(),
            "singleEvents": "true",
            "orderBy": "startTime",
            "maxResults": "250",
        }
        if page_token:
            params["pageToken"] = page_token
        url = (
            EVENTS_URL.format(cal=urllib.parse.quote(cal_id))
            + "?"
            + urllib.parse.urlencode(params)
        )
        resp = oauth.http_json(url, headers={"Authorization": f"Bearer {access}"})
        items.extend(resp.get("items", []))
        page_token = resp.get("nextPageToken")
        if not page_token:
            break
    return _from_gcal_items(items, tz, "gcal")
