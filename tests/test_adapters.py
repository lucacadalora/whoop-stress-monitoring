"""Tests for the file-import provider adapters (Garmin FIT/JSON/TCX,
Apple Health export.xml / Health Auto Export, Google Takeout)."""

from __future__ import annotations

import io
import json
import struct
import tempfile
import unittest
from pathlib import Path

from whoops.providers.apple_health import (
    _parse_auto_export_json,
    _parse_export_xml,
)
from whoops.providers.garmin import (
    FIT_EPOCH_OFFSET,
    _parse_daily_hr_json,
    _parse_tcx,
    parse_fit,
)
from whoops.providers.google_health import _parse_takeout_dt


def build_fit(records: bytes) -> bytes:
    header = bytes([12, 0x10]) + struct.pack("<H", 2100)
    header += struct.pack("<I", len(records)) + b".FIT"
    return header + records + b"\x00\x00"  # CRC unchecked by parser


class TestFitParser(unittest.TestCase):
    def test_record_messages(self):
        ts = 1_000_000_000  # FIT seconds
        recs = b""
        # definition: local 0, global 20 (record), fields 253(u32) + 3(u8 hr)
        recs += bytes([0x40, 0, 0]) + struct.pack("<H", 20) + bytes([2])
        recs += bytes([253, 4, 0x86]) + bytes([3, 1, 0x02])
        for i, hr in enumerate([62, 64, 66]):
            recs += bytes([0x00]) + struct.pack("<I", ts + i * 60) + bytes([hr])
        samples = parse_fit(build_fit(recs))
        self.assertEqual(len(samples), 3)
        self.assertEqual(samples[0], (ts + FIT_EPOCH_OFFSET, 62.0))
        self.assertEqual(samples[2], (ts + 120 + FIT_EPOCH_OFFSET, 66.0))

    def test_monitoring_with_timestamp16(self):
        ts = 1_000_000_000
        recs = b""
        # local 0: monitoring with full timestamp + hr
        recs += bytes([0x40, 0, 0]) + struct.pack("<H", 55) + bytes([2])
        recs += bytes([253, 4, 0x86]) + bytes([27, 1, 0x02])
        recs += bytes([0x00]) + struct.pack("<I", ts) + bytes([58])
        # local 1: monitoring with timestamp_16 + hr (rolls from last full ts)
        recs += bytes([0x41, 0, 0]) + struct.pack("<H", 55) + bytes([2])
        recs += bytes([26, 2, 0x84]) + bytes([27, 1, 0x02])
        t16 = (ts + 120) & 0xFFFF
        recs += bytes([0x01]) + struct.pack("<H", t16) + bytes([61])
        samples = parse_fit(build_fit(recs))
        self.assertEqual(samples[0], (ts + FIT_EPOCH_OFFSET, 58.0))
        self.assertEqual(samples[1], (ts + 120 + FIT_EPOCH_OFFSET, 61.0))

    def test_invalid_hr_skipped_and_unknown_fields_ignored(self):
        ts = 1_000_000_000
        recs = b""
        # definition with an extra unknown field (4 = cadence, u8)
        recs += bytes([0x40, 0, 0]) + struct.pack("<H", 20) + bytes([3])
        recs += bytes([253, 4, 0x86]) + bytes([3, 1, 0x02]) + bytes([4, 1, 0x02])
        recs += bytes([0x00]) + struct.pack("<I", ts) + bytes([0xFF, 90])  # invalid HR
        recs += bytes([0x00]) + struct.pack("<I", ts + 60) + bytes([70, 90])
        samples = parse_fit(build_fit(recs))
        self.assertEqual(samples, [(ts + 60 + FIT_EPOCH_OFFSET, 70.0)])

    def test_developer_fields_skipped(self):
        ts = 1_000_000_000
        recs = b""
        # definition with dev-field flag (0x60): 1 dev field of 4 bytes
        recs += bytes([0x60, 0, 0]) + struct.pack("<H", 20) + bytes([2])
        recs += bytes([253, 4, 0x86]) + bytes([3, 1, 0x02])
        recs += bytes([1]) + bytes([0, 4, 0])  # n_dev=1: field 0, size 4, idx 0
        recs += bytes([0x00]) + struct.pack("<I", ts) + bytes([72]) + b"\xde\xad\xbe\xef"
        recs += bytes([0x00]) + struct.pack("<I", ts + 60) + bytes([74]) + b"\x00\x00\x00\x00"
        samples = parse_fit(build_fit(recs))
        self.assertEqual([s[1] for s in samples], [72.0, 74.0])

    def test_not_a_fit_file(self):
        self.assertEqual(parse_fit(b"this is not fit data at all"), [])


