"""Tests for whoops.calendars.ics.load_ics against small inline fixtures.

2026-06-08 is a Monday; most fixtures hang off that week in Asia/Jakarta
(UTC+7, no DST).
"""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from whoops.calendars.ics import load_ics

TZ = ZoneInfo("Asia/Jakarta")
CFG = {"timezone": "Asia/Jakarta"}


def _jkt(*args) -> datetime:
    return datetime(*args, tzinfo=TZ)


class IcsTestCase(unittest.TestCase):
    """Writes fixture lines to a temp .ics file and parses it."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def load(self, body_lines, win_start=None, win_end=None):
        lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//tests//EN"]
        lines += body_lines
        lines += ["END:VCALENDAR"]
        path = Path(self._tmp.name) / "fixture.ics"
        # Real exports use CRLF; the parser must normalise it.
        path.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")
        return load_ics(
            path,
            CFG,
            win_start or _jkt(2026, 6, 1),
            win_end or _jkt(2026, 6, 30),
        )


class TestSimpleEvent(IcsTestCase):
    BODY = [
        "BEGIN:VEVENT",
        "UID:simple-1",
        "DTSTART;TZID=Asia/Jakarta:20260608T090000",
        "DTEND;TZID=Asia/Jakarta:20260608T100000",
        "SUMMARY:Weekly sync",
        "ORGANIZER;CN=Boss:mailto:boss@co.com",
        "ATTENDEE;CN=Alice;PARTSTAT=ACCEPTED:mailto:alice@co.com",
        "ATTENDEE;CN=Bob;PARTSTAT=TENTATIVE:mailto:bob@co.com",
        "END:VEVENT",
    ]

    def test_simple_vevent(self):
        meetings = self.load(self.BODY)
        self.assertEqual(len(meetings), 1)
        m = meetings[0]
        self.assertEqual(m.uid, "simple-1")
        self.assertEqual(m.title, "Weekly sync")
        self.assertEqual(m.start, _jkt(2026, 6, 8, 9, 0))
        self.assertEqual(m.end, _jkt(2026, 6, 8, 10, 0))
        self.assertEqual(m.start.utcoffset().total_seconds(), 7 * 3600)
        self.assertEqual(m.attendees, ["alice@co.com", "bob@co.com"])
        self.assertEqual(m.organizer, "boss@co.com")
        self.assertEqual(m.duration_min, 60)

    def test_event_outside_window_dropped(self):
        meetings = self.load(
            self.BODY, win_start=_jkt(2026, 7, 1), win_end=_jkt(2026, 7, 31)
        )
        self.assertEqual(meetings, [])


class TestLineHandling(IcsTestCase):
    def test_folded_long_line_unfolds(self):
        body = [
            "BEGIN:VEVENT",
            "UID:fold-1",
            "DTSTART;TZID=Asia/Jakarta:20260608T090000",
            "DTEND;TZID=Asia/Jakarta:20260608T093000",
            "SUMMARY:Quarterly planning with the whole",
            "  extended leadership team",  # continuation: 1 fold space + 1 real space
            "END:VEVENT",
        ]
        meetings = self.load(body)
        self.assertEqual(len(meetings), 1)
        self.assertEqual(
            meetings[0].title,
            "Quarterly planning with the whole extended leadership team",
        )

    def test_escaped_summary_unescaped(self):
        body = [
            "BEGIN:VEVENT",
            "UID:esc-1",
            "DTSTART;TZID=Asia/Jakarta:20260608T090000",
            "DTEND;TZID=Asia/Jakarta:20260608T093000",
            "SUMMARY:Team\\, sync",
            "END:VEVENT",
        ]
        meetings = self.load(body)
        self.assertEqual(len(meetings), 1)
        self.assertEqual(meetings[0].title, "Team, sync")


class TestTimes(IcsTestCase):
    def test_utc_z_suffix(self):
        body = [
            "BEGIN:VEVENT",
            "UID:utc-1",
            "DTSTART:20260608T020000Z",
            "DTEND:20260608T030000Z",
            "SUMMARY:UTC event",
            "END:VEVENT",
        ]
        meetings = self.load(body)
        self.assertEqual(len(meetings), 1)
        m = meetings[0]
        self.assertEqual(m.start.utcoffset().total_seconds(), 0)
        # 02:00Z == 09:00 in Jakarta
        self.assertEqual(m.start, _jkt(2026, 6, 8, 9, 0))
        self.assertEqual(m.end, _jkt(2026, 6, 8, 10, 0))

    def test_all_day_event_skipped(self):
        body = [
            "BEGIN:VEVENT",
            "UID:allday-1",
            "DTSTART;VALUE=DATE:20260610",
            "DTEND;VALUE=DATE:20260611",
            "SUMMARY:Public holiday",
            "END:VEVENT",
        ]
        self.assertEqual(self.load(body), [])


class TestStatus(IcsTestCase):
    def test_cancelled_event_skipped(self):
        body = [
            "BEGIN:VEVENT",
            "UID:cancelled-1",
            "DTSTART;TZID=Asia/Jakarta:20260608T090000",
            "DTEND;TZID=Asia/Jakarta:20260608T100000",
            "SUMMARY:Cancelled sync",
            "STATUS:CANCELLED",
            "END:VEVENT",
        ]
        self.assertEqual(self.load(body), [])


class TestRecurrence(IcsTestCase):
    def _weekly_master(self, rrule: str, extra=()):
        return [
            "BEGIN:VEVENT",
            "UID:rec-1",
            "DTSTART;TZID=Asia/Jakarta:20260608T090000",  # Monday
            "DTEND;TZID=Asia/Jakarta:20260608T093000",
            f"RRULE:{rrule}",
            *extra,
            "SUMMARY:Recurring sync",
            "END:VEVENT",
        ]

    def test_weekly_byday_three_week_window(self):
        meetings = self.load(
            self._weekly_master("FREQ=WEEKLY;BYDAY=MO,WE;INTERVAL=1"),
            win_start=_jkt(2026, 6, 8),
            win_end=_jkt(2026, 6, 29),
        )
        starts = sorted(m.start for m in meetings)
        expected = [
            _jkt(2026, 6, 8, 9, 0),
            _jkt(2026, 6, 10, 9, 0),
            _jkt(2026, 6, 15, 9, 0),
            _jkt(2026, 6, 17, 9, 0),
            _jkt(2026, 6, 22, 9, 0),
            _jkt(2026, 6, 24, 9, 0),
        ]
        self.assertEqual(starts, expected)
        for m in meetings:
            self.assertEqual(m.duration_min, 30)
            self.assertEqual(m.title, "Recurring sync")

    def test_weekly_count_limits_instances(self):
        meetings = self.load(
            self._weekly_master("FREQ=WEEKLY;COUNT=3"),
            win_start=_jkt(2026, 6, 1),
            win_end=_jkt(2026, 8, 1),
        )
        starts = sorted(m.start for m in meetings)
        self.assertEqual(
            starts,
            [_jkt(2026, 6, 8, 9, 0), _jkt(2026, 6, 15, 9, 0), _jkt(2026, 6, 22, 9, 0)],
        )

    def test_weekly_until_inclusive(self):
        # UNTIL is 2026-06-22 02:00Z == the 2026-06-22 09:00 Jakarta instance,
        # which RFC 5545 includes in the recurrence set.
        meetings = self.load(
            self._weekly_master("FREQ=WEEKLY;UNTIL=20260622T020000Z"),
            win_start=_jkt(2026, 6, 1),
            win_end=_jkt(2026, 8, 1),
        )
        starts = sorted(m.start for m in meetings)
        self.assertEqual(
            starts,
            [_jkt(2026, 6, 8, 9, 0), _jkt(2026, 6, 15, 9, 0), _jkt(2026, 6, 22, 9, 0)],
        )

    def test_exdate_removes_instance(self):
        meetings = self.load(
            self._weekly_master(
                "FREQ=WEEKLY",
                extra=["EXDATE;TZID=Asia/Jakarta:20260615T090000"],
            ),
            win_start=_jkt(2026, 6, 8),
            win_end=_jkt(2026, 6, 28),
        )
        starts = sorted(m.start for m in meetings)
        self.assertEqual(starts, [_jkt(2026, 6, 8, 9, 0), _jkt(2026, 6, 22, 9, 0)])

    def test_recurrence_id_override_moves_instance(self):
        body = self._weekly_master("FREQ=WEEKLY") + [
            "BEGIN:VEVENT",
            "UID:rec-1",
            "RECURRENCE-ID;TZID=Asia/Jakarta:20260615T090000",
            "DTSTART;TZID=Asia/Jakarta:20260615T140000",
            "DTEND;TZID=Asia/Jakarta:20260615T143000",
            "SUMMARY:Moved sync",
            "END:VEVENT",
        ]
        meetings = self.load(body, win_start=_jkt(2026, 6, 8), win_end=_jkt(2026, 6, 28))
        self.assertEqual(len(meetings), 3)
        by_start = {m.start: m for m in meetings}
        self.assertIn(_jkt(2026, 6, 8, 9, 0), by_start)
        self.assertIn(_jkt(2026, 6, 22, 9, 0), by_start)
        self.assertNotIn(_jkt(2026, 6, 15, 9, 0), by_start)  # original slot gone
        moved = by_start[_jkt(2026, 6, 15, 14, 0)]
        self.assertEqual(moved.title, "Moved sync")
        self.assertEqual(moved.end, _jkt(2026, 6, 15, 14, 30))


class TestAttendeeFiltering(IcsTestCase):
    def test_declined_and_resource_attendees_excluded(self):
        body = [
            "BEGIN:VEVENT",
            "UID:att-1",
            "DTSTART;TZID=Asia/Jakarta:20260608T090000",
            "DTEND;TZID=Asia/Jakarta:20260608T100000",
            "SUMMARY:Filtered attendees",
            "ATTENDEE;CN=Keeper;PARTSTAT=ACCEPTED:mailto:keeper@co.com",
            "ATTENDEE;CN=Decliner;PARTSTAT=DECLINED:mailto:decliner@co.com",
            "ATTENDEE;CN=Room 1;CUTYPE=RESOURCE:mailto:room1@co.com",
            "END:VEVENT",
        ]
        meetings = self.load(body)
        self.assertEqual(len(meetings), 1)
        self.assertEqual(meetings[0].attendees, ["keeper@co.com"])


if __name__ == "__main__":
    unittest.main()
