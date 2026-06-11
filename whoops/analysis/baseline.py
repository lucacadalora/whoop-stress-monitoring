"""Score meetings against their surrounding heart-rate baseline.

For each meeting we compare mean HR during the meeting with the mean HR
in a +/- N-minute window around it (default 90), excluding minutes that
fall inside ANY meeting so back-to-back calls don't contaminate each
other's baseline.
"""

from __future__ import annotations

import math

from ..models import HRSeries, Meeting, MeetingScore, minute_of


def _meeting_minutes(meeting: Meeting) -> range:
    return range(minute_of(meeting.start), minute_of(meeting.end))


def _mean_std(values: list[float]) -> tuple[float, float]:
    n = len(values)
    mean = sum(values) / n
    var = sum((v - mean) ** 2 for v in values) / n
    return mean, math.sqrt(var)


def score_meetings(
    meetings: list[Meeting],
    hr: HRSeries,
    baseline_minutes: int = 90,
    min_meeting_coverage: float = 0.5,
    min_baseline_minutes: int = 30,
) -> tuple[list[MeetingScore], list[tuple[Meeting, str]]]:
    """Return (scores, skipped) where skipped pairs a meeting with a reason."""
    busy: set[int] = set()
    for m in meetings:
        busy.update(_meeting_minutes(m))

    scores: list[MeetingScore] = []
    skipped: list[tuple[Meeting, str]] = []

    for m in meetings:
        mins = list(_meeting_minutes(m))
        if not mins:
            skipped.append((m, "zero duration"))
            continue

        in_meeting = [hr[t] for t in mins if t in hr]
        if len(in_meeting) < max(1, min_meeting_coverage * len(mins)):
            skipped.append((m, f"HR coverage {len(in_meeting)}/{len(mins)} min"))
            continue

        lo, hi = mins[0], mins[-1]
        window = list(range(lo - baseline_minutes, lo)) + list(
            range(hi + 1, hi + 1 + baseline_minutes)
        )
        base = [hr[t] for t in window if t in hr and t not in busy]
        if len(base) < max(1, min_baseline_minutes):  # never feed _mean_std []
            skipped.append((m, f"baseline only {len(base)} min"))
            continue

        base_mean, base_std = _mean_std(base)
        meet_mean, _ = _mean_std(in_meeting)
        dbpm = meet_mean - base_mean
        z = dbpm / base_std if base_std > 1e-9 else 0.0
        thresh = base_mean + 0.5 * base_std
        elev = sum(1 for v in in_meeting if v > thresh) / len(in_meeting)

        scores.append(
            MeetingScore(
                meeting=m,
                mean_hr=meet_mean,
                baseline_mean=base_mean,
                baseline_std=base_std,
                dbpm=dbpm,
                z=z,
                elev_pct=elev,
                minutes_covered=len(in_meeting),
                minutes_total=len(mins),
            )
        )

    scores.sort(key=lambda s: s.dbpm, reverse=True)
    return scores, skipped


def daily_wear(hr: HRSeries, tz) -> list[tuple[str, int]]:
    """Minutes of HR data per local calendar day, sorted by date."""
    from datetime import datetime, timezone

    counts: dict[str, int] = {}
    for t in hr:
        day = datetime.fromtimestamp(t * 60, tz=timezone.utc).astimezone(tz)
        counts[day.strftime("%a %Y-%m-%d")] = counts.get(day.strftime("%a %Y-%m-%d"), 0) + 1
    return sorted(counts.items(), key=lambda kv: kv[0].split(" ")[1])
