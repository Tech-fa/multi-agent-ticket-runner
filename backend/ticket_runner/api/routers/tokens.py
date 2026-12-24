"""API tokens (the Profile page) and the device login of `trun login`."""

from __future__ import annotations

import threading
import time

from fastapi import APIRouter, Request

from ...db import Connection
from ..deps import SIGNED_IN, ApiError, BROWSER_ONLY, Db, WebUser, client_address, ok, user_of, via_bearer
from ..forms import read_body, text
from ..openapi import ANY, PUBLIC, PUBLIC_OP, SIGNED_IN_ERRORS, describe, errors
from .. import schemas as s
from ..schemas import json_body

router = APIRouter(prefix="/api/tokens", tags=["tokens"], dependencies=SIGNED_IN, responses=SIGNED_IN_ERRORS)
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

@router.get("", summary="List your API tokens", response_model=s.TokensOut, description=describe(ANY, "Browser session only."))
def tokens_list(request: Request, db: Connection = Db, user: dict = WebUser):
    from ...services.tokens import list_tokens, token_out

    return ok({"tokens": [token_out(t) for t in list_tokens(db, int(user["id"]))]})


@router.post("", status_code=201, summary="Create an API token", response_model=s.TokenCreated,
             openapi_extra=json_body(s.TokenIn),
             description=describe(ANY, "Browser session only. The token is in this response only; the server keeps its hash. Send it as "
                                       "`Authorization: Bearer <token>`."))
async def token_create(request: Request, db: Connection = Db, user: dict = WebUser):
    """The token is in this response only. Store it now; the server keeps its hash."""
    from ...services.tokens import create_token, token_out

    body, _ = await read_body(request)
    row, token = create_token(db, int(user["id"]), text(body, "machine"))
    return ok({"token": token, "api_token": token_out(row), "notice": "Copy the token now. It is not shown again."}, 201)


@router.delete("/{token_id}", summary="Revoke an API token", response_model=s.IdNotice, description=describe(ANY, "A token may revoke itself (`trun logout`). Revoking another token needs the browser."))
def token_revoke(token_id: int, request: Request, db: Connection = Db):
    from ...services.tokens import revoke_token

    if via_bearer(request) and int(getattr(request.state, "token_id", 0) or 0) != token_id:
        raise ApiError(403, BROWSER_ONLY)
    revoke_token(db, int(user_of(request)["id"]), token_id)
    return ok({"id": token_id, "notice": "Revoked the token."})


# --- device login ------------------------------------------------------------------------------------

def _device_limiter(request: Request) -> RateLimiter:
    limiter = getattr(request.app.state, "device_limiter", None)
    if limiter is None:
        limiter = RateLimiter(DEVICE_STARTS_PER_WINDOW, DEVICE_WINDOW_SECONDS)
        request.app.state.device_limiter = limiter
    return limiter


@device_router.post("/start", summary="Start a device login (trun login)", response_model=s.DeviceStartOut,
                    openapi_extra={**json_body(s.DeviceStartIn), **PUBLIC_OP}, responses=errors(400, 429),
                    description=describe(PUBLIC, "Rate-limited per client address (429)."))
async def device_start(request: Request, db: Connection = Db):
    """No login: the CLI calls it. Rate-limited per client address (behind TRUSTED_PROXIES, the forwarded one)."""
    from ...services.tokens import device_start as start
    from ...services.users import public_url

    if not _device_limiter(request).allow(client_address(request)):
        raise ApiError(429, "Too many device logins from here. Wait a few minutes.")
    body, _ = await read_body(request)
    started = start(db, text(body, "machine"))
    base = public_url() or str(request.base_url).rstrip("/")
    return ok({**started, "verification_url": base + "/device"})


@device_router.get("", dependencies=SIGNED_IN, summary="Look up a device login code", response_model=s.DeviceLookupOut,
                   responses=SIGNED_IN_ERRORS, description=describe(ANY, "What the /device page shows before approving."))
def device_lookup(user_code: str = "", db: Connection = Db):
    """What the /device page shows before approving: the machine name."""
    from ...services.tokens import device_lookup as lookup

    return ok(lookup(db, user_code))


@device_router.post("/approve", summary="Approve a device login", response_model=s.DeviceApproveOut,
                    openapi_extra=json_body(s.DeviceApproveIn), responses=SIGNED_IN_ERRORS,
                    description=describe(ANY, "Issues a token for the machine to the signed-in user."))
async def device_approve(request: Request, db: Connection = Db, user: dict = WebUser):
    from ...services.tokens import device_approve as approve

    body, _ = await read_body(request)
    approved = approve(db, text(body, "user_code"), int(user["id"]))
    return ok({"machine": approved["machine"],
               "notice": "Approved " + approved["machine"] + ". trun finishes signing in on that machine."})


@device_router.post("/token", summary="Poll a device login for its token", response_model=s.DeviceTokenOut,
                    openapi_extra={**json_body(s.DeviceTokenIn), **PUBLIC_OP},
                    description=describe(PUBLIC, "pending, then ok with the token (once), else expired."))
async def device_token(request: Request, db: Connection = Db):
    """The CLI polls this with its device_code: pending, then ok with the token once, else expired."""
    from ...services.tokens import device_poll

    body, _ = await read_body(request)
    return ok(device_poll(db, text(body, "device_code")))