class TestGarminJsonTcx(unittest.TestCase):
    def test_daily_hr_json(self):
        doc = {
            "calendarDate": "2026-06-10",
            "heartRateValues": [[1765000000000, 64], [1765000120000, None], [1765000240000, 70]],
        }
        samples = _parse_daily_hr_json(json.dumps(doc).encode())
        self.assertEqual(samples, [(1765000000.0, 64.0), (1765000240.0, 70.0)])

    def test_tcx(self):
        tcx = """<?xml version="1.0"?>
<TrainingCenterDatabase xmlns="http://www.garmin.com/xmlschemas/TrainingCenterDatabase/v2">
 <Activities><Activity Sport="Running"><Lap><Track>
  <Trackpoint><Time>2026-06-10T07:00:00Z</Time>
   <HeartRateBpm><Value>120</Value></HeartRateBpm></Trackpoint>
  <Trackpoint><Time>2026-06-10T07:00:01Z</Time>
   <HeartRateBpm><Value>121</Value></HeartRateBpm></Trackpoint>
 </Track></Lap></Activity></Activities>
</TrainingCenterDatabase>"""
        samples = _parse_tcx(tcx.encode())
        self.assertEqual(len(samples), 2)
        self.assertEqual(samples[0][1], 120.0)


class TestAppleHealth(unittest.TestCase):
    def test_export_xml_with_broken_doctype(self):
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            "<!DOCTYPE HealthData [ <!ATTLIST totally broken dtd here ]>\n"
            "<HealthData>\n"
            ' <Record type="HKQuantityTypeIdentifierHeartRate" unit="count/min"'
            ' value="72" startDate="2026-06-10 14:03:22 +0700"'
            ' endDate="2026-06-10 14:03:22 +0700"/>\n'
            ' <Record type="HKQuantityTypeIdentifierStepCount" unit="count"'
            ' value="100" startDate="2026-06-10 14:03:22 +0700"'
            ' endDate="2026-06-10 14:04:22 +0700"/>\n'
            ' <Record type="HKQuantityTypeIdentifierHeartRate" unit="count/min"'
            ' value="88" startDate="2026-06-10 14:05:00 +0700"'
            ' endDate="2026-06-10 14:05:00 +0700">'
            '  <MetadataEntry key="HKMetadataKeyHeartRateMotionContext" value="2"/>'
            " </Record>\n"
            "</HealthData>\n"
        )
        samples = _parse_export_xml(io.BytesIO(xml.encode()))
        self.assertEqual(len(samples), 2)
        self.assertEqual(samples[0][1], 72.0)
        self.assertEqual(samples[1][1], 88.0)

    def test_health_auto_export_json_case_insensitive(self):
        doc = {
            "data": {
                "metrics": [
                    {
                        "name": "heart_rate",
                        "units": "bpm",
                        "data": [
                            {"date": "2026-06-10 14:03:00 +0700", "Min": 58, "Avg": 63, "Max": 71},
                            {"date": "2026-06-10T14:04:00+07:00", "avg": 65.5},
                        ],
                    },
                    {"name": "step_count", "data": [{"date": "2026-06-10 14:03:00 +0700", "qty": 12}]},
                ]
            }
        }
        samples = _parse_auto_export_json(json.dumps(doc))
        self.assertEqual([s[1] for s in samples], [63.0, 65.5])


class TestTakeout(unittest.TestCase):
    def test_takeout_datetime_formats(self):
        from zoneinfo import ZoneInfo

        tz = ZoneInfo("Asia/Jakarta")
        d1 = _parse_takeout_dt("06/01/26 14:03:05", tz)
        self.assertEqual((d1.year, d1.month, d1.day, d1.hour), (2026, 6, 1, 14))
        d2 = _parse_takeout_dt("2026-06-01T14:03:05", tz)
        self.assertEqual(d2.tzinfo, tz)
        self.assertIsNone(_parse_takeout_dt("garbage", tz))


if __name__ == "__main__":
    unittest.main()
