"""Minimal RFC 5545 (.ics) parser covering typical work calendars.

Supports: line unfolding, VEVENT, DTSTART/DTEND (TZID / UTC / floating),
ATTENDEE (CN + mailto), ORGANIZER, STATUS:CANCELLED, EXDATE,
RECURRENCE-ID instance overrides, and an RRULE subset that covers normal
work meetings: FREQ=DAILY|WEEKLY, INTERVAL, BYDAY, UNTIL, COUNT.
All-day events are skipped (no meaningful HR window).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from ..config import tzinfo
from ..models import Meeting

# Common Windows/Outlook timezone names -> IANA. Extend as needed.
WINDOWS_TZ = {
    "SE Asia Standard Time": "Asia/Bangkok",
    "Singapore Standard Time": "Asia/Singapore",
    "Tokyo Standard Time": "Asia/Tokyo",
    "China Standard Time": "Asia/Shanghai",
    "India Standard Time": "Asia/Kolkata",
    "W. Europe Standard Time": "Europe/Berlin",
    "Romance Standard Time": "Europe/Paris",
    "GMT Standard Time": "Europe/London",
    "Central Europe Standard Time": "Europe/Budapest",
    "Eastern Standard Time": "America/New_York",
    "Central Standard Time": "America/Chicago",
    "Mountain Standard Time": "America/Denver",
    "Pacific Standard Time": "America/Los_Angeles",
    "AUS Eastern Standard Time": "Australia/Sydney",
    "UTC": "UTC",
}

WEEKDAYS = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}


def _unfold(text: str) -> list[str]:
    lines: list[str] = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw[:1] in (" ", "\t") and lines:
            lines[-1] += raw[1:]
        elif raw:
            lines.append(raw)
    return lines


def _split_prop(line: str) -> tuple[str, dict[str, str], str]:
    """'ATTENDEE;CN=Bob;ROLE=REQ:mailto:b@x' -> (name, params, value).
    The name/params section ends at the first ':' outside double quotes."""
    in_q = False
    for i, ch in enumerate(line):
        if ch == '"':
            in_q = not in_q
        elif ch == ":" and not in_q:
            head, value = line[:i], line[i + 1 :]
            break
    else:
        return line.upper(), {}, ""
    parts = head.split(";")
    name = parts[0].upper()
    params: dict[str, str] = {}
    for p in parts[1:]:
        if "=" in p:
            k, v = p.split("=", 1)
            params[k.upper()] = v.strip('"')
    return name, params, value


def _resolve_tz(tzid: str | None, default):
    if not tzid:
        return default
    try:
        return ZoneInfo(tzid)
    except Exception:
        if tzid in WINDOWS_TZ:
            return ZoneInfo(WINDOWS_TZ[tzid])
        return default


def _parse_ics_dt(value: str, params: dict[str, str], default_tz) -> datetime | None:
    """Returns aware datetime, or None for DATE-only (all-day) values."""
    if params.get("VALUE") == "DATE" or (len(value) == 8 and value.isdigit()):
        return None
    utc = value.endswith("Z")
    core = value.rstrip("Z")
    dt = datetime.strptime(core, "%Y%m%dT%H%M%S")
    if utc:
        return dt.replace(tzinfo=timezone.utc)
    return dt.replace(tzinfo=_resolve_tz(params.get("TZID"), default_tz))


def _unescape(s: str) -> str:
    return (
        s.replace("\\n", " ").replace("\\N", " ").replace("\\,", ",")
        .replace("\\;", ";").replace("\\\\", "\\")
    )


def _attendee_id(params: dict[str, str], value: str) -> str | None:
    if params.get("CUTYPE") in ("RESOURCE", "ROOM"):
        return None
    if params.get("PARTSTAT") == "DECLINED":
        return None
    if value.lower().startswith("mailto:"):
        return value[7:]
    return params.get("CN") or value or None


class _RawEvent:
    def __init__(self):
        self.props: list[tuple[str, dict, str]] = []

    def first(self, name: str) -> tuple[dict, str] | None:
        for n, p, v in self.props:
            if n == name:
                return p, v
        return None

    def all(self, name: str) -> list[tuple[dict, str]]:
        return [(p, v) for n, p, v in self.props if n == name]


def _parse_events(text: str) -> list[_RawEvent]:
    events: list[_RawEvent] = []
    cur: _RawEvent | None = None
    for line in _unfold(text):
        name, params, value = _split_prop(line)
        if name == "BEGIN" and value.upper() == "VEVENT":
            cur = _RawEvent()
        elif name == "END" and value.upper() == "VEVENT":
            if cur is not None:
                events.append(cur)
            cur = None
        elif cur is not None:
            cur.props.append((name, params, value))
    return events


def _parse_rrule(value: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in value.split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.upper()] = v
    return out


def _expand_rrule(
    dtstart: datetime,
    duration: timedelta,
    rrule: dict[str, str],
    exdates: set[datetime],
    win_start: datetime,
    win_end: datetime,
    default_tz,
) -> list[datetime]:
    freq = rrule.get("FREQ", "").upper()
    if freq not in ("DAILY", "WEEKLY", "MONTHLY", "YEARLY"):
        return []  # HOURLY/MINUTELY/SECONDLY are not real meeting cadences
    interval = max(1, int(rrule.get("INTERVAL", "1")))
    count = int(rrule["COUNT"]) if "COUNT" in rrule else None
    until: datetime | None = None
    if "UNTIL" in rrule:
        u = rrule["UNTIL"]
        if u.endswith("Z"):
            until = datetime.strptime(u, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        elif "T" in u:
            until = datetime.strptime(u, "%Y%m%dT%H%M%S").replace(tzinfo=default_tz)
        else:  # date-only UNTIL is inclusive of the whole day
            until = datetime.strptime(u, "%Y%m%d").replace(
                hour=23, minute=59, second=59, microsecond=999999, tzinfo=default_tz
            )

    if freq == "WEEKLY" and "BYDAY" in rrule:
        bydays = {WEEKDAYS[d] for d in rrule["BYDAY"].split(",") if d in WEEKDAYS}
    else:
        bydays = {dtstart.weekday()}
    if freq == "MONTHLY" and "BYMONTHDAY" in rrule:
        monthdays = {int(x) for x in rrule["BYMONTHDAY"].split(",") if x.lstrip("-").isdigit() and int(x) > 0}
    else:
        monthdays = {dtstart.day}

    occurrences: list[datetime] = []
    n_made = 0
    # iterate day by day from dtstart; cheap at human calendar scales
    day = dtstart
    # week arithmetic on calendar dates, not instants — DST shifts would
    # otherwise make a week 13d23h/14d1h and break interval counting
    week0 = dtstart.date() - timedelta(days=dtstart.weekday())
    # Without COUNT, an event that started years ago needn't be walked day
    # by day from its origin — fast-forward to just before the window.
    # (COUNT requires counting every occurrence from the start, so skip it.)
    if count is None and day + duration < win_start:
        target = (win_start - duration).date() - timedelta(days=2)
        if target > day.date():
            day = day.replace(year=target.year, month=target.month, day=target.day)
    hard_stop = win_end + timedelta(days=1)
    while day < hard_stop:
        ok = False
        if freq == "DAILY":
            ok = ((day.date() - dtstart.date()).days % interval) == 0
        elif freq == "WEEKLY":
            weeks = ((day.date() - timedelta(days=day.weekday())) - week0).days // 7
            ok = (weeks % interval) == 0 and day.weekday() in bydays
        elif freq == "MONTHLY":
            months = (day.year - dtstart.year) * 12 + (day.month - dtstart.month)
            ok = months >= 0 and (months % interval) == 0 and day.day in monthdays
        else:  # YEARLY — same month/day as DTSTART, every `interval` years
            ok = (
                day.month == dtstart.month
                and day.day == dtstart.day
                and ((day.year - dtstart.year) % interval) == 0
            )
        if ok and day >= dtstart:
            if until and day > until:
                break
            n_made += 1
            if count and n_made > count:
                break
            if day not in exdates and day + duration > win_start and day < win_end:
                occurrences.append(day)
        day += timedelta(days=1)
    return occurrences


def load_ics(path: Path, cfg: dict, win_start: datetime, win_end: datetime) -> list[Meeting]:
    default_tz = tzinfo(cfg)
    if not path.exists():
        raise SystemExit(f"calendar file not found: {path}")
    raw_events = _parse_events(path.read_text(encoding="utf-8", errors="replace"))

    # RECURRENCE-ID overrides: (uid, original start) -> replacement/cancellation
    overrides: dict[tuple[str, datetime], _RawEvent] = {}
    masters: list[_RawEvent] = []
    for ev in raw_events:
        rec = ev.first("RECURRENCE-ID")
        if rec:
            uid = (ev.first("UID") or ({}, ""))[1]
            rid = _parse_ics_dt(rec[1], rec[0], default_tz)
            if rid:
                overrides[(uid, rid)] = ev
        else:
            masters.append(ev)

    meetings: list[Meeting] = []

    def build(ev: _RawEvent, start: datetime, end: datetime, uid: str) -> Meeting | None:
        status = ev.first("STATUS")
        if status and status[1].upper() == "CANCELLED":
            return None
        summary = ev.first("SUMMARY")
        organizer = ev.first("ORGANIZER")
        attendees: list[str] = []
        for p, v in ev.all("ATTENDEE"):
            a = _attendee_id(p, v)
            if a:
                attendees.append(a)
        return Meeting(
            uid=uid,
            title=_unescape(summary[1]) if summary else "(untitled)",
            start=start,
            end=end,
            attendees=attendees,
            organizer=_attendee_id(*organizer) if organizer else None,
            source=str(path),
        )

    for ev in masters:
        uid = (ev.first("UID") or ({}, ""))[1]
        ds = ev.first("DTSTART")
        if not ds:
            continue
        start = _parse_ics_dt(ds[1], ds[0], default_tz)
        if start is None:  # all-day
            continue
        de = ev.first("DTEND")
        if de:
            end = _parse_ics_dt(de[1], de[0], default_tz)
            if end is None:
                continue
        else:
            dur = ev.first("DURATION")
            end = start + (_parse_duration(dur[1]) if dur else timedelta(hours=1))
        duration = end - start

        rrule_prop = ev.first("RRULE")
        if not rrule_prop:
            if start < win_end and end > win_start:
                m = build(ev, start, end, uid)
                if m:
                    meetings.append(m)
            continue

        # EXDATE without its own TZID must anchor to the event's DTSTART
        # zone (not the calendar default) or it won't match the instances.
        event_tz = start.tzinfo if start.tzinfo else default_tz
        exdates: set[datetime] = set()
        for p, v in ev.all("EXDATE"):
            for chunk in v.split(","):
                d = _parse_ics_dt(chunk, p, event_tz)
                if d:
                    exdates.add(d)

        for occ in _expand_rrule(
            start, duration, _parse_rrule(rrule_prop[1]), exdates,
            win_start, win_end, default_tz,
        ):
            override = overrides.get((uid, occ))
            if override is not None:
                ods = override.first("DTSTART")
                ode = override.first("DTEND")
                if not ods:
                    continue
                o_start = _parse_ics_dt(ods[1], ods[0], default_tz)
                o_end = (
                    _parse_ics_dt(ode[1], ode[0], default_tz) if ode
                    else (o_start + duration if o_start else None)
                )
                if o_start and o_end:
                    m = build(override, o_start, o_end, uid)
                    if m:
                        meetings.append(m)
            else:
                m = build(ev, occ, occ + duration, uid)
                if m:
                    meetings.append(m)

    return meetings


def _parse_duration(value: str) -> timedelta:
    """Parse ISO-8601 durations like PT1H30M / PT45M / P1D / P2W."""
    import re

    m = re.fullmatch(
        r"(?P<sign>[+-]?)P(?:(?P<w>\d+)W)?(?:(?P<d>\d+)D)?"
        r"(?:T(?:(?P<h>\d+)H)?(?:(?P<m>\d+)M)?(?:(?P<s>\d+)S)?)?",
        value,
    )
    if not m:
        return timedelta(hours=1)
    sign = -1 if m.group("sign") == "-" else 1
    return sign * timedelta(
        weeks=int(m.group("w") or 0),
        days=int(m.group("d") or 0),
        hours=int(m.group("h") or 0),
        minutes=int(m.group("m") or 0),
        seconds=int(m.group("s") or 0),
    )
