"""Tests for whoops.analysis.baseline.score_meetings using hand-built HR series."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from whoops.analysis.baseline import score_meetings
from whoops.models import HRSeries, Meeting, minute_of

TZ = ZoneInfo("Asia/Jakarta")


def _dt(hour: int, minute: int = 0) -> datetime:
    """An exact-minute-boundary aware datetime on a fixed day."""
    return datetime(2026, 6, 8, hour, minute, tzinfo=TZ)


def _fill(hr: HRSeries, start: datetime, end: datetime, value) -> None:
    """Fill [start, end) minute-by-minute. value is a float or fn(minute)->float."""
    m0, m1 = minute_of(start), minute_of(end)
    for m in range(m0, m1):
        hr[m] = value(m) if callable(value) else value


def _baseline_value(m: int) -> float:
    """Near-flat baseline around 60 bpm with a tiny deterministic ripple so the
    baseline std is nonzero (a perfectly flat baseline would force z == 0).
    Alternating 59/61 averages to exactly 60 over any even-length window."""
    return 59.0 if m % 2 == 0 else 61.0


class TestScoreMeetingsBasic(unittest.TestCase):
    def setUp(self):
        # HR from 07:00 to 14:00, ~60 bpm everywhere except the meeting window.
        self.meeting = Meeting(
            uid="m1", title="hot meeting", start=_dt(10, 0), end=_dt(10, 30)
        )
        self.hr: HRSeries = {}
        _fill(self.hr, _dt(7, 0), _dt(14, 0), _baseline_value)
        _fill(self.hr, self.meeting.start, self.meeting.end, 75.0)

    def test_elevated_meeting_scored(self):
        scores, skipped = score_meetings([self.meeting], self.hr)
        self.assertEqual(skipped, [])
        self.assertEqual(len(scores), 1)
        s = scores[0]
        self.assertIs(s.meeting, self.meeting)
        self.assertAlmostEqual(s.baseline_mean, 60.0, delta=0.2)
        self.assertAlmostEqual(s.mean_hr, 75.0, delta=1e-9)
        self.assertAlmostEqual(s.dbpm, 15.0, delta=0.2)
        self.assertGreater(s.z, 0.0)
        self.assertEqual(s.elev_pct, 1.0)
        self.assertEqual(s.minutes_total, 30)
        self.assertEqual(s.minutes_covered, 30)

    def test_full_coverage_counts(self):
        scores, _ = score_meetings([self.meeting], self.hr)
        self.assertEqual(scores[0].minutes_covered, scores[0].minutes_total)


class TestScoreMeetingsSkips(unittest.TestCase):
    def test_insufficient_hr_coverage_skipped_with_reason(self):
        meeting = Meeting(uid="m1", title="bare", start=_dt(10, 0), end=_dt(11, 0))
        hr: HRSeries = {}
        # Plenty of baseline either side, but only 10 of 60 meeting minutes.
        _fill(hr, _dt(8, 0), _dt(10, 0), _baseline_value)
        _fill(hr, _dt(11, 0), _dt(13, 0), _baseline_value)
        _fill(hr, _dt(10, 0), _dt(10, 10), 70.0)
        scores, skipped = score_meetings([meeting], hr)
        self.assertEqual(scores, [])
        self.assertEqual(len(skipped), 1)
        m, reason = skipped[0]
        self.assertIs(m, meeting)
        self.assertIn("HR coverage 10/60", reason)

    def test_zero_duration_meeting_skipped(self):
        meeting = Meeting(uid="m0", title="instant", start=_dt(10, 0), end=_dt(10, 0))
        hr: HRSeries = {}
        _fill(hr, _dt(8, 0), _dt(12, 0), _baseline_value)
        scores, skipped = score_meetings([meeting], hr)
        self.assertEqual(scores, [])
        self.assertEqual(len(skipped), 1)
        m, reason = skipped[0]
        self.assertIs(m, meeting)
        self.assertEqual(reason, "zero duration")

    def test_insufficient_baseline_skipped_with_reason(self):
        meeting = Meeting(uid="m1", title="lonely", start=_dt(10, 0), end=_dt(10, 30))
        hr: HRSeries = {}
        # Full meeting coverage but only 10 baseline minutes before, none after.
        _fill(hr, _dt(9, 50), _dt(10, 0), _baseline_value)
        _fill(hr, _dt(10, 0), _dt(10, 30), 75.0)
        scores, skipped = score_meetings([meeting], hr)
        self.assertEqual(scores, [])
        self.assertEqual(len(skipped), 1)
        m, reason = skipped[0]
        self.assertIn("baseline only 10 min", reason)


class TestBaselineExcludesOtherMeetings(unittest.TestCase):
    def test_adjacent_hot_meeting_does_not_contaminate_baseline(self):
        # Meeting A 10:00-10:30 at 75 bpm; meeting B 10:30-11:30 at 100 bpm
        # sits inside A's trailing 90-minute baseline window. The busy-minute
        # exclusion must keep A's baseline_mean at ~60, not pulled up by B.
        a = Meeting(uid="a", title="A", start=_dt(10, 0), end=_dt(10, 30))
        b = Meeting(uid="b", title="B", start=_dt(10, 30), end=_dt(11, 30))
        hr: HRSeries = {}
        _fill(hr, _dt(7, 0), _dt(14, 0), _baseline_value)
        _fill(hr, a.start, a.end, 75.0)
        _fill(hr, b.start, b.end, 100.0)

        scores, skipped = score_meetings([a, b], hr)
        self.assertEqual(skipped, [])
        self.assertEqual(len(scores), 2)
        by_uid = {s.meeting.uid: s for s in scores}

        sa = by_uid["a"]
        self.assertAlmostEqual(sa.baseline_mean, 60.0, delta=0.6)
        self.assertAlmostEqual(sa.dbpm, 15.0, delta=0.6)
        # Without exclusion the 60 minutes of B at 100 bpm would push A's
        # baseline mean to ~73; make sure we are nowhere near that.
        self.assertLess(sa.baseline_mean, 65.0)

        sb = by_uid["b"]
        self.assertAlmostEqual(sb.baseline_mean, 60.0, delta=0.6)
        self.assertAlmostEqual(sb.mean_hr, 100.0, delta=1e-9)

    def test_scores_sorted_by_dbpm_descending(self):
        a = Meeting(uid="a", title="A", start=_dt(10, 0), end=_dt(10, 30))
        b = Meeting(uid="b", title="B", start=_dt(12, 0), end=_dt(12, 30))
        hr: HRSeries = {}
        _fill(hr, _dt(7, 0), _dt(15, 0), _baseline_value)
        _fill(hr, a.start, a.end, 70.0)
        _fill(hr, b.start, b.end, 90.0)
        scores, _ = score_meetings([a, b], hr)
        self.assertEqual([s.meeting.uid for s in scores], ["b", "a"])
        self.assertGreaterEqual(scores[0].dbpm, scores[1].dbpm)


if __name__ == "__main__":
    unittest.main()
