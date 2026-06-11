"""Glue: load HR + meetings for a date range, score, render, write CSVs."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from pathlib import Path

from .analysis.baseline import daily_wear, score_meetings
from .analysis.scoring import score_people
from .calendars import load_meetings
from .config import OUT_DIR, tzinfo
from .providers.base import load_range
from .report import csv_out, terminal


def run_scoring(
    cfg: dict,
    start: date,
    end: date,
    provider: str | None = None,
    calendar_path: str | None = None,
    out_dir: Path | None = None,
    force_color: bool | None = None,
    source_label: str = "whoops",
) -> tuple[str, list, list]:
    tz = tzinfo(cfg)
    win_start = datetime.combine(start, time.min, tzinfo=tz)
    win_end = datetime.combine(end + timedelta(days=1), time.min, tzinfo=tz)

    # pad the HR cache load by a day on each side so meetings near midnight
    # at the range edges still have their full ±baseline window available
    hr = load_range(provider, start - timedelta(days=1), end + timedelta(days=1), tz)
    if not hr:
        raise SystemExit(
            f"no HR data cached for {start}..{end} — run 'sync'/'import' first "
            "(or 'demo' for synthetic data)"
        )
    meetings = load_meetings(cfg, win_start, win_end, calendar_path)
    if not meetings:
        raise SystemExit(f"no meetings found in {start}..{end}")

    a = cfg["analysis"]
    scores, skipped = score_meetings(
        meetings,
        hr,
        baseline_minutes=a["baseline_minutes"],
        min_meeting_coverage=a["min_meeting_coverage"],
        min_baseline_minutes=a["min_baseline_minutes"],
    )
    people, lam = score_people(scores, a["ridge_lambdas"])

    attendees_total = len({p for m in meetings for p in m.attendees})
    # show wear only for the requested range, not the ±1 day baseline pad
    wear = [
        w for w in daily_wear(hr, tz)
        if start.isoformat() <= w[0].split(" ")[1] <= end.isoformat()
    ]
    report = terminal.render(
        wear=wear,
        meetings_total=len(meetings),
        attendees_total=attendees_total,
        scores=scores,
        skipped=skipped,
        people=people,
        lam=lam,
        partial_threshold=a["partial_wear_threshold"],
        force_color=force_color,
        source=source_label,
    )

    out = out_dir or OUT_DIR
    csv_out.write_meeting_scores(out / "meeting_scores.csv", scores)
    csv_out.write_person_scores(out / "person_scores.csv", people)
    return report, scores, people
