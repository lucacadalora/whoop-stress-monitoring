"""Regression tests for bugs found and fixed in the adversarial review."""

from __future__ import annotations

import struct
import unittest
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from whoops.analysis.baseline import score_meetings
from whoops.analysis.ridge import ridge_with_loocv
from whoops.analysis.scoring import score_people
from whoops.calendars.ics import _parse_duration
from whoops.models import Meeting, MeetingScore, minute_of
from whoops.providers.garmin import FIT_EPOCH_OFFSET, parse_fit

TZ = ZoneInfo("Asia/Jakarta")


def _meeting(title, start, mins, attendees):
    return Meeting(uid=title, title=title, start=start,
                   end=start + timedelta(minutes=mins), attendees=attendees)


def _score(meeting, dbpm):
    return MeetingScore(meeting=meeting, mean_hr=70, baseline_mean=70 - dbpm,
                        baseline_std=2.0, dbpm=dbpm, z=dbpm / 2, elev_pct=0.5,
                        minutes_covered=meeting.duration_min,
                        minutes_total=meeting.duration_min)


class TestRidgeSingular(unittest.TestCase):
    def test_all_singular_lambdas_raises_not_crashes_solve(self):
        # collinear columns + only lambda 0 -> every fit singular
        x = [[v, v] for v in (1.0, 2.0, 3.0, 4.0)]
        y = [1.0, 2.0, 3.0, 4.0]
        with self.assertRaises(ValueError):
            ridge_with_loocv(x, y, [0.0])

    def test_score_people_degrades_to_naive_on_singular(self):
        # one attendee in every meeting (collinear with intercept), lambdas=[0]
        base = datetime(2026, 6, 1, 9, 0, tzinfo=TZ)
        scores = [
            _score(_meeting("m0", base, 30, ["solo"]), 5.0),
            _score(_meeting("m1", base + timedelta(days=1), 30, ["solo"]), 6.0),
            _score(_meeting("m2", base + timedelta(days=2), 30, ["solo"]), 4.0),
        ]
        people, lam = score_people(scores, [0.0])  # must NOT raise
        self.assertEqual(len(people), 1)
        self.assertEqual(people[0].attendee, "solo")
        # ridge falls back to naive (== 0 when solo is in every meeting)
        self.assertAlmostEqual(people[0].ridge, people[0].naive)


class TestBaselineEmptyGuard(unittest.TestCase):
    def test_min_baseline_zero_does_not_divide_by_zero(self):
        start = datetime(2026, 6, 1, 9, 0, tzinfo=TZ)
        m = _meeting("m", start, 30, ["x"])
        # HR only inside the meeting, nothing around it
        hr = {minute_of(start) + i: 75.0 for i in range(30)}
        scores, skipped = score_meetings(
            [m], hr, baseline_minutes=90, min_meeting_coverage=0.5,
            min_baseline_minutes=0,
        )
        # no baseline data -> meeting skipped, no ZeroDivisionError
        self.assertEqual(scores, [])
        self.assertEqual(len(skipped), 1)


class TestDurationParser(unittest.TestCase):
    def test_week_duration(self):
        self.assertEqual(_parse_duration("P2W"), timedelta(weeks=2))

    def test_negative_duration(self):
        self.assertEqual(_parse_duration("-PT15M"), timedelta(minutes=-15))

    def test_compound(self):
        self.assertEqual(_parse_duration("PT1H30M"), timedelta(hours=1, minutes=30))


