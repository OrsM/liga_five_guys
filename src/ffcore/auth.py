
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

__all__ = ["TokenStore", "authorize_url", "TENANT",
           "CLIENT_ID", "SIGNIN_POLICY", "REDIRECT_URI", "API_BASE"]

TENANT = ("https://login.laliga.es/laligadspprob2c.onmicrosoft.com"
          "/oauth2/v2.0")
CLIENT_ID = "af88bcff-1157-40a0-b579-030728aacf0b"
SIGNIN_POLICY = "B2C_1A_5ULAIP_PARAMETRIZED_SIGNIN"
REDIRECT_URI = "https://jwt.ms"

API_BASE = "https://fantasy-api.llt-services.com/api"

# How a token request is sent: (url, form) to the parsed JSON reply.
Post = Callable[[str, dict[str, str]], dict[str, Any]]

TOKEN_PATH = Path(
    os.environ.get("LFG_TOKEN",
                   Path.home() / ".config" / "liga_five_guys" / "token.json"))

SKEW = 300


class TokenStore:

    def __init__(self, path: Path = TOKEN_PATH):
        self.path = Path(path)

    def load(self) -> dict[str, Any]:
        if not self.path.exists():
            raise FileNotFoundError(
                f"no token at {self.path}. Run `python -m ffcore.auth "
                f"--login` and follow it — it needs a browser once.")
        with open(self.path) as fh:
            return json.load(fh)

    def save(self, tokens: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(self.path.parent, 0o700)
        fd, name = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
        tmp = Path(name)
        try:
            with os.fdopen(fd, "w") as fh:
                json.dump(tokens, fh, indent=1)
                fh.flush()
                os.fsync(fh.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        os.replace(tmp, self.path)

    def refresh(self, post: Post | None = None) -> dict[str, Any]:
        cur = self.load()
        rt = cur.get("refresh_token")
        if not rt:
            raise RuntimeError(
                f"{self.path} has no refresh_token — re-login required.")
        form = {
            "grant_type": "refresh_token",
            "client_id": CLIENT_ID,
            "refresh_token": rt,
            "scope": f"openid {CLIENT_ID} offline_access",
        }
        res = (post or _post)(f"{TENANT}/token?p={SIGNIN_POLICY}", form)
        if not res.get("refresh_token"):
            raise RuntimeError(
                "refresh response carried no refresh_token; keeping the old "
                "one. If this repeats, re-login.")
        res["obtained_at"] = int(time.time())
        self.save(res)
        return res

    def bearer(self, post: Post | None = None) -> str:
        """The access token. Once half its life is gone it is renewed, which renews the login too; while that fails it serves to its end."""
        cur, now = self.load(), time.time()
        tok, (half, end) = cur.get("access_token"), _life(cur)
        if tok and now < half:
            return tok
        try:
            fresh = self.refresh(post=post)
        except Exception as e:
            if not tok or now >= end:
                raise
            print(f"  warn: league login not renewed ({e})", file=sys.stderr)
            return tok
        return fresh.get("access_token") or fresh["id_token"]

    def ends(self, now: float) -> float | None:
        """When the login stops working, if it has gone unrenewed for an hour (tools/lfg-list tries every five minutes); None while all is well."""
        half, end = _life(self.load())
        return end if now > half + 3600 else None

    def expiry_days(self) -> float | None:
        try:
            cur = self.load()
        except FileNotFoundError:
            return None
        got = int(cur.get("obtained_at") or 0)
        life = int(cur.get("refresh_token_expires_in") or 0)
        if not got or not life:
            return None
        return (got + life - time.time()) / 86400.0


def _life(tokens: dict[str, Any]) -> tuple[float, float]:
    """When half the access token's life is gone, and when it ends (SKEW early)."""
    got, ttl = int(tokens.get("obtained_at") or 0), int(tokens.get("expires_in") or 0)
    return got + ttl / 2, got + ttl - SKEW


def _post(url: str, form: dict[str, str]) -> dict[str, Any]:
    import httpx
    r = httpx.post(url, data=form, timeout=30,
                   headers={"Content-Type":
                            "application/x-www-form-urlencoded"})
    if r.status_code != 200:
        raise RuntimeError(f"token refresh failed {r.status_code}: "
                           f"{r.text[:300]}")
    return r.json()


def _b64(b: bytes) -> str:
    import base64
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def authorize_url(verifier: str | None = None) -> tuple[str, str, str]:
    import hashlib
    import secrets
    import urllib.parse

    verifier = verifier or _b64(os.urandom(32))
    challenge = _b64(hashlib.sha256(verifier.encode()).digest())
    state = secrets.token_hex(8)
    q = urllib.parse.urlencode({
        "p": SIGNIN_POLICY, "client_id": CLIENT_ID, "response_type": "code",
        "redirect_uri": REDIRECT_URI, "scope": "openid offline_access",
        "code_challenge": challenge, "code_challenge_method": "S256",
        "state": state, "nonce": state,
    })
    return f"{TENANT}/authorize?{q}", verifier, state


def _selftest() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "token.json"
        s = TokenStore(p)

        try:
            s.load()
            raise AssertionError("missing token should raise")
        except FileNotFoundError as e:
            assert "--login" in str(e), e

        s.save({"refresh_token": "R1", "access_token": "A1",
                "expires_in": 3600, "refresh_token_expires_in": 7776000,
                "obtained_at": int(time.time())})
        assert oct(p.stat().st_mode)[-3:] == "600", oct(p.stat().st_mode)

        calls: list[dict[str, str]] = []

        def never(url: str, form: dict[str, str]) -> dict[str, Any]:
            calls.append(form)
            raise AssertionError("should not have refreshed")

        assert s.bearer(post=never) == "A1"
        assert calls == []

        s.save({"refresh_token": "R1", "access_token": "A1",
                "expires_in": 3600, "refresh_token_expires_in": 7776000,
                "obtained_at": int(time.time()) - 4000})

        def rotate(url: str, form: dict[str, str]) -> dict[str, Any]:
            assert form["refresh_token"] == "R1", form
            assert form["client_id"] == CLIENT_ID, form
            assert CLIENT_ID in form["scope"], form
            return {"access_token": "A2", "refresh_token": "R2",
                    "expires_in": 3600, "refresh_token_expires_in": 7776000}

        assert s.bearer(post=rotate) == "A2"
        assert json.load(open(p))["refresh_token"] == "R2", "did not rotate"

        def no_rt(url: str, form: dict[str, str]) -> dict[str, Any]:
            return {"access_token": "A3", "expires_in": 3600}

        s.save({"refresh_token": "R2", "access_token": "A2",
                "expires_in": 3600, "obtained_at": int(time.time()) - 4000})
        try:
            s.bearer(post=no_rt)
            raise AssertionError("should refuse a response with no refresh")
        except RuntimeError as e:
            assert "no refresh_token" in str(e), e
        assert json.load(open(p))["refresh_token"] == "R2", "clobbered!"

        day, now = 86400, time.time()
        for age, renewed, over in ((0.4, 0, False), (0.51, 1, False), (0.6, 1, True)):
            s.save({"refresh_token": "R2", "access_token": "A2", "expires_in": day, "obtained_at": int(now - age * day)})
            calls.clear()
            assert s.bearer(post=never) == "A2" and len(calls) == renewed, "past half its life it is renewed, and serves on when that fails"
            ends = s.ends(now)
            assert (ends is not None) == over and (ends is None or 0 <= now + (1 - age) * day - ends <= SKEW + 1), (age, ends)
        s.save({"refresh_token": "R2", "access_token": "A2", "expires_in": day, "obtained_at": int(now - day)})
        try:
            s.bearer(post=never)
        except AssertionError:
            pass
        else:
            raise SystemExit("a login that ended is not used")

        before = p.read_text()
        try:
            s.save({"bad": {1, 2}})
        except TypeError:
            pass
        assert p.read_text() == before, "a failed save damaged the token"
        assert not list(Path(tmp).glob("*.tmp")), "left a temp file behind"

        s.save({"refresh_token": "R", "refresh_token_expires_in": 86400 * 10,
                "obtained_at": int(time.time())})
        days = s.expiry_days()
        assert days is not None and 9.9 < days < 10.1, days

    import base64
    import hashlib
    url, ver, st = authorize_url("v" * 43)
    want = base64.urlsafe_b64encode(
        hashlib.sha256(("v" * 43).encode()).digest()).rstrip(b"=").decode()
    assert f"code_challenge={want}" in url, url
    assert "code_challenge_method=S256" in url
    assert ("v" * 43) not in url, "verifier must never be in the URL"
    assert f"state={st}" in url and f"nonce={st}" in url

    print("auth.py: all self-tests passed")


if __name__ == "__main__":
    if "--login" in sys.argv:
        url, verifier, state = authorize_url()
        print("1. Open this, sign in, and copy the address bar you land on:\n")
        print(url)
        print(f"\n2. Then run:\n   python -m ffcore.auth --code '<that URL>' "
              f"--verifier {verifier} --state {state}")
        sys.exit(0)

    if "--code" in sys.argv:
        import urllib.parse
        a = sys.argv
        got = a[a.index("--code") + 1]
        verifier = a[a.index("--verifier") + 1]
        want = a[a.index("--state") + 1] if "--state" in a else None
        q = urllib.parse.parse_qs(urllib.parse.urlparse(got).query)
        if "error" in q:
            sys.exit(f"B2C said: {q['error'][0]} — "
                     f"{q.get('error_description', [''])[0]}")
        if want and (q.get("state") or [""])[0] != want:
            sys.exit("state mismatch — that reply is not to this request.")
        code = (q.get("code") or [got])[0]
        res = _post(f"{TENANT}/token?p={SIGNIN_POLICY}", {
            "grant_type": "authorization_code", "client_id": CLIENT_ID,
            "code": code, "redirect_uri": REDIRECT_URI,
            "code_verifier": verifier, "scope": "openid offline_access"})
        res["obtained_at"] = int(time.time())
        TokenStore().save(res)
        print(f"stored in {TOKEN_PATH} — refresh token good for "
              f"{int(res.get('refresh_token_expires_in', 0)) / 86400:.0f} days")
        sys.exit(0)

    if "--status" in sys.argv:
        s = TokenStore()
        d = s.expiry_days()
        print(f"{s.path}: refresh token "
              f"{'unknown age' if d is None else f'{d:.1f} days left'}")
        sys.exit(0)

    _selftest()
