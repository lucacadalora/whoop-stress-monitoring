"""Tests for whoops.calendars.json_events and whoops.calendars.load_meetings."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from whoops.calendars import load_meetings
from whoops.calendars.json_events import load_json_events

TZ = ZoneInfo("Asia/Jakarta")
CFG = {"timezone": "Asia/Jakarta"}


def _jkt(*args) -> datetime:
    return datetime(*args, tzinfo=TZ)


class JsonTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def write_json(self, payload) -> Path:
        path = Path(self._tmp.name) / "calendar_events.json"
        path.write_text(json.dumps(payload))
        return path


class TestJsonListFormat(JsonTestCase):
    def test_list_format_parsed(self):
        path = self.write_json(
            [
                {
                    "title": "daily standup",
                    "start": "2026-06-08T09:30:00+07:00",
                    "end": "2026-06-08T09:45:00+07:00",
                    "attendees": ["manager@co.com", "engg_1@co.com"],
                    "organizer": "manager@co.com",
                },
                {
                    "summary": "untitled fallback uses summary",
                    "start": "2026-06-08T11:00:00+07:00",
                    "end": "2026-06-08T11:30:00+07:00",
                },
            ]
        )
        meetings = load_json_events(path, CFG)
        self.assertEqual(len(meetings), 2)
        m = meetings[0]
        self.assertEqual(m.uid, "json-0")
        self.assertEqual(m.title, "daily standup")
        self.assertEqual(m.start, _jkt(2026, 6, 8, 9, 30))
        self.assertEqual(m.end, _jkt(2026, 6, 8, 9, 45))
        self.assertEqual(m.attendees, ["manager@co.com", "engg_1@co.com"])
        self.assertEqual(m.organizer, "manager@co.com")
        self.assertEqual(meetings[1].title, "untitled fallback uses summary")
        self.assertEqual(meetings[1].attendees, [])

    def test_naive_datetimes_get_config_timezone(self):
        path = self.write_json(
            [
                {
                    "title": "naive",
                    "start": "2026-06-08T09:00:00",
                    "end": "2026-06-08T10:00:00",
                }
            ]
        )
        m = load_json_events(path, CFG)[0]
        self.assertIsNotNone(m.start.tzinfo)
        self.assertEqual(m.start.utcoffset().total_seconds(), 7 * 3600)
        self.assertEqual(m.start, _jkt(2026, 6, 8, 9, 0))
        self.assertEqual(m.end, _jkt(2026, 6, 8, 10, 0))

    def test_event_missing_times_skipped(self):
        path = self.write_json(
            [
                {"title": "no end", "start": "2026-06-08T09:00:00"},
                {"title": "no start", "end": "2026-06-08T10:00:00"},
            ]
        )
        self.assertEqual(load_json_events(path, CFG), [])


class TestGcalItemsFormat(JsonTestCase):
    def test_items_dump_parsed_with_filters(self):
        path = self.write_json(
            {
                "items": [
                    {
                        "id": "evt-1",
                        "summary": "design review",
                        "status": "confirmed",
                        "start": {"dateTime": "2026-06-08T13:00:00+07:00"},
                        "end": {"dateTime": "2026-06-08T14:00:00+07:00"},
                        "organizer": {"email": "org@co.com"},
                        "attendees": [
                            {"email": "a@co.com", "responseStatus": "accepted"},
                            {"email": "declined@co.com", "responseStatus": "declined"},
                            {"email": "room@co.com", "resource": True},
                        ],
                    },
                    {
                        "id": "evt-cancelled",
                        "summary": "gone",
                        "status": "cancelled",
                        "start": {"dateTime": "2026-06-08T15:00:00+07:00"},
                        "end": {"dateTime": "2026-06-08T16:00:00+07:00"},
                    },
                    {
                        "id": "evt-allday",
                        "summary": "holiday",
                        "status": "confirmed",
                        "start": {"date": "2026-06-10"},
                        "end": {"date": "2026-06-11"},
                    },
                ]
            }
        )
        meetings = load_json_events(path, CFG)
        self.assertEqual(len(meetings), 1)
        m = meetings[0]
        self.assertEqual(m.uid, "evt-1")
        self.assertEqual(m.title, "design review")
        self.assertEqual(m.start, _jkt(2026, 6, 8, 13, 0))
        self.assertEqual(m.end, _jkt(2026, 6, 8, 14, 0))
        self.assertEqual(m.attendees, ["a@co.com"])
        self.assertEqual(m.organizer, "org@co.com")


class TestLoadMeetingsIdentity(JsonTestCase):
    def _cfg(self, path: Path) -> dict:
        return {
            "timezone": "Asia/Jakarta",
            "calendar": {"source": "json", "path": str(path)},
            "self": ["me@co.com"],
            "anonymize": {"bob@co.com": "manager"},
        }

    def test_identity_masking_dedup_and_window(self):
        path = self.write_json(
            [
                {
                    "title": "in window",
                    "start": "2026-06-08T09:00:00",
                    "end": "2026-06-08T10:00:00",
                    "attendees": [
                        "me@co.com",      # self -> stripped
                        "bob@co.com",     # anonymize map -> "manager"
                        "Bob@CO.com",     # case-insensitive map -> duplicate
                        "x@co.com",       # unmapped -> local part "x"
                        "x@co.com",       # exact duplicate -> deduped
                        "plainname",      # no @ -> kept as-is
                    ],
                },
                {
                    "title": "outside window",
                    "start": "2026-06-15T09:00:00",
                    "end": "2026-06-15T10:00:00",
                    "attendees": ["bob@co.com"],
                },
            ]
        )
        cfg = self._cfg(path)
        meetings = load_meetings(cfg, _jkt(2026, 6, 8), _jkt(2026, 6, 9))
        self.assertEqual(len(meetings), 1)
        m = meetings[0]
        self.assertEqual(m.title, "in window")
        self.assertEqual(m.attendees, ["manager", "x", "plainname"])

    def test_meetings_sorted_by_start(self):
        path = self.write_json(
            [
                {
                    "title": "later",
                    "start": "2026-06-08T14:00:00",
                    "end": "2026-06-08T15:00:00",
                },
                {
                    "title": "earlier",
                    "start": "2026-06-08T09:00:00",
                    "end": "2026-06-08T10:00:00",
                },
            ]
        )
        cfg = self._cfg(path)
        meetings = load_meetings(cfg, _jkt(2026, 6, 8), _jkt(2026, 6, 9))
        self.assertEqual([m.title for m in meetings], ["earlier", "later"])

    def test_partial_overlap_kept(self):
        # Window filter is overlap-based: starts before the window but ends
        # inside it -> kept.
        path = self.write_json(
            [
                {
                    "title": "overlaps start",
                    "start": "2026-06-07T23:30:00",
                    "end": "2026-06-08T00:30:00",
                }
            ]
        )
        cfg = self._cfg(path)
        meetings = load_meetings(cfg, _jkt(2026, 6, 8), _jkt(2026, 6, 9))
        self.assertEqual(len(meetings), 1)

    def test_unknown_source_raises(self):
        cfg = {"timezone": "Asia/Jakarta", "calendar": {"source": "carrier-pigeon"}}
        with self.assertRaises(ValueError):
            load_meetings(cfg, _jkt(2026, 6, 8), _jkt(2026, 6, 9))


if __name__ == "__main__":
    unittest.main()
