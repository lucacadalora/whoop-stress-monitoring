"""Google Health API (health.googleapis.com/v4) — the go-forward path for
Fitbit trackers and Pixel Watch after the legacy Fitbit Web API turndown
(September 2026). Launched March 2026.

Setup:
  1. console.cloud.google.com -> create project -> enable "Google Health API"
  2. OAuth consent screen: External; add yourself as test user; then
     PUBLISH the app ("In production", unverified is fine for <=100 users)
     — apps left in "Testing" get refresh tokens that expire every 7 days.
  3. Credentials -> OAuth client ID -> Desktop app -> put client_id/secret
     in config.json under providers.google
  4. python3 -m whoops auth google
  5. python3 -m whoops sync --provider google --from ... --to ...

Bulk backfill alternative: Google Takeout (takeout.google.com) -> Fitbit ->
heart_rate-*.json files; import with:
  python3 -m whoops import --provider google --file heart_rate-2026-06-01.json
(also accepts a directory or .zip of Takeout heart-rate JSONs)

NOTE: this API is ~3 months old and Google has not published the exact
dataPoint JSON shape for every type; the parser below handles the
documented/observed variants defensively. If a sync returns 0 samples,
re-run with WHOOPS_DEBUG=1 to dump the raw response and adjust
_extract_points() — it's one small function.
"""

from __future__ import annotations

import json
import os
import time
import urllib.parse
import zipfile
from datetime import date, datetime, timezone
from pathlib import Path

from .. import oauth
from ..config import load_tokens, save_tokens, tzinfo
from .base import HRProvider, bucket_minutes

AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPES = [
    "https://www.googleapis.com/auth/googlehealth.health_metrics_and_measurements.readonly"
]
LIST_URL = "https://health.googleapis.com/v4/users/me/dataTypes/heart-rate/dataPoints"
ROLLUP_URL = (
    "https://health.googleapis.com/v4/users/me/dataTypes/heart-rate/dataPoints:rollUp"
)


class GoogleHealthProvider(HRProvider):
    name = "google"

    def auth(self) -> None:
        if not self.pcfg.get("client_id"):
            raise SystemExit(
                "providers.google.client_id missing in config.json — create a "
                "Desktop-app OAuth client in Google Cloud Console with the "
                "Google Health API enabled (see whoops/providers/google_health.py)."
            )
        tok = oauth.authorize_code_flow(
            AUTHORIZE_URL,
            TOKEN_URL,
            client_id=self.pcfg["client_id"],
            client_secret=self.pcfg.get("client_secret", ""),
            redirect_uri=self.pcfg.get("redirect_uri", "http://localhost:8765/callback"),
            scopes=SCOPES,
            extra_authorize={"access_type": "offline", "prompt": "consent"},
        )
        tok["obtained_at"] = int(time.time())
        tokens = load_tokens()
        tokens["google"] = tok
        save_tokens(tokens)
        print("google: tokens saved.")

    def _access_token(self) -> str:
        tokens = load_tokens()
        tok = tokens.get("google")
        if not tok:
            raise SystemExit("not authorized — run: python3 -m whoops auth google")
        # only refresh when the cached access token is near expiry — not on
        # every fetch_day (which wastes quota and risks losing a rotated
        # refresh token mid-backfill)
        age = int(time.time()) - tok.get("obtained_at", 0)
        if tok.get("refresh_token") and age > tok.get("expires_in", 3600) - 300:
            fresh = oauth.refresh_token(
                TOKEN_URL,
                self.pcfg["client_id"],
                tok["refresh_token"],
                self.pcfg.get("client_secret", ""),
            )
            fresh.setdefault("refresh_token", tok["refresh_token"])
            fresh["obtained_at"] = int(time.time())
            tokens["google"] = fresh
            save_tokens(tokens)
            return fresh["access_token"]
        return tok["access_token"]

    def fetch_day(self, day: date) -> list[tuple[int, float]]:
        access = self._access_token()
        start, end = self.day_bounds(day)
        start_iso = start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        end_iso = end.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        # Preferred: server-side per-minute rollup
        try:
            resp = oauth.http_json(
                ROLLUP_URL,
                method="POST",
                headers={
                    "Authorization": f"Bearer {access}",
                    "Content-Type": "application/json",
                },
                data=json.dumps(
                    {
                        "range": {"startTime": start_iso, "endTime": end_iso},
                        "windowSize": 60,
                    }
                ).encode(),
            )
        except oauth.OAuthError:
            # fall back to raw sample list
            flt = urllib.parse.quote(
                f'startTime >= "{start_iso}" AND endTime < "{end_iso}"'
            )
            resp = oauth.http_json(
                f"{LIST_URL}?filter={flt}&pageSize=10000",
                headers={"Authorization": f"Bearer {access}"},
            )

        if os.environ.get("WHOOPS_DEBUG"):
            print(json.dumps(resp, indent=1)[:4000])

        samples = _extract_points(resp)
        return bucket_minutes(samples)

    # -- Google Takeout backfill ---------------------------------------

    def import_file(self, path: Path) -> dict[str, list[tuple[int, float]]]:
        tz = tzinfo(self.cfg)
        raw_samples: list[tuple[float, float]] = []

        def eat_json(text: str) -> None:
            data = json.loads(text)
            if not isinstance(data, list):
                return
            for entry in data:
                # Takeout Fitbit format:
                # {"dateTime": "06/01/26 14:03:05", "value": {"bpm": 64, ...}}
                dt_raw = entry.get("dateTime")
                val = entry.get("value", {})
                bpm = val.get("bpm") if isinstance(val, dict) else val
                if not dt_raw or bpm is None:
                    continue
                dt = _parse_takeout_dt(dt_raw, tz)
                if dt:
                    raw_samples.append((dt.timestamp(), float(bpm)))

        if path.is_dir():
            for f in sorted(path.rglob("heart_rate*.json")):
                eat_json(f.read_text())
        elif path.suffix == ".zip":
            with zipfile.ZipFile(path) as z:
                for n in z.namelist():
                    if "heart_rate" in n and n.endswith(".json"):
                        eat_json(z.read(n).decode())
        else:
            eat_json(path.read_text())

        return _group_by_day(bucket_minutes(raw_samples), tz)


