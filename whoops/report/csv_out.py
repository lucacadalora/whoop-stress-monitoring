"""CSV outputs: meeting_scores.csv and person_scores.csv."""

from __future__ import annotations

import csv
import json
from pathlib import Path

from ..models import MeetingScore, PersonScore


def write_meeting_scores(path: Path, scores: list[MeetingScore]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(
            [
                "start", "end", "title", "dbpm", "z", "elev_pct", "mean_hr",
                "baseline_mean", "baseline_std", "minutes_covered",
                "minutes_total", "attendees",
            ]
        )
        for s in scores:
            w.writerow(
                [
                    s.meeting.start.isoformat(),
                    s.meeting.end.isoformat(),
                    s.meeting.title,
                    f"{s.dbpm:.2f}",
                    f"{s.z:.3f}",
                    f"{s.elev_pct:.3f}",
                    f"{s.mean_hr:.1f}",
                    f"{s.baseline_mean:.1f}",
                    f"{s.baseline_std:.2f}",
                    s.minutes_covered,
                    s.minutes_total,
                    # JSON-encode so attendee names containing ';' stay
                    # unambiguous (and CSV-quoting handles the rest)
                    json.dumps(s.meeting.attendees, ensure_ascii=False),
                ]
            )


def write_person_scores(path: Path, people: list[PersonScore]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["attendee", "n_meetings", "naive_dbpm", "ridge_effect_bpm", "reliability", "label"])
        for ps in people:
            w.writerow(
                [
                    ps.attendee,
                    ps.n_meetings,
                    f"{ps.naive:.2f}",
                    f"{ps.ridge:.2f}",
                    ps.reliability,
                    ps.label,
                ]
            )
