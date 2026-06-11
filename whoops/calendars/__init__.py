"""Calendar ingestion: JSON event lists, ICS files, Google Calendar API."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from ..models import Meeting


def load_meetings(cfg: dict, start: datetime, end: datetime, override_path: str | None = None) -> list[Meeting]:
    """Load meetings in [start, end) from the configured calendar source."""
    cal = cfg.get("calendar", {})
    source = cal.get("source", "json")
    path = override_path or cal.get("path", "")
    if override_path:
        source = "ics" if override_path.lower().endswith(".ics") else "json"

    if source == "json":
        from .json_events import load_json_events
        meetings = load_json_events(Path(path), cfg)
    elif source == "ics":
        from .ics import load_ics
        meetings = load_ics(Path(path), cfg, start, end)
    elif source == "gcal":
        from .gcal import load_gcal
        meetings = load_gcal(cfg, start, end)
    else:
        raise ValueError(f"unknown calendar source: {source}")

    meetings = [m for m in meetings if m.start < end and m.end > start]
    meetings = _apply_identity(meetings, cfg)
    meetings.sort(key=lambda m: m.start)
    return meetings


def _apply_identity(meetings: list[Meeting], cfg: dict) -> list[Meeting]:
    """Strip the user's own identity and apply the anonymize map."""
    selves = {s.lower() for s in cfg.get("self", [])}
    anon = {k.lower(): v for k, v in cfg.get("anonymize", {}).items()}
    # track which raw identities map to each local-part so that two distinct
    # people sharing a local-part (john@a.com vs john@b.com) don't collapse
    localpart_owners: dict[str, str] = {}

    def mask(raw: str) -> str | None:
        low = raw.lower()
        if low in selves:
            return None
        if low in anon:
            return anon[low]
        if "@" not in raw:
            return raw
        local = raw.split("@")[0]
        owner = localpart_owners.get(local)
        if owner is None:
            localpart_owners[local] = low
            return local
        if owner == low:
            return local
        # collision: a different identity already owns this local-part —
        # disambiguate by appending the domain so they stay distinct
        return f"{local}@{raw.split('@', 1)[1]}"

    for m in meetings:
        seen: list[str] = []
        for a in m.attendees:
            masked = mask(a)
            if masked and masked not in seen:
                seen.append(masked)
        m.attendees = seen
    return meetings
