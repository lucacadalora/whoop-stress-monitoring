"""Shared OAuth2 helpers (stdlib only): authorization-code flow with a
local loopback server, PKCE, refresh, and a small JSON HTTP client.

Works headless too: if no browser can reach the loopback redirect, the
user can paste the full redirect URL back into the prompt.
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import json
import secrets
import threading
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_TIMEOUT = 30


class OAuthError(RuntimeError):
    pass


def http_json(
    url: str,
    method: str = "GET",
    headers: dict | None = None,
    data: bytes | None = None,
    form: dict | None = None,
) -> dict:
    headers = dict(headers or {})
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
        if method == "GET":
            method = "POST"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=DEFAULT_TIMEOUT) as resp:
            body = resp.read().decode()
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:500]
        raise OAuthError(f"HTTP {e.code} from {url}: {detail}") from e
    if not body:
        return {}
    return json.loads(body)


def basic_auth_header(client_id: str, client_secret: str) -> str:
    raw = f"{client_id}:{client_secret}".encode()
    return "Basic " + base64.b64encode(raw).decode()


def make_pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)[:128]
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .decode()
        .rstrip("=")
    )
    return verifier, challenge


class _CodeCatcher(http.server.BaseHTTPRequestHandler):
    code: str | None = None
    state: str | None = None
    error: str | None = None

    def do_GET(self):  # noqa: N802
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        type(self).code = (q.get("code") or [None])[0]
        type(self).state = (q.get("state") or [None])[0]
        type(self).error = (q.get("error") or [None])[0]
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(
            b"<html><body><h2>whoops: authorization received."
            b" You can close this tab.</h2></body></html>"
        )

    def log_message(self, *args):  # silence
        pass


def authorize_code_flow(
    authorize_url: str,
    token_url: str,
    client_id: str,
    redirect_uri: str,
    scopes: list[str],
    client_secret: str = "",
    use_pkce: bool = False,
    use_basic_auth: bool = False,
    extra_authorize: dict | None = None,
    extra_token: dict | None = None,
    scope_separator: str = " ",
) -> dict:
    """Run the full authorization-code dance, return the token response."""
    state = secrets.token_urlsafe(16)
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": scope_separator.join(scopes),
        "state": state,
    }
    verifier = ""
    if use_pkce:
        verifier, challenge = make_pkce()
        params["code_challenge"] = challenge
        params["code_challenge_method"] = "S256"
    params.update(extra_authorize or {})
    url = authorize_url + "?" + urllib.parse.urlencode(params)

    parsed = urllib.parse.urlparse(redirect_uri)
    port = parsed.port or 80
    use_server = parsed.hostname in ("localhost", "127.0.0.1")

    print("\nOpen this URL in your browser and approve access:\n")
    print(f"  {url}\n")

    code: str | None = None
    if use_server:
        _CodeCatcher.code = _CodeCatcher.error = _CodeCatcher.state = None
        server = http.server.HTTPServer(("127.0.0.1", port), _CodeCatcher)
        server.timeout = 1
        print(f"Waiting for redirect on {redirect_uri} ...")
        print("(headless? paste the full redirect URL here instead and press enter)")
        t = threading.Thread(target=_serve_until_code, args=(server,), daemon=True)
        t.start()
        pasted = _input_or_wait(lambda: _CodeCatcher.code or _CodeCatcher.error)
        server.shutdown_flag = True  # type: ignore[attr-defined]
        if _CodeCatcher.error:
            raise OAuthError(f"authorization denied: {_CodeCatcher.error}")
        if _CodeCatcher.code:
            if _CodeCatcher.state != state:
                raise OAuthError("state mismatch — possible CSRF, aborting")
            code = _CodeCatcher.code
        elif pasted:
            code = _extract_code(pasted, state)
    else:
        pasted = input("Paste the full redirect URL you landed on: ").strip()
        code = _extract_code(pasted, state)

    if not code:
        raise OAuthError("no authorization code received")

    form = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "client_id": client_id,
    }
    headers = {}
    if use_basic_auth and client_secret:
        headers["Authorization"] = basic_auth_header(client_id, client_secret)
    elif client_secret:
        form["client_secret"] = client_secret
    if use_pkce:
        form["code_verifier"] = verifier
    form.update(extra_token or {})
    return http_json(token_url, form=form, headers=headers)


def _serve_until_code(server: http.server.HTTPServer) -> None:
    while not getattr(server, "shutdown_flag", False) and not (
        _CodeCatcher.code or _CodeCatcher.error
    ):
        server.handle_request()


def _input_or_wait(done, deadline_s: float = 300.0) -> str:
    """Block on stdin, but return early if the loopback caught the code.

    Stops on stdin EOF (readline() == '') so a closed/non-interactive
    stdin doesn't spin, and gives up after deadline_s so a missed
    redirect fails loudly instead of hanging forever.
    """
    import select
    import sys
    import time as _time

    start = _time.monotonic()
    while not done():
        if _time.monotonic() - start > deadline_s:
            return ""
        r, _, _ = select.select([sys.stdin], [], [], 0.5)
        if r:
            line = sys.stdin.readline()
            if line == "":  # EOF — rely solely on the loopback from here
                while not done():
                    if _time.monotonic() - start > deadline_s:
                        return ""
                    _time.sleep(0.2)
                return ""
            buf = line.strip()
            if buf:
                return buf
    return ""


def _extract_code(pasted: str, expect_state: str) -> str:
    import secrets as _secrets

    q = urllib.parse.parse_qs(urllib.parse.urlparse(pasted).query)
    if "error" in q:
        raise OAuthError(f"authorization denied: {q['error'][0]}")
    code = (q.get("code") or [""])[0]
    if code:
        got_state = (q.get("state") or [""])[0]
        # a real redirect URL carries state — require it to match
        if not got_state or not _secrets.compare_digest(got_state, expect_state):
            raise OAuthError("state mismatch — possible CSRF, aborting")
        return code
    # bare code paste (no query string at all) — allowed, but only when the
    # input clearly isn't a URL that simply lost its state
    if "?" in pasted or "://" in pasted:
        raise OAuthError("redirect URL missing code/state — re-run auth")
    return pasted if len(pasted) > 10 and "/" not in pasted else ""


def refresh_token(
    token_url: str,
    client_id: str,
    refresh_tok: str,
    client_secret: str = "",
    use_basic_auth: bool = False,
    extra: dict | None = None,
) -> dict:
    form = {
        "grant_type": "refresh_token",
        "refresh_token": refresh_tok,
        "client_id": client_id,
    }
    headers = {}
    if use_basic_auth and client_secret:
        headers["Authorization"] = basic_auth_header(client_id, client_secret)
    elif client_secret:
        form["client_secret"] = client_secret
    form.update(extra or {})
    return http_json(token_url, form=form, headers=headers)
