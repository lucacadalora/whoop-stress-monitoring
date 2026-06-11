"""Offline tests for the WHOOP adapter — the network layer (oauth.http_json)
is mocked, so we exercise login caching, the metrics response parsing, and
the day-bounds query construction without hitting WHOOP."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

import whoops.config as config
from whoops.providers.whoop import WhoopProvider, _iso_ms


class TestWhoopAdapter(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tokens_path = Path(self.tmp.name) / ".tokens.json"
        self._patch = mock.patch.object(config, "TOKENS_PATH", self.tokens_path)
        self._patch.start()
        self.cfg = {
            "timezone": "Asia/Jakarta",
            "providers": {"whoop": {"email": "me@x.com", "password": "pw", "mode": "unofficial"}},
        }

    def tearDown(self):
        self._patch.stop()
        self.tmp.cleanup()

    def test_login_then_fetch_day(self):
        calls = []

        def fake_http(url, method="GET", headers=None, data=None, form=None):
            calls.append(url)
            if url.endswith("/auth-service/v2/whoop/sign-in"):
                body = json.loads(data)
                self.assertEqual(body["username"], "me@x.com")
                return {"access_token": "AT", "refresh_token": "RT"}
            if url.endswith("/auth-service/v2/user"):
                self.assertEqual(headers["Authorization"], "Bearer AT")
                return {"user": {"id": 4242}}
            if "/metrics-service/v1/metrics/user/4242" in url:
                self.assertIn("name=heart_rate", url)
                self.assertIn("step=60", url)
                self.assertIn("apiVersion=7", url)
                return {
                    "name": "heart_rate",
                    "values": [
                        {"time": 1_765_000_000_000, "data": 61},
                        {"time": 1_765_000_060_000, "data": 63},
                        {"time": 1_765_000_120_000, "data": None},  # dropped
                    ],
                }
            raise AssertionError(f"unexpected url {url}")

        with mock.patch("whoops.providers.whoop.oauth.http_json", side_effect=fake_http):
            prov = WhoopProvider(self.cfg)
            samples = prov.fetch_day(date(2026, 6, 10))

        self.assertEqual([s[1] for s in samples], [61.0, 63.0])
        # token cached: a second fetch must NOT log in again
        with mock.patch(
            "whoops.providers.whoop.oauth.http_json", side_effect=fake_http
        ):
            prov.fetch_day(date(2026, 6, 11))
        signins = [c for c in calls if c.endswith("sign-in")]
        self.assertEqual(len(signins), 1, "should reuse cached token, not re-login")

    def test_official_mode_refuses_hr(self):
        cfg = {"timezone": "UTC", "providers": {"whoop": {"mode": "official"}}}
        prov = WhoopProvider(cfg)
        with self.assertRaises(SystemExit):
            prov.fetch_day(date(2026, 6, 10))

    def test_missing_credentials(self):
        cfg = {"timezone": "UTC", "providers": {"whoop": {"mode": "unofficial"}}}
        prov = WhoopProvider(cfg)
        with self.assertRaises(SystemExit):
            prov.fetch_day(date(2026, 6, 10))

    def test_iso_ms_format(self):
        from datetime import datetime, timezone

        s = _iso_ms(datetime(2026, 6, 10, 1, 2, 3, tzinfo=timezone.utc))
        self.assertEqual(s, "2026-06-10T01:02:03.000Z")


if __name__ == "__main__":
    unittest.main()
