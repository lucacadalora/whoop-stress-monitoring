"""WHOOP heart-rate adapter — two paths.

Per-minute HR (what this whole tool needs, and the "reverse engineered"
part of the tweet) is NOT in WHOOP's official developer API — that one
only returns per-cycle / per-workout aggregates (average_heart_rate,
max_heart_rate). The continuous stream the WHOOP app itself shows comes
from an internal endpoint:

    GET https://api.prod.whoop.com/metrics-service/v1/metrics/user/{id}
        ?name=heart_rate&start=<ISO>&end=<ISO>&step=60&apiVersion=7
    -> {"name":"heart_rate","values":[{"time":<unix_ms>,"data":<bpm>}, ...]}

`step` is one of 6 / 60 / 600 seconds. This adapter uses step=60 and
fetches one day per request.

Config (config.json -> providers.whoop):
  client_id / client_secret / redirect_uri   official OAuth (aggregates,
                                              ToS-compliant; optional)
  email / password                            unofficial login for the
                                              per-minute HR stream
  mode: "unofficial" (default) | "official"

Setup for per-minute HR:
  1. python3 -m whoops init
  2. put your WHOOP email + password in providers.whoop
  3. python3 -m whoops sync --provider whoop --from 2026-06-01 --to 2026-06-10
     (logs in on first use, caches the token, refreshes automatically)

The official path (python3 -m whoops auth whoop) is wired for
completeness — register an app at https://developer-dashboard.whoop.com
— but remember it cannot supply per-minute HR.

ToS note: the internal API is unsupported and using it is against
WHOOP's terms; endpoints can change without notice. Tokens are cached so
we never re-login per request (repeated logins can trip account
lockout). Accounts with 2FA need the interactive MFA prompt below.
"""

from __future__ import annotations

import json
import time
import urllib.parse
from datetime import date, datetime, timezone

from .. import oauth
from ..config import load_tokens, save_tokens
from .base import HRProvider, bucket_minutes

HOST = "https://api.prod.whoop.com"

# official OAuth
AUTHORIZE_URL = f"{HOST}/oauth/oauth2/auth"
TOKEN_URL = f"{HOST}/oauth/oauth2/token"
SCOPES = [
    "offline", "read:profile", "read:body_measurement",
    "read:cycles", "read:recovery", "read:sleep", "read:workout",
]

# unofficial
SIGNIN_URL = f"{HOST}/auth-service/v2/whoop/sign-in"
USER_URL = f"{HOST}/auth-service/v2/user"
METRICS_URL = f"{HOST}/metrics-service/v1/metrics/user/{{uid}}"

VALID_STEPS = (6, 60, 600)


