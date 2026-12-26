"""Web UI authentication: single shared password -> signed, HttpOnly session cookie.

This UI can unlock the car, so:
  * a password is mandatory (the server refuses to start without WEB_PASSWORD)
  * failed logins are rate-limited per client IP
  * the cookie is HMAC-signed with a random per-install key, HttpOnly, SameSite=Strict
  * state-changing API calls must carry a custom header (CSRF guard: a cross-site form
    can't set it, and no CORS is enabled)
"""
from __future__ import annotations

import hashlib
import hmac
import threading
import time

COOKIE = "jw_sess"
CSRF_HEADER = "x-requested-with"
CSRF_VALUE = "jaecoo-web"

_MAX_FAILS = 5
_WINDOW_S = 300


class Auth:
    def __init__(self, password: str, secret: bytes, session_hours: int):
        if not password or len(password) < 8:
            raise SystemExit("WEB_PASSWORD must be set (at least 8 characters) in .env, or in /etc/jaecoo/jaecoo.env on the Ubuntu server — "
                             "this UI can unlock your car.")
        self._pw = hashlib.sha256(password.encode()).digest()
        self._secret = secret
        self.max_age = session_hours * 3600
        self._fails: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def _sig(self, payload: str) -> str:
        return hmac.new(self._secret, payload.encode(), hashlib.sha256).hexdigest()

    def issue(self) -> str:
        exp = str(int(time.time()) + self.max_age)
        return f"{exp}.{self._sig(exp)}"

    def valid(self, token: str | None) -> bool:
        if not token or "." not in token:
            return False
        exp, sig = token.split(".", 1)
        if not hmac.compare_digest(sig, self._sig(exp)):
            return False
        try:
            return int(exp) > time.time()
        except ValueError:
            return False

    def locked_out(self, ip: str) -> bool:
        now = time.time()
        with self._lock:
            recent = [t for t in self._fails.get(ip, []) if now - t < _WINDOW_S]
            self._fails[ip] = recent
            return len(recent) >= _MAX_FAILS

    def check_password(self, ip: str, password: str) -> bool:
        ok = hmac.compare_digest(hashlib.sha256((password or "").encode()).digest(), self._pw)
        if not ok:
            with self._lock:
                self._fails.setdefault(ip, []).append(time.time())
        else:
            with self._lock:
                self._fails.pop(ip, None)
        return ok
