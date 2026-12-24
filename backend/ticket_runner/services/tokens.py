"""API tokens for the `trun` CLI, and the device login that issues them.

A token is `tr_` + 40 URL-safe characters. Only its SHA-256 and its first 8 characters are stored, so the
value is shown once, when it is made. A request with `Authorization: Bearer tr_…` acts as the token's user.

Device login: the CLI asks for a code (device_start), the person types the short user code on /device and
approves it (device_approve), and the CLI polls (device_poll) until the token is issued, exactly once.
"""

from __future__ import annotations

import hashlib
import re
import secrets
import time
from datetime import datetime, timezone

from ..config import now_iso
from ..db import Connection, fetch_all, fetch_one, lock, transaction
from .users import user_by_id, user_out

TOKEN_PREFIX = "tr_"
TOKEN_RE = re.compile(r"tr_[A-Za-z0-9_-]{40}")
PREFIX_LEN = 8
MACHINE_MAX = 80
LAST_USED_EVERY_SECONDS = 60
IDLE_SECONDS = 30 * 24 * 3600

DEVICE_TTL_SECONDS = 600
DEVICE_INTERVAL_SECONDS = 5
# No 0/O, 1/I/L: easy to read out and type.
USER_CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(int(ts), timezone.utc).isoformat()


def _parse_iso(value: str) -> float:
    try:
        return datetime.fromisoformat(value).timestamp()
    except ValueError:
        return 0.0


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def clean_machine(machine: str) -> str:
    machine = re.sub(r"\s+", " ", str(machine or "")).strip()
    if machine == "":
        raise ValueError("Name the machine this token is for.")
    if len(machine) > MACHINE_MAX or re.search(r"[\x00-\x1f\x7f]", machine):
        raise ValueError("Use a machine name of at most " + str(MACHINE_MAX) + " plain characters.")
    return machine


# --- tokens ------------------------------------------------------------------------------------------

def token_out(row: dict) -> dict:
    return {
        "id": int(row["id"]),
        "machine": str(row["machine"]),
        "prefix": str(row["prefix"]),
        "created_at": str(row["created_at"]),
        "last_used_at": str(row.get("last_used_at") or ""),
        "last_used_address": str(row.get("last_used_address") or ""),
        "revoked_at": str(row.get("revoked_at") or ""),
    }


def create_token(db: Connection, user_id: int, machine: str) -> tuple[dict, str]:
    """(row, token). The token is returned here only; the database keeps its hash and prefix."""
    machine = clean_machine(machine)
    token = TOKEN_PREFIX + secrets.token_urlsafe(30)
    cur = db.execute(
        """INSERT INTO api_tokens (user_id, machine, token_hash, prefix, created_at)
           VALUES (:u, :machine, :hash, :prefix, :now) RETURNING id""",
        {"u": user_id, "machine": machine, "hash": token_hash(token), "prefix": token[:PREFIX_LEN], "now": now_iso()},
    )
    row = fetch_one(db, "SELECT * FROM api_tokens WHERE id = :id", {"id": int(cur.fetchone()["id"])})
    assert row is not None
    return row, token


def list_tokens(db: Connection, user_id: int) -> list[dict]:
    """The user's tokens that still work, newest first."""
    return fetch_all(db, "SELECT * FROM api_tokens WHERE user_id = :u AND revoked_at = '' ORDER BY id DESC", {"u": user_id})


def revoke_token(db: Connection, user_id: int, token_id: int) -> None:
    cur = db.execute(
        "UPDATE api_tokens SET revoked_at = :now WHERE id = :id AND user_id = :u AND revoked_at = ''",
        {"now": now_iso(), "id": token_id, "u": user_id},
    )
    if cur.rowcount == 0:
        raise ValueError("That token does not exist.")


def token_idle_since(row: dict) -> float:
    """When the token was last used, or when it was made if it has never been used."""
    last = str(row.get("last_used_at") or "")
    return _parse_iso(last if last != "" else str(row.get("created_at") or ""))


def lookup_token(db: Connection, token: str, now: float | None = None, address: str = "") -> dict | None:
    """The api_tokens row when the token still works, else None. Marks it used, at most once a minute.
    A token unused for 30 days (IDLE_SECONDS) no longer works."""
    if TOKEN_RE.fullmatch(token or "") is None:
        return None
    row = fetch_one(db, "SELECT * FROM api_tokens WHERE token_hash = :h", {"h": token_hash(token)})
    if row is None or str(row.get("revoked_at") or "") != "":
        return None
    now = time.time() if now is None else now
    if now - token_idle_since(row) >= IDLE_SECONDS:
        return None
    last = str(row.get("last_used_at") or "")
    if last == "" or now - _parse_iso(last) >= LAST_USED_EVERY_SECONDS:
        db.execute(
            "UPDATE api_tokens SET last_used_at = :now, last_used_address = :addr WHERE id = :id",
            {"now": _iso(now), "addr": str(address or "")[:80], "id": int(row["id"])},
        )
        row = fetch_one(db, "SELECT * FROM api_tokens WHERE id = :id", {"id": int(row["id"])}) or row
    return row


