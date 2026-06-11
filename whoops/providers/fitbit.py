"""Fitbit Web API (legacy) — per-minute intraday heart rate.

!! SUNSET: Google turns the legacy Fitbit Web API down in September 2026.
   This adapter works until then; after that use provider "google"
   (Google Health API), which reads the same Fitbit/Pixel Watch data.

Setup:
  1. Your Fitbit account must be migrated to Google sign-in (mandatory
     since 2026-05-19).
  2. Register an app at https://dev.fitbit.com/apps — OAuth 2.0
     Application Type MUST be "Personal" (that's what grants intraday
     access to your own data without an approval form). Callback URL:
     register exactly what you put in config.json
     (providers.fitbit.redirect_uri, default http://localhost:8765/callback;
     if the form insists on https, register https://localhost:8765/callback
     and paste the redirect URL back into the prompt during auth).
  3. Put client_id (and client_secret if shown) into config.json.
  4. python3 -m whoops auth fitbit
  5. python3 -m whoops sync --provider fitbit --from ... --to ...

Notes: access tokens last 8h; refresh tokens are SINGLE-USE and rotate on
every refresh, so we persist the new pair immediately. Intraday requests
are capped at 24h windows; rate limit ~150 req/hour.
"""

from __future__ import annotations

import time
import urllib.parse
from datetime import date, datetime

from .. import oauth
from ..config import load_tokens, save_tokens, tzinfo
from .base import HRProvider

AUTHORIZE_URL = "https://www.fitbit.com/oauth2/authorize"
TOKEN_URL = "https://api.fitbit.com/oauth2/token"
INTRADAY_URL = (
    "https://api.fitbit.com/1/user/-/activities/heart/date/{date}/1d/1min.json"
)
SCOPES = ["heartrate"]


class FitbitProvider(HRProvider):
    name = "fitbit"

    def auth(self) -> None:
        if not self.pcfg.get("client_id"):
            raise SystemExit(
                "providers.fitbit.client_id missing in config.json — register a "
                "'Personal' app at https://dev.fitbit.com/apps first "
                "(see whoops/providers/fitbit.py docstring)."
            )
        tok = oauth.authorize_code_flow(
            AUTHORIZE_URL,
            TOKEN_URL,
            client_id=self.pcfg["client_id"],
            client_secret=self.pcfg.get("client_secret", ""),
            redirect_uri=self.pcfg.get("redirect_uri", "http://localhost:8765/callback"),
            scopes=SCOPES,
            use_pkce=True,
            use_basic_auth=bool(self.pcfg.get("client_secret")),
        )
        self._store(tok)
        print(f"fitbit: authorized user {tok.get('user_id', '?')} — tokens saved.")

    def _store(self, tok: dict) -> None:
        tokens = load_tokens()
        tok["obtained_at"] = int(time.time())
        tokens["fitbit"] = tok
        save_tokens(tokens)

    def _access_token(self) -> str:
        tokens = load_tokens()
        tok = tokens.get("fitbit")
        if not tok:
            raise SystemExit("not authorized — run: python3 -m whoops auth fitbit")
        # refresh if older than 7h (tokens last 8h)
        if int(time.time()) - tok.get("obtained_at", 0) > 7 * 3600:
            fresh = oauth.refresh_token(
                TOKEN_URL,
                self.pcfg["client_id"],
                tok["refresh_token"],
                self.pcfg.get("client_secret", ""),
                use_basic_auth=bool(self.pcfg.get("client_secret")),
            )
            # refresh tokens are single-use: persist the new pair NOW
            self._store(fresh)
            return fresh["access_token"]
        return tok["access_token"]

    def fetch_day(self, day: date) -> list[tuple[int, float]]:
        access = self._access_token()
        url = INTRADAY_URL.format(date=day.isoformat())
        try:
            resp = oauth.http_json(url, headers={"Authorization": f"Bearer {access}"})
        except oauth.OAuthError as e:
            if "expired_token" in str(e) or "401" in str(e):
                # force refresh once and retry
                tokens = load_tokens()
                tok = tokens.get("fitbit", {})
                fresh = oauth.refresh_token(
                    TOKEN_URL,
                    self.pcfg["client_id"],
                    tok.get("refresh_token", ""),
                    self.pcfg.get("client_secret", ""),
                    use_basic_auth=bool(self.pcfg.get("client_secret")),
                )
                self._store(fresh)
                resp = oauth.http_json(
                    url, headers={"Authorization": f"Bearer {fresh['access_token']}"}
                )
            else:
                raise

        dataset = (
            resp.get("activities-heart-intraday", {}).get("dataset", [])
        )
        # intraday times are wall-clock in the Fitbit account's timezone;
        # we anchor them to the configured timezone — keep both in sync.
        tz = tzinfo(self.cfg)
        out: list[tuple[int, float]] = []
        for entry in dataset:
            hh, mm, ss = map(int, entry["time"].split(":"))
            dt = datetime(day.year, day.month, day.day, hh, mm, ss, tzinfo=tz)
            out.append((int(dt.timestamp() // 60), float(entry["value"])))
        # collapse any sub-minute duplicates by averaging
        from .base import bucket_minutes

        return bucket_minutes([(m * 60, b) for m, b in out])
