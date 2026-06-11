"""Synthetic data generator — lets you run the full product end-to-end
before any wearable account exists, and validates that the ridge model
recovers a known ground truth.

Hidden per-person stress weights drive the simulated HR during meetings;
the demo then checks whether the analysis pipeline rediscovers them.
"""

from __future__ import annotations

import json
import math
import random
from datetime import date, datetime, time, timedelta

from ..config import PROJECT_ROOT, tzinfo
from ..models import Meeting
from .base import HRProvider, save_day

GROUND_TRUTH = {
    "pm_growth": 6.0,
    "team_1_person": 2.8,
    "engg_1": 1.3,
    "ios_engg": 1.0,
    "team_2_person": 0.9,
    "manager": 0.2,
    "engg_2": -1.2,
    "senior_dev": -3.4,
}

# (title, weekdays 0=Mon, start "HH:MM", minutes, attendees, extra_stress)
TEMPLATES = [
    ("daily standup", [0, 1, 2, 3, 4], "09:30", 15, ["manager", "ios_engg", "engg_1", "pm_growth"], 1.0),
    ("growth review", [1], "14:00", 60, ["manager", "pm_growth", "team_1_person", "team_2_person"], 2.0),
    ("sprint planning", [0], "10:00", 60, ["manager", "pm_growth", "team_1_person"], 1.5),
    ("client call", [3], "16:00", 45, ["manager", "pm_growth", "team_1_person"], 2.0),
    ("brainstorming", [2], "15:00", 60, ["pm_growth", "engg_1", "team_2_person"], 1.0),
    ("roadmap sync", [4], "11:00", 45, ["pm_growth", "manager", "ios_engg"], 1.0),
    ("product demo", [4], "15:00", 30, ["manager", "ios_engg", "engg_2", "pm_growth"], 2.5),
    ("all-hands", [2], "17:00", 45, ["manager", "senior_dev", "ios_engg", "engg_1", "engg_2", "pm_growth"], 0.5),
    ("sprint retro", [4], "14:00", 45, ["manager", "pm_growth", "senior_dev", "engg_1", "engg_2"], 0.5),
    ("ios platform sync", [1], "11:00", 30, ["ios_engg", "senior_dev", "engg_1"], 0.0),
    ("bug triage", [3], "10:30", 30, ["ios_engg", "engg_1", "engg_2"], 0.0),
    ("1:1 manager", [0], "16:30", 30, ["manager"], 0.5),
    ("eng standup", [1, 3], "09:00", 15, ["manager", "senior_dev", "ios_engg", "engg_1", "engg_2"], 0.0),
    ("design review", [2], "10:30", 45, ["manager", "senior_dev", "ios_engg", "engg_1"], 0.0),
    ("pairing session", [1], "15:30", 60, ["manager", "senior_dev", "engg_1"], 0.0),
    ("code review", [3], "14:00", 45, ["manager", "senior_dev", "engg_1", "engg_2"], 0.0),
    ("arch review", [0], "14:30", 45, ["senior_dev", "ios_engg", "engg_2"], 0.0),
    ("1:1 senior dev", [4], "16:30", 30, ["senior_dev", "manager"], 0.0),
]


class SyntheticProvider(HRProvider):
    name = "synthetic"

    def generate(
        self, days: int = 14, seed: int = 7, end_day: date | None = None
    ) -> tuple[list[Meeting], date, date]:
        """Generate HR cache days + calendar_events.json; return meetings
        and the [start_day, end_day] range generated."""
        tz = tzinfo(self.cfg)
        rng = random.Random(seed)
        last = end_day or date.today()
        first = last - timedelta(days=days - 1)

        meetings = self._make_meetings(first, last, tz)
        busy: dict[int, float] = {}  # epoch_minute -> meeting stress bump
        for m in meetings:
            bump = m._stress  # type: ignore[attr-defined]
            m0 = int(m.start.timestamp() // 60)
            m1 = int(m.end.timestamp() // 60)
            for t in range(m0, m1):
                # stress builds in the first minutes, fades near the end
                pos = (t - m0) / max(1, m1 - m0)
                shape = 0.6 + 0.4 * math.sin(min(pos * 2.2, 1.0) * math.pi / 2)
                busy[t] = busy.get(t, 0.0) + bump * shape

        partial_day = first + timedelta(days=max(0, days - 5))  # one partial-wear day
        day = first
        while day <= last:
            samples = self._make_day(day, tz, rng, busy, partial=(day == partial_day))
            save_day(self.name, day.isoformat(), samples)
            day += timedelta(days=1)

        out = PROJECT_ROOT / "data" / "samples" / "calendar_events.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(
            json.dumps(
                [
                    {
                        "title": m.title,
                        "start": m.start.isoformat(),
                        "end": m.end.isoformat(),
                        "attendees": m.attendees,
                    }
                    for m in meetings
                ],
                indent=2,
            )
            + "\n"
        )
        return meetings, first, last

    def _make_meetings(self, first: date, last: date, tz) -> list[Meeting]:
        meetings: list[Meeting] = []
        rng = random.Random(99)  # independent stream: same calendar across seeds
        day = first
        i = 0
        while day <= last:
            for title, wdays, hhmm, mins, attendees, extra in TEMPLATES:
                if day.weekday() not in wdays:
                    continue
                # not every recurring meeting happens every week
                if rng.random() < 0.25:
                    continue
                hh, mm = map(int, hhmm.split(":"))
                start = datetime.combine(day, time(hh, mm), tzinfo=tz)
                m = Meeting(
                    uid=f"syn-{i}",
                    title=title,
                    start=start,
                    end=start + timedelta(minutes=mins),
                    attendees=list(attendees),
                    source="synthetic",
                )
                m._stress = 1.5 + extra + sum(  # type: ignore[attr-defined]
                    GROUND_TRUTH[a] for a in attendees
                )
                meetings.append(m)
                i += 1
            day += timedelta(days=1)
        return meetings

    def _make_day(
        self, day: date, tz, rng: random.Random, busy: dict[int, float], partial: bool
    ) -> list[tuple[int, float]]:
        start = datetime.combine(day, time.min, tzinfo=tz)
        m0 = int(start.timestamp() // 60)
        samples: list[tuple[int, float]] = []
        drift = 0.0
        for k in range(1440):
            if partial and 14 * 60 <= k < 20 * 60 + 40:
                continue  # band off the wrist
            h = k / 60.0
            # circadian: low in sleep, ramp after waking, soft evening decline
            if h < 6.0:
                base = 52 + 2 * math.sin(h)
            elif h < 8.0:
                base = 52 + (h - 6.0) * 7.5
            elif h < 22.0:
                base = 67 + 2.5 * math.sin((h - 8) / 14 * math.pi)
            else:
                base = 67 - (h - 22.0) * 5
            drift = max(-4.0, min(4.0, drift + rng.gauss(0, 0.35)))
            bpm = base + drift + rng.gauss(0, 1.6) + busy.get(m0 + k, 0.0)
            samples.append((m0 + k, max(40.0, bpm)))
        return samples
