"""Tests for whoops.providers.base — minute bucketing and the HR cache."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

import whoops.providers.base as base

TZ = ZoneInfo("Asia/Jakarta")


class TestBucketMinutes(unittest.TestCase):
    def test_averages_sub_minute_samples_into_minute_keys(self):
        samples = [
            (120.0, 60.0),   # minute 2
            (130.0, 70.0),   # minute 2 -> avg 65
            (60.0, 50.0),    # minute 1
            (119.0, 70.0),   # minute 1 -> avg 60 (119.0 // 60 == 1)
            (180.0, 80.0),   # minute 3, single sample
        ]
        self.assertEqual(
            base.bucket_minutes(samples),
            [(1, 60.0), (2, 65.0), (3, 80.0)],
        )

    def test_drops_none_and_non_positive_bpm(self):
        samples = [
            (60.0, None),
            (61.0, 0.0),
            (62.0, -10.0),
            (63.0, 55.0),
        ]
        self.assertEqual(base.bucket_minutes(samples), [(1, 55.0)])

    def test_empty_input(self):
        self.assertEqual(base.bucket_minutes([]), [])

    def test_output_sorted_even_if_input_unsorted(self):
        samples = [(600.0, 90.0), (0.0, 50.0), (300.0, 70.0)]
        minutes = [m for m, _ in base.bucket_minutes(samples)]
        self.assertEqual(minutes, sorted(minutes))


class TestHrCache(unittest.TestCase):
    """save_day / load_range round-trips against a temp HR_CACHE_DIR.

    base.py does `from ..config import HR_CACHE_DIR`, so cache_path /
    save_day / load_range all read the module-level name in
    whoops.providers.base — that is what must be patched.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.cache_dir = Path(self._tmp.name) / "hr_cache"
        for target in ("whoops.providers.base.HR_CACHE_DIR", "whoops.config.HR_CACHE_DIR"):
            patcher = mock.patch(target, self.cache_dir)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_save_day_writes_expected_layout(self):
        path = base.save_day("whoop", "2026-06-08", [(100, 61.234), (101, 62.0)])
        self.assertEqual(path, self.cache_dir / "whoop" / "2026-06-08.json")
        self.assertTrue(path.exists())
        data = json.loads(path.read_text())
        self.assertEqual(data["date"], "2026-06-08")
        self.assertEqual(data["provider"], "whoop")
        # bpm is rounded to 2 decimals on save
        self.assertEqual(data["samples"], [[100, 61.23], [101, 62.0]])

    def test_round_trip_single_provider(self):
        base.save_day("whoop", "2026-06-08", [(100, 61.234), (101, 62.0)])
        base.save_day("whoop", "2026-06-09", [(1540, 70.5)])
        base.save_day("whoop", "2026-06-20", [(99999, 99.0)])  # outside range

        hr = base.load_range("whoop", date(2026, 6, 8), date(2026, 6, 9), TZ)
        self.assertEqual(hr, {100: 61.23, 101: 62.0, 1540: 70.5})

    def test_load_range_missing_cache_dir_returns_empty(self):
        self.assertEqual(
            base.load_range("whoop", date(2026, 6, 8), date(2026, 6, 9), TZ), {}
        )

    def test_load_range_merges_all_providers_when_none(self):
        base.save_day("fitbit", "2026-06-08", [(100, 50.0), (102, 52.0)])
        base.save_day("whoop", "2026-06-08", [(100, 55.0), (103, 56.0)])

        hr = base.load_range(None, date(2026, 6, 8), date(2026, 6, 8), TZ)
        # Directories are visited in sorted order (fitbit, whoop); the
        # overlapping minute 100 takes the last write — whoop's value.
        self.assertEqual(hr, {100: 55.0, 102: 52.0, 103: 56.0})

    def test_load_range_scoped_to_one_provider(self):
        base.save_day("fitbit", "2026-06-08", [(100, 50.0)])
        base.save_day("whoop", "2026-06-08", [(200, 55.0)])

        hr = base.load_range("fitbit", date(2026, 6, 8), date(2026, 6, 8), TZ)
        self.assertEqual(hr, {100: 50.0})


if __name__ == "__main__":
    unittest.main()
