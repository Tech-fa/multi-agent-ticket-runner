"""People: GitHub sign-in (identity only) and the break-glass password login.

A user is a row in `users`. GitHub users are matched by their numeric GitHub id, so a renamed account keeps
its row. The break-glass login is a local admin with no GitHub id. Admins are the GitHub logins in
ADMIN_GITHUB_LOGINS, checked again at every sign-in.
"""

from __future__ import annotations

import hashlib
import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote, urlencode

import httpx

from ..config import now_iso
from ..db import Connection, fetch_one, lock, transaction

GITHUB_AUTHORIZE_URL = "https://github.com/login/oauth/authorize"
GITHUB_TOKEN_URL = "https://github.com/login/oauth/access_token"
GITHUB_USER_URL = "https://api.github.com/user"
GITHUB_USERS_URL = "https://api.github.com/users/"
GITHUB_SCOPE = "read:user"
LOCAL_SUFFIX = "~local"
NOTIFY_EMAIL_HOURS = 24
NOTIFY_EMAIL_MAX = 200


# --- configuration -----------------------------------------------------------------------------------

def github_client_id() -> str:
    return os.environ.get("GITHUB_CLIENT_ID", "").strip()


def github_client_secret() -> str:
    return os.environ.get("GITHUB_CLIENT_SECRET", "").strip()


def github_enabled() -> bool:
    return github_client_id() != "" and github_client_secret() != ""


def password_login() -> tuple[str, str] | None:
    """(APP_USERNAME, APP_PASSWORD) when both are set; else the break-glass login is off."""
    username = os.environ.get("APP_USERNAME", "")
    password = os.environ.get("APP_PASSWORD", "")
    if username == "" or password == "":
        return None
    return username, password


def _logins(name: str) -> set[str]:
    return {p.strip().lower().lstrip("@") for p in os.environ.get(name, "").replace("\n", ",").split(",") if p.strip() != ""}


def admin_logins() -> set[str]:
    return _logins("ADMIN_GITHUB_LOGINS")


def allowed_logins() -> set[str]:
    """ALLOWED_GITHUB_LOGINS: the GitHub accounts that may sign in. Empty (the default): anyone with GitHub."""
    return _logins("ALLOWED_GITHUB_LOGINS")


def may_sign_in(user_or_login: dict | str) -> bool:
    """Whether this person may use the server: anyone when no allowlist is set; else the listed logins and the
    admins. The break-glass login (no GitHub id) always may."""
    if isinstance(user_or_login, dict):
        if int(user_or_login.get("github_id") or 0) <= 0:
            return True
        login = str(user_or_login.get("login") or "")
    else:
        login = user_or_login
    allowed = allowed_logins()
    login = login.strip().lower()
    return not allowed or login in allowed or login in admin_logins()


NOT_ALLOWED = "This server only lets in the GitHub accounts on its allowlist. Ask its admin to add {login}."


def public_url() -> str:
    """PUBLIC_URL without a trailing slash, or "" when it is not set."""
    return os.environ.get("PUBLIC_URL", "").strip().rstrip("/")


# --- rows --------------------------------------------------------------------------------------------

def user_by_id(db: Connection, user_id: int) -> dict | None:
    return fetch_one(db, "SELECT * FROM users WHERE id = :id", {"id": user_id})


def user_out(user: dict) -> dict:
    return {
        "id": int(user["id"]),
        "login": str(user["login"]),
        "name": str(user.get("name") or ""),
        "avatar_url": str(user.get("avatar_url") or ""),
        "role": "admin" if user.get("role") == "admin" else "user",
    }


def _notify_token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def clean_notify_email(value: str) -> str:
    email = (value or "").strip()
    if email == "":
        return ""
    if len(email) > NOTIFY_EMAIL_MAX or "@" not in email or " " in email or "\n" in email or "\r" in email:
        raise ValueError("Enter an email address.")
    return email


def profile_email_state(user: dict) -> dict:
    """What the signed-in person sees about their notification address. Other members never get this."""
    from .email import notification_address, resend_enabled

    notify = str(user.get("notify_email") or "").strip()
    github = str(user.get("email") or "").strip()
    pending = str(user.get("notify_email_pending") or "").strip()
    return {
        "email_enabled": resend_enabled(),
        "notify_email": notify,
        "github_email": github,
        "notify_email_pending": pending,
        "has_notify_address": notification_address(user) != "",
    }


