"""Core data types shared across providers, calendars and analysis."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class Meeting:
    """A calendar event with attendees, timezone-aware start/end."""

    uid: str
    title: str
    start: datetime
    end: datetime
    attendees: list[str] = field(default_factory=list)
    organizer: str | None = None
    source: str = ""

    @property
    def duration_min(self) -> int:
        return max(0, int((self.end - self.start).total_seconds() // 60))


@dataclass
class MeetingScore:
    meeting: Meeting
    mean_hr: float
    baseline_mean: float
    baseline_std: float
    dbpm: float          # mean HR during meeting minus local baseline mean
    z: float             # dbpm in units of baseline std
    elev_pct: float      # share of meeting minutes above baseline_mean + 0.5*std
    minutes_covered: int # meeting minutes that had an HR sample
    minutes_total: int


@dataclass
class PersonScore:
    attendee: str
    n_meetings: int
    naive: float         # mean dbpm of attended meetings
    ridge: float         # ridge marginal effect (bpm)
    reliability: str     # high / med / low (data volume)
    label: str           # human verdict: prime suspect / calming / ...


# HR series are dicts mapping epoch-minute (int, unix_seconds // 60) -> bpm
# (float). A dict keyed by minute makes baseline window lookups O(1) and
# merging days trivial.
HRSeries = dict[int, float]


def minute_of(dt: datetime) -> int:
    return int(dt.timestamp() // 60)
