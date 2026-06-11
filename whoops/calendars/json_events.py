"""calendar_events.json — the simplest calendar source.

Format (list of events):
[
  {
    "title": "daily standup",
    "start": "2026-06-08T09:30:00+07:00",   // or naive local time
    "end":   "2026-06-08T09:45:00+07:00",
    "attendees": ["manager@co.com", "engg_1@co.com"]
  },
  ...
]
Also accepts a Google Calendar API events.list response dump
({"items": [...]}) — handy if you fetched events with curl.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from ..config import tzinfo
from ..models import Meeting


def _parse_dt(value: str, tz) -> datetime:
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt


def load_json_events(path: Path, cfg: dict) -> list[Meeting]:
    tz = tzinfo(cfg)
    if not path.exists():
        raise SystemExit(f"calendar file not found: {path}")
    try:
        raw = json.loads(path.read_text())
    except json.JSONDecodeError as e:
        raise SystemExit(f"calendar file is not valid JSON ({path}): {e}") from e

    if isinstance(raw, dict) and "items" in raw:  # Google API dump
        return _from_gcal_items(raw["items"], tz, str(path))

    meetings: list[Meeting] = []
    for i, ev in enumerate(raw):
        if not ev.get("start") or not ev.get("end"):
            continue
        meetings.append(
            Meeting(
                uid=ev.get("uid", f"json-{i}"),
                title=ev.get("title", ev.get("summary", "(untitled)")),
                start=_parse_dt(ev["start"], tz),
                end=_parse_dt(ev["end"], tz),
                attendees=list(ev.get("attendees", [])),
                organizer=ev.get("organizer"),
                source=str(path),
            )
        )
    return meetings


def _from_gcal_items(items: list[dict], tz, source: str) -> list[Meeting]:
    meetings: list[Meeting] = []
    for ev in items:
        if ev.get("status") == "cancelled":
            continue
        start = ev.get("start", {}).get("dateTime")
        end = ev.get("end", {}).get("dateTime")
        if not start or not end:  # skip all-day events
            continue
        attendees = [
            a.get("email", a.get("displayName", "?"))
            for a in ev.get("attendees", [])
            if not a.get("resource") and a.get("responseStatus") != "declined"
        ]
        meetings.append(
            Meeting(
                uid=ev.get("id", ""),
                title=ev.get("summary", "(untitled)"),
                start=_parse_dt(start, tz),
                end=_parse_dt(end, tz),
                attendees=attendees,
                organizer=(ev.get("organizer") or {}).get("email"),
                source=source,
            )
        )
    return meetings