class WhoopProvider(HRProvider):
    name = "whoop"

    # -- official OAuth (aggregates only; optional) --------------------

    def auth(self) -> None:
        if not self.pcfg.get("client_id"):
            raise SystemExit(
                "providers.whoop.client_id missing — register an app at "
                "https://developer-dashboard.whoop.com (redirect "
                f"{self.pcfg.get('redirect_uri', 'http://localhost:8765/callback')}). "
                "NOTE: the official API has no per-minute HR; for the HR stream "
                "just set providers.whoop.email/password and run 'sync' — no "
                "'auth' step needed."
            )
        tok = oauth.authorize_code_flow(
            AUTHORIZE_URL,
            TOKEN_URL,
            client_id=self.pcfg["client_id"],
            client_secret=self.pcfg.get("client_secret", ""),
            redirect_uri=self.pcfg.get("redirect_uri", "http://localhost:8765/callback"),
            scopes=SCOPES,
        )
        tokens = load_tokens()
        tok["obtained_at"] = int(time.time())
        tokens["whoop_official"] = tok
        save_tokens(tokens)
        print("whoop: official OAuth token saved (aggregates only — HR uses the "
              "unofficial login during 'sync').")

    # -- unofficial per-minute HR --------------------------------------

    def _session_token(self) -> tuple[str, int]:
        """Return (access_token, user_id), logging in / refreshing as needed."""
        tokens = load_tokens()
        sess = tokens.get("whoop")
        if sess and int(time.time()) - sess.get("obtained_at", 0) < 50 * 60:
            return sess["access_token"], sess["user_id"]
        if sess and sess.get("refresh_token"):
            try:
                return self._refresh(sess, tokens)
            except oauth.OAuthError as e:
                # only fall back to a full re-login on a genuine auth failure;
                # a network/5xx error should surface, not trigger a password
                # login (which risks account lockout)
                if not _is_auth_error(e):
                    raise SystemExit(f"whoop token refresh failed (transient?): {e}")
        return self._login(tokens)

    def _login(self, tokens: dict) -> tuple[str, int]:
        email = self.pcfg.get("email")
        password = self.pcfg.get("password")
        if not email or not password:
            raise SystemExit(
                "providers.whoop.email/password missing in config.json — needed "
                "for the per-minute HR stream (the official API can't provide it)."
            )
        try:
            resp = oauth.http_json(
                SIGNIN_URL,
                method="POST",
                headers={"Content-Type": "application/json"},
                data=json.dumps({"username": email, "password": password}).encode(),
            )
        except oauth.OAuthError as e:
            raise SystemExit(
                f"whoop login failed: {e}\nIf your account has 2FA enabled, the "
                "simple sign-in won't work — see the Cognito v3 notes in "
                "whoops/providers/whoop.py."
            ) from e

        access = resp.get("access_token")
        if not access:
            raise SystemExit(f"whoop login: no access_token in response: {resp}")
        user = oauth.http_json(USER_URL, headers={"Authorization": f"Bearer {access}"})
        uid = (user.get("user") or {}).get("id")
        if uid is None:
            raise SystemExit(f"whoop: could not read user id: {user}")
        tokens["whoop"] = {
            "access_token": access,
            "refresh_token": resp.get("refresh_token", ""),
            "user_id": int(uid),
            "obtained_at": int(time.time()),
        }
        save_tokens(tokens)
        print(f"whoop: logged in as user {uid} (token cached).")
        return access, int(uid)

    def _refresh(self, sess: dict, tokens: dict) -> tuple[str, int]:
        resp = oauth.http_json(
            f"{HOST}/auth-service/v2/token",
            method="POST",
            headers={"Content-Type": "application/json"},
            data=json.dumps({"refresh_token": sess["refresh_token"]}).encode(),
        )
        access = resp.get("access_token")
        if not access:
            raise oauth.OAuthError("no access_token on refresh")
        sess["access_token"] = access
        if resp.get("refresh_token"):
            sess["refresh_token"] = resp["refresh_token"]
        sess["obtained_at"] = int(time.time())
        tokens["whoop"] = sess
        save_tokens(tokens)
        return access, sess["user_id"]

    def fetch_day(self, day: date) -> list[tuple[int, float]]:
        if self.pcfg.get("mode") == "official":
            raise SystemExit(
                "providers.whoop.mode is 'official', which has no per-minute HR. "
                "Set mode to 'unofficial' (or remove it) and provide email/password."
            )
        access, uid = self._session_token()
        start, end = self.day_bounds(day)
        params = {
            "name": "heart_rate",
            "start": _iso_ms(start.astimezone(timezone.utc)),
            "end": _iso_ms(end.astimezone(timezone.utc)),
            "step": 60,
            "apiVersion": 7,
            "order": "t",
        }
        url = METRICS_URL.format(uid=uid) + "?" + urllib.parse.urlencode(params)
        try:
            resp = oauth.http_json(url, headers={"Authorization": f"Bearer {access}"})
        except oauth.OAuthError as e:
            if _is_auth_error(e):
                # token went stale early — re-login once and retry
                tokens = load_tokens()
                tokens.pop("whoop", None)
                save_tokens(tokens)
                access, uid = self._session_token()
                resp = oauth.http_json(
                    url, headers={"Authorization": f"Bearer {access}"}
                )
            else:
                raise  # network / 5xx — don't burn a fresh login

        samples = [
            (v["time"] / 1000.0, float(v["data"]))
            for v in resp.get("values", [])
            if v.get("data") is not None
        ]
        return bucket_minutes(samples)


def _iso_ms(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _is_auth_error(e: Exception) -> bool:
    msg = str(e)
    return "401" in msg or "403" in msg or "invalid_token" in msg
