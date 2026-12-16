"""Signed cookie session (replaces PHP's file session). It holds the user id, the CSRF token and the current project.

The cookie holds base64url(JSON) + "." + base64url(HMAC-SHA256). It is HttpOnly, SameSite=Lax, path /,
a browser-session cookie, and Secure when the request came over HTTPS (or X-Forwarded-Proto: https),
like web_session(). The secret is SECRET_KEY, or data/secret.key (created once, mode 0600).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from typing import Any, Callable

from starlette.datastructures import MutableHeaders
from starlette.requests import HTTPConnection
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ..config import app_root, data_dir

COOKIE_NAME = "os_ticket_runner"
# A cookie session cannot be revoked on the server, so it also expires on its own.
MAX_AGE_SECONDS = 14 * 24 * 3600


def secret_key() -> bytes:
    """SECRET_KEY from the environment, else data/secret.key, generated once with mode 0600."""
    env = os.environ.get("SECRET_KEY", "")
    if env != "":
        return env.encode("utf-8")
    path = os.path.join(data_dir(), "secret.key")
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        with open(path, encoding="utf-8") as fh:
            value = fh.read().strip()
        if len(value) < 32:
            raise RuntimeError("secret.key is too short. Delete it and restart.") from None
        return value.encode("utf-8")
    value = secrets.token_hex(32)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(value + "\n")
    return value.encode("utf-8")


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def encode_session(data: dict[str, Any], key: bytes) -> str:
    payload = _b64(json.dumps(data, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    sig = _b64(hmac.new(key, payload.encode("ascii"), hashlib.sha256).digest())
    return payload + "." + sig


def decode_session(cookie: str, key: bytes) -> dict[str, Any]:
    payload, _, sig = cookie.partition(".")
    if payload == "" or sig == "":
        return {}
    expected = _b64(hmac.new(key, payload.encode("ascii", "replace"), hashlib.sha256).digest())
    if not hmac.compare_digest(expected, sig):
        return {}
    try:
        data = json.loads(_unb64(payload))
    except (ValueError, TypeError):
        return {}
    if not isinstance(data, dict):
        return {}
    issued = data.get("_iat")
    if not isinstance(issued, int) or time.time() - issued > MAX_AGE_SECONDS:
        return {}
    return data


def request_is_https(scope: Scope) -> bool:
    if scope.get("scheme") == "https":
        return True
    for name, value in scope.get("headers") or []:
        if name == b"x-forwarded-proto" and value.decode("latin-1").strip().lower() == "https":
            return True
    return False


class SessionMiddleware:
    """Puts the session dict in scope["session"] (request.session) and writes the cookie when it changes."""

    def __init__(self, app: ASGIApp, key: Callable[[], bytes]) -> None:
        self.app = app
        self._key_fn = key
        self._key: bytes | None = None

    def key(self) -> bytes:
        if self._key is None:
            self._key = self._key_fn()
        return self._key

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        conn = HTTPConnection(scope)
        if conn.headers.get("authorization", "")[:7].lower() == "bearer ":
            # A bearer (API token) request is stateless: it neither reads nor writes the cookie session.
            scope["session"] = {}
            await self.app(scope, receive, send)
            return
        raw = conn.cookies.get(COOKIE_NAME, "")
        session = decode_session(raw, self.key()) if raw else {}
        had_cookie = raw != ""
        scope["session"] = session
        before = json.dumps(session, sort_keys=True)

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                current = scope["session"]
                after = json.dumps(current, sort_keys=True)
                if after != before or (had_cookie and not session):
                    headers = MutableHeaders(scope=message)
                    flags = "; Path=/; HttpOnly; SameSite=Lax" + ("; Secure" if request_is_https(scope) else "")
                    if current:
                        current.setdefault("_iat", int(time.time()))
                        headers.append("Set-Cookie", COOKIE_NAME + "=" + encode_session(current, self.key()) + flags)
                    else:
                        headers.append("Set-Cookie", COOKIE_NAME + '=""; Max-Age=0' + flags)
            await send(message)

        await self.app(scope, receive, send_wrapper)