def request_notify_email(db: Connection, user: dict, email: str) -> dict:
    """Start a change of the notification address. Empty clears it and falls back to the GitHub email.
    A new address is stored as pending until the person opens the link sent to it."""
    from .email import notify_confirm_email

    cleaned = clean_notify_email(email)
    user_id = int(user["id"])
    if cleaned == "":
        db.execute(
            """UPDATE users SET notify_email = '', notify_email_pending = '', notify_email_token = '',
               notify_email_sent_at = '' WHERE id = :id""",
            {"id": user_id},
        )
        found = user_by_id(db, user_id)
        assert found is not None
        return found
    current = str(user.get("notify_email") or "").strip()
    if cleaned.lower() == current.lower() and current != "":
        return user
    token = secrets.token_urlsafe(32)
    now = now_iso()
    db.execute(
        """UPDATE users SET notify_email_pending = :email, notify_email_token = :token, notify_email_sent_at = :now
           WHERE id = :id""",
        {"email": cleaned, "token": _notify_token_hash(token), "now": now, "id": user_id},
    )
    notify_confirm_email(cleaned, token)
    found = user_by_id(db, user_id)
    assert found is not None
    return found


def confirm_notify_email(db: Connection, token: str) -> dict:
    """Use the pending address after the person opens the link. The link is valid for 24 hours."""
    raw = (token or "").strip()
    if raw == "":
        raise ValueError("That confirmation link is not valid.")
    row = fetch_one(db, "SELECT * FROM users WHERE notify_email_token = :t AND notify_email_token <> ''",
                    {"t": _notify_token_hash(raw)})
    if row is None:
        raise ValueError("That confirmation link is not valid.")
    sent = str(row.get("notify_email_sent_at") or "")
    try:
        stamp = datetime.fromisoformat(sent)
    except ValueError:
        stamp = None
    if stamp is None:
        raise ValueError("That confirmation link has expired.")
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    if datetime.now(timezone.utc) - stamp >= timedelta(hours=NOTIFY_EMAIL_HOURS):
        raise ValueError("That confirmation link has expired.")
    pending = str(row.get("notify_email_pending") or "").strip()
    if pending == "" or "@" not in pending:
        raise ValueError("That confirmation link is not valid.")
    db.execute(
        """UPDATE users SET notify_email = :email, notify_email_pending = '', notify_email_token = '',
           notify_email_sent_at = '' WHERE id = :id""",
        {"email": pending, "id": int(row["id"])},
    )
    found = user_by_id(db, int(row["id"]))
    assert found is not None
    return found


def is_admin(user: dict | None) -> bool:
    return user is not None and user.get("role") == "admin"


def _free_login(db: Connection, login: str, keep_id: int | None) -> None:
    """A login is unique. When another row holds it (a GitHub account that was renamed, or the local
    break-glass user), that row is renamed so the new owner of the name gets it."""
    other = fetch_one(db, "SELECT id, github_id, login FROM users WHERE login = :login", {"login": login})
    if other is None or (keep_id is not None and int(other["id"]) == keep_id):
        return
    suffix = LOCAL_SUFFIX if other["github_id"] is None else "~" + str(other["github_id"])
    db.execute("UPDATE users SET login = :new WHERE id = :id", {"new": str(other["login"]) + suffix, "id": int(other["id"])})


def upsert_github_user(db: Connection, identity: dict[str, Any]) -> dict:
    """Create or update the user for a GitHub identity ({id, login, name, avatar_url, email?}). Sets the role from
    ADMIN_GITHUB_LOGINS and the last login time. Email is updated only when GitHub sends one (public profile email)."""
    try:
        github_id = int(identity.get("id") or 0)
    except (TypeError, ValueError):
        github_id = 0
    login = str(identity.get("login") or "").strip()
    if github_id <= 0 or login == "":
        raise ValueError("GitHub did not say who you are.")
    name = str(identity.get("name") or "").strip()
    avatar = str(identity.get("avatar_url") or "").strip()
    email = str(identity.get("email") or "").strip() if "email" in identity else ""
    role = "admin" if login.lower() in admin_logins() else "user"
    now = now_iso()
    inserted = False
    with transaction(db):
        lock(db, "users")  # logins are unique: one sign-in writes users at a time
        existing = fetch_one(db, "SELECT id FROM users WHERE github_id = :gid", {"gid": github_id})
        _free_login(db, login, int(existing["id"]) if existing else None)
        if existing:
            if "email" in identity:
                db.execute(
                    """UPDATE users SET login = :login, name = :name, avatar_url = :avatar, email = :email, role = :role,
                       last_login_at = :now WHERE id = :id""",
                    {"login": login, "name": name, "avatar": avatar, "email": email, "role": role, "now": now,
                     "id": int(existing["id"])},
                )
            else:
                db.execute(
                    """UPDATE users SET login = :login, name = :name, avatar_url = :avatar, role = :role,
                       last_login_at = :now WHERE id = :id""",
                    {"login": login, "name": name, "avatar": avatar, "role": role, "now": now, "id": int(existing["id"])},
                )
            user_id = int(existing["id"])
        else:
            cur = db.execute(
                """INSERT INTO users (github_id, login, name, avatar_url, email, role, created_at, last_login_at)
                   VALUES (:gid, :login, :name, :avatar, :email, :role, :now, :now) RETURNING id""",
                {"gid": github_id, "login": login, "name": name, "avatar": avatar, "email": email, "role": role,
                 "now": now},
            )
            user_id = int(cur.fetchone()["id"])
            inserted = True
    found = user_by_id(db, user_id)
    assert found is not None
    if inserted:
        from .email import notify_new_sign_in

        notify_new_sign_in(db, found)
    return found


