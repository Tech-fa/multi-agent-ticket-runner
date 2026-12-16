"""API tokens (the Profile page) and the device login of `trun login`."""

from __future__ import annotations

import sqlite3
import threading
import time

from fastapi import APIRouter, Request

from ..deps import SIGNED_IN, ApiError, CurrentUser, Db, client_address, ok, user_of
from ..forms import read_body, text

router = APIRouter(prefix="/api/tokens", tags=["tokens"], dependencies=SIGNED_IN)
device_router = APIRouter(prefix="/api/device", tags=["device"])

DEVICE_STARTS_PER_WINDOW = 10
DEVICE_WINDOW_SECONDS = 600


class RateLimiter:
    """At most `limit` hits per key in a sliding window. In memory: one process, reset on restart."""

    def __init__(self, limit: int, window: float) -> None:
        self.limit = limit
        self.window = window
        self.hits: dict[str, list[float]] = {}
        self.lock = threading.Lock()

    def allow(self, key: str, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        with self.lock:
            recent = [t for t in self.hits.get(key, []) if now - t < self.window]
            if len(recent) >= self.limit:
                self.hits[key] = recent
                return False
            recent.append(now)
            self.hits[key] = recent
            if len(self.hits) > 10_000:
                self.hits = {k: v for k, v in self.hits.items() if v and now - v[-1] < self.window}
            return True


# --- tokens ------------------------------------------------------------------------------------------

@router.get("")
def tokens_list(request: Request, db: sqlite3.Connection = Db):
    from ...services.tokens import list_tokens, token_out

    return ok({"tokens": [token_out(t) for t in list_tokens(db, int(user_of(request)["id"]))]})


@router.post("")
async def token_create(request: Request, db: sqlite3.Connection = Db):
    """The token is in this response only. Store it now; the server keeps its hash."""
    from ...services.tokens import create_token, token_out

    body, _ = await read_body(request)
    row, token = create_token(db, int(user_of(request)["id"]), text(body, "machine"))
    return ok({"token": token, "api_token": token_out(row), "notice": "Copy the token now. It is not shown again."}, 201)


@router.delete("/{token_id}")
def token_revoke(token_id: int, request: Request, db: sqlite3.Connection = Db):
    from ...services.tokens import revoke_token

    revoke_token(db, int(user_of(request)["id"]), token_id)
    return ok({"id": token_id, "notice": "Revoked the token."})


# --- device login ------------------------------------------------------------------------------------

def _device_limiter(request: Request) -> RateLimiter:
    limiter = getattr(request.app.state, "device_limiter", None)
    if limiter is None:
        limiter = RateLimiter(DEVICE_STARTS_PER_WINDOW, DEVICE_WINDOW_SECONDS)
        request.app.state.device_limiter = limiter
    return limiter


@device_router.post("/start")
async def device_start(request: Request, db: sqlite3.Connection = Db):
    """No login: the CLI calls it. Rate-limited per client address (behind TRUSTED_PROXIES, the forwarded one)."""
    from ...services.tokens import device_start as start
    from ...services.users import public_url

    if not _device_limiter(request).allow(client_address(request)):
        raise ApiError(429, "Too many device logins from here. Wait a few minutes.")
    body, _ = await read_body(request)
    started = start(db, text(body, "machine"))
    base = public_url() or str(request.base_url).rstrip("/")
    return ok({**started, "verification_url": base + "/device"})


@device_router.get("", dependencies=SIGNED_IN)
def device_lookup(user_code: str = "", db: sqlite3.Connection = Db):
    """What the /device page shows before approving: the machine name."""
    from ...services.tokens import device_lookup as lookup

    return ok(lookup(db, user_code))


@device_router.post("/approve")
async def device_approve(request: Request, db: sqlite3.Connection = Db, user: dict = CurrentUser):
    from ...services.tokens import device_approve as approve

    body, _ = await read_body(request)
    approved = approve(db, text(body, "user_code"), int(user["id"]))
    return ok({"machine": approved["machine"],
               "notice": "Approved " + approved["machine"] + ". trun finishes signing in on that machine."})


@device_router.post("/token")
async def device_token(request: Request, db: sqlite3.Connection = Db):
    """The CLI polls this with its device_code: pending, then ok with the token once, else expired."""
    from ...services.tokens import device_poll

    body, _ = await read_body(request)
    return ok(device_poll(db, text(body, "device_code")))