class TestFitTruncation(unittest.TestCase):
    def _wrap(self, records):
        header = bytes([12, 0x10]) + struct.pack("<H", 2100)
        header += struct.pack("<I", len(records)) + b".FIT"
        return header + records + b"\x00\x00"

    def test_truncated_dev_field_def_does_not_raise(self):
        # definition claims developer fields but the def bytes are cut off
        recs = bytes([0x60, 0, 0]) + struct.pack("<H", 20) + bytes([1])
        recs += bytes([253, 4, 0x86])
        recs += bytes([3])  # n_dev=3 but no dev-field-def bytes follow
        # must return cleanly, not raise IndexError
        self.assertEqual(parse_fit(self._wrap(recs)), [])

    def test_truncated_final_data_message_stops_cleanly(self):
        ts = 1_000_000_000
        recs = bytes([0x40, 0, 0]) + struct.pack("<H", 20) + bytes([2])
        recs += bytes([253, 4, 0x86]) + bytes([3, 1, 0x02])
        recs += bytes([0x00]) + struct.pack("<I", ts) + bytes([70])  # ok
        recs += bytes([0x00]) + struct.pack("<I", ts + 60)  # truncated: no HR byte
        samples = parse_fit(self._wrap(recs))
        self.assertEqual(samples, [(ts + FIT_EPOCH_OFFSET, 70.0)])


class TestRecurrence(unittest.TestCase):
    def _ics(self, body: str):
        import tempfile
        from pathlib import Path

        from whoops.calendars.ics import load_ics

        f = Path(tempfile.mkdtemp()) / "c.ics"
        f.write_text("BEGIN:VCALENDAR\n" + body + "END:VCALENDAR\n")
        cfg = {"timezone": "Asia/Jakarta"}
        win_s = datetime(2026, 1, 1, tzinfo=TZ)
        win_e = datetime(2026, 12, 31, tzinfo=TZ)
        return load_ics(f, cfg, win_s, win_e)

    def test_monthly_recurrence_expands(self):
        ms = self._ics(
            "BEGIN:VEVENT\nUID:m1\nDTSTART;TZID=Asia/Jakarta:20260115T100000\n"
            "DTEND;TZID=Asia/Jakarta:20260115T103000\nSUMMARY:monthly 1on1\n"
            "RRULE:FREQ=MONTHLY;COUNT=4\nEND:VEVENT\n"
        )
        self.assertEqual(len(ms), 4)
        self.assertEqual([m.start.month for m in ms], [1, 2, 3, 4])
        self.assertTrue(all(m.start.day == 15 for m in ms))

    def test_yearly_recurrence_expands(self):
        ms = self._ics(
            "BEGIN:VEVENT\nUID:y1\nDTSTART;TZID=Asia/Jakarta:20200620T090000\n"
            "DTEND;TZID=Asia/Jakarta:20200620T093000\nSUMMARY:anniversary\n"
            "RRULE:FREQ=YEARLY\nEND:VEVENT\n"
        )
        # started 2020, no UNTIL/COUNT -> one instance inside the 2026 window
        self.assertEqual(len(ms), 1)
        self.assertEqual((ms[0].start.year, ms[0].start.month, ms[0].start.day),
                         (2026, 6, 20))

    def test_old_weekly_fast_forwards_into_window(self):
        # weekly meeting that started in 2019; must still appear in 2026
        # window without scanning unboundedly (and without COUNT skew)
        ms = self._ics(
            "BEGIN:VEVENT\nUID:w1\nDTSTART;TZID=Asia/Jakarta:20190107T100000\n"
            "DTEND;TZID=Asia/Jakarta:20190107T103000\nSUMMARY:weekly sync\n"
            "RRULE:FREQ=WEEKLY;BYDAY=MO\nEND:VEVENT\n"
        )
        self.assertTrue(len(ms) >= 50)  # ~52 Mondays in 2026
        self.assertTrue(all(m.start.weekday() == 0 for m in ms))
        self.assertTrue(all(m.start.year == 2026 for m in ms))


class TestAttendeeMaskCollision(unittest.TestCase):
    def test_same_localpart_different_domain_kept_distinct(self):
        from whoops.calendars import _apply_identity

        base = datetime(2026, 6, 1, 9, 0, tzinfo=TZ)
        m = _meeting("m", base, 30, ["john@a.com", "john@b.com"])
        out = _apply_identity([m], {"self": [], "anonymize": {}})
        self.assertEqual(len(out[0].attendees), 2)
        self.assertIn("john", out[0].attendees)
        self.assertIn("john@b.com", out[0].attendees)


if __name__ == "__main__":
    unittest.main()