def user_for_token(db: Connection, token: str, now: float | None = None, address: str = "") -> dict | None:
    """The user a bearer token belongs to, or None when it is unknown, revoked, or idle for 30 days."""
    row = lookup_token(db, token, now, address)
    if row is None:
        return None
    return user_by_id(db, int(row["user_id"]))


# --- device login ------------------------------------------------------------------------------------

def normalize_user_code(code: str) -> str:
    """"abcd efgh", "ABCD-EFGH" and "abcdefgh" are the same code: ABCD-EFGH."""
    letters = re.sub(r"[^A-Za-z0-9]", "", str(code or "")).upper()
    return letters[:4] + "-" + letters[4:] if len(letters) == 8 else letters


def _new_user_code() -> str:
    letters = "".join(secrets.choice(USER_CODE_ALPHABET) for _ in range(8))
    return letters[:4] + "-" + letters[4:]


def device_start(db: Connection, machine: str, now: float | None = None) -> dict:
    """A new device login: the secret device_code for the CLI and the short user_code for the person."""
    machine = clean_machine(machine)
    now = time.time() if now is None else now
    db.execute("DELETE FROM device_codes WHERE expires_at < :now", {"now": _iso(now - 3600)})
    device_code = secrets.token_urlsafe(32)
    for _ in range(10):
        user_code = _new_user_code()
        if fetch_one(db, "SELECT 1 AS x FROM device_codes WHERE user_code = :c", {"c": user_code}) is None:
            break
    else:
        raise RuntimeError("Could not make a device code. Try again.")
    db.execute(
        """INSERT INTO device_codes (device_code_hash, user_code, machine, created_at, expires_at, approved_user_id, token_issued)
           VALUES (:h, :code, :machine, :now, :exp, NULL, 0)""",
        {"h": token_hash(device_code), "code": user_code, "machine": machine, "now": _iso(now),
         "exp": _iso(now + DEVICE_TTL_SECONDS)},
    )
    return {"device_code": device_code, "user_code": user_code, "interval": DEVICE_INTERVAL_SECONDS,
            "expires_in": DEVICE_TTL_SECONDS}


def _open_device(db: Connection, user_code: str, now: float) -> dict:
    row = fetch_one(db, "SELECT * FROM device_codes WHERE user_code = :c", {"c": normalize_user_code(user_code)})
    if row is None or _parse_iso(str(row["expires_at"])) <= now or int(row["token_issued"]) != 0:
        raise ValueError("That code is wrong or has expired. Run trun login again.")
    return row


def device_lookup(db: Connection, user_code: str, now: float | None = None) -> dict:
    """What the /device page shows before approving: the machine and when the code expires."""
    row = _open_device(db, user_code, time.time() if now is None else now)
    return {"user_code": str(row["user_code"]), "machine": str(row["machine"]), "expires_at": str(row["expires_at"]),
            "approved": row["approved_user_id"] is not None}


def device_approve(db: Connection, user_code: str, user_id: int, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    with transaction(db):
        lock(db, "device_codes")
        row = _open_device(db, user_code, now)
        if row["approved_user_id"] is not None:
            raise ValueError("That code is already approved.")
        db.execute("UPDATE device_codes SET approved_user_id = :u WHERE device_code_hash = :h",
                   {"u": user_id, "h": row["device_code_hash"]})
    return {"machine": str(row["machine"])}


def device_poll(db: Connection, device_code: str, now: float | None = None) -> dict:
    """{"status": "pending"} until approved, then {"status": "ok", token, user} once. After that, or after
    the code expires, or for an unknown code: {"status": "expired"}."""
    now = time.time() if now is None else now
    with transaction(db):
        lock(db, "device_codes")  # a token is issued once, even for two polls at the same moment
        row = fetch_one(db, "SELECT * FROM device_codes WHERE device_code_hash = :h", {"h": token_hash(device_code or "")})
        if row is None or int(row["token_issued"]) != 0 or _parse_iso(str(row["expires_at"])) <= now:
            return {"status": "expired"}
        if row["approved_user_id"] is None:
            return {"status": "pending"}
        user = user_by_id(db, int(row["approved_user_id"]))
        if user is None:
            return {"status": "expired"}
        db.execute("UPDATE device_codes SET token_issued = 1 WHERE device_code_hash = :h", {"h": row["device_code_hash"]})
        token_row, token = create_token(db, int(user["id"]), str(row["machine"]))
    return {"status": "ok", "token": token, "token_id": int(token_row["id"]), "user": user_out(user)}