def _parse_takeout_dt(raw: str, tz) -> datetime | None:
    for fmt in ("%m/%d/%y %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(raw, fmt).replace(tzinfo=tz)
        except ValueError:
            continue
    try:
        dt = datetime.fromisoformat(raw)
        return dt if dt.tzinfo else dt.replace(tzinfo=tz)
    except ValueError:
        return None


def _extract_points(resp: dict) -> list[tuple[float, float]]:
    """Pull (epoch_seconds, bpm) out of a Health API response, tolerating
    the shape variants seen so far (dataPoints/points/buckets; value as
    number, {bpm}, {fpVal}, or {intVal})."""
    points = (
        resp.get("dataPoints")
        or resp.get("points")
        or resp.get("buckets")
        or resp.get("data")
        or []
    )
    out: list[tuple[float, float]] = []
    for p in points:
        if not isinstance(p, dict):
            continue
        ts_raw = (
            p.get("startTime") or p.get("time") or p.get("timestamp")
            or (p.get("range") or {}).get("startTime")
        )
        val = p.get("value", p.get("avg", p.get("mean")))
        if isinstance(val, dict):
            val = val.get("bpm", val.get("fpVal", val.get("intVal", val.get("avg"))))
        if isinstance(val, list) and val:
            v0 = val[0]
            val = v0.get("fpVal", v0.get("intVal")) if isinstance(v0, dict) else v0
        if ts_raw is None or val is None:
            continue
        ts = _to_epoch(ts_raw)
        if ts is not None:
            out.append((ts, float(val)))
    return out


def _to_epoch(raw) -> float | None:
    if isinstance(raw, (int, float)):
        # epoch ms vs s heuristic
        return float(raw) / 1000.0 if raw > 1e11 else float(raw)
    if isinstance(raw, str):
        try:
            return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def _group_by_day(
    samples: list[tuple[int, float]], tz
) -> dict[str, list[tuple[int, float]]]:
    days: dict[str, list[tuple[int, float]]] = {}
    for m, b in samples:
        iso = datetime.fromtimestamp(m * 60, tz=timezone.utc).astimezone(tz).date().isoformat()
        days.setdefault(iso, []).append((m, b))
    return days