def local_admin_user(db: Connection, username: str) -> dict:
    """The break-glass admin (no GitHub id) for APP_USERNAME, created on first use."""
    now = now_iso()
    with transaction(db):
        lock(db, "users")
        row = fetch_one(
            db,
            "SELECT id FROM users WHERE github_id IS NULL AND login IN (:a, :b) ORDER BY id LIMIT 1",
            {"a": username, "b": username + LOCAL_SUFFIX},
        )
        if row:
            user_id = int(row["id"])
            db.execute("UPDATE users SET role = 'admin', last_login_at = :now WHERE id = :id", {"now": now, "id": user_id})
        else:
            taken = fetch_one(db, "SELECT id FROM users WHERE login = :login", {"login": username})
            login = username + LOCAL_SUFFIX if taken else username
            cur = db.execute(
                """INSERT INTO users (github_id, login, name, avatar_url, role, created_at, last_login_at)
                   VALUES (NULL, :login, :name, '', 'admin', :now, :now) RETURNING id""",
                {"login": login, "name": username, "now": now},
            )
            user_id = int(cur.fetchone()["id"])
    found = user_by_id(db, user_id)
    assert found is not None
    return found


# --- GitHub OAuth (web flow) ---------------------------------------------------------------------------

def github_authorize_url(state: str, redirect_uri: str) -> str:
    return GITHUB_AUTHORIZE_URL + "?" + urlencode({
        "client_id": github_client_id(),
        "redirect_uri": redirect_uri,
        "scope": GITHUB_SCOPE,
        "state": state,
    })


def github_identity(code: str, redirect_uri: str, transport: httpx.BaseTransport | None = None) -> dict:
    """Exchange the OAuth code for a token, then read /user with it. The token is used once and dropped:
    the server keeps no GitHub credential. Tests pass an httpx.MockTransport (or monkeypatch this)."""
    with httpx.Client(transport=transport, timeout=15.0) as client:
        try:
            res = client.post(GITHUB_TOKEN_URL, headers={"Accept": "application/json"}, data={
                "client_id": github_client_id(),
                "client_secret": github_client_secret(),
                "code": code,
                "redirect_uri": redirect_uri,
            })
            data = res.json() if res.status_code == 200 else {}
        except (httpx.HTTPError, ValueError):
            raise RuntimeError("GitHub could not be reached. Try again.") from None
        token = data.get("access_token") if isinstance(data, dict) else None
        if not isinstance(token, str) or token == "":
            raise ValueError("GitHub refused the sign-in. Try again.")
        try:
            res = client.get(GITHUB_USER_URL, headers={
                "Accept": "application/vnd.github+json",
                "Authorization": "Bearer " + token,
                "X-GitHub-Api-Version": "2022-11-28",
            })
            user = res.json() if res.status_code == 200 else None
        except (httpx.HTTPError, ValueError):
            raise RuntimeError("GitHub could not be reached. Try again.") from None
    if not isinstance(user, dict):
        raise ValueError("GitHub did not say who you are.")
    out = {"id": user.get("id"), "login": user.get("login"), "name": user.get("name"),
           "avatar_url": user.get("avatar_url")}
    email = user.get("email")
    if isinstance(email, str) and email.strip() != "":
        out["email"] = email.strip()
    return out


def github_account(login: str, transport: httpx.BaseTransport | None = None) -> dict | None:
    """{id, login, avatar_url} of the person who has this GitHub username now, or None. Public data, asked with the
    OAuth app's own id and secret when they are set (GitHub allows more requests then). Tests replace this."""
    auth = (github_client_id(), github_client_secret()) if github_enabled() else None
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    with httpx.Client(transport=transport, timeout=15.0) as client:
        try:
            res = client.get(GITHUB_USERS_URL + quote(login, safe=""), headers=headers, auth=auth)
            data = res.json() if res.status_code == 200 else None
        except (httpx.HTTPError, ValueError):
            raise RuntimeError("GitHub could not be reached. Try again.") from None
    if res.status_code == 404:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("id"), int) or not data.get("login"):
        raise RuntimeError("GitHub could not look up that username. Try again.")
    if data.get("type") != "User":  # an organization or a bot cannot sign in
        return None
    return {"id": data["id"], "login": str(data["login"]), "avatar_url": str(data.get("avatar_url") or "")}

