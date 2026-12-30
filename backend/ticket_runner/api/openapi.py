"""The OpenAPI document (/api/openapi.json) and the Swagger UI page (/api/docs).

Both are public: this is an open-source app, the document only describes routes anyone can read in the source,
and every route it lists still checks the caller itself.
"""

from __future__ import annotations

import base64
import hashlib
import re
from typing import Any

from fastapi import FastAPI
from fastapi.openapi.docs import get_swagger_ui_html
from pydantic.json_schema import models_json_schema

from .schemas import BODY_MODELS, ErrorOut

DESCRIPTION = """\
The JSON API of ticket-runner: projects, requirements, tickets, proposals, members and the jobs `trun` takes.
New here? `docs/getting-started.md` in the repository walks the whole path from an empty server to agents at
work (web app, `trun` and curl for each step), and `backend/API.md` has the details behind each route.

## Signing in

Two ways, and every route that needs one says so:

- **Bearer token** (scripts, `trun`, this page's *Authorize* button): `Authorization: Bearer <token>`.
  Create a token on the Profile page (`POST /api/tokens`), or run `trun login <server>`. A bearer request needs no
  CSRF token and never touches the cookie session.
- **Cookie session** (the web app): sign in with GitHub. Every cookie request that changes something (POST, PUT,
  PATCH, DELETE) also sends `X-CSRF-Token` with the `csrf` value of `GET /api/session`.

## Roles

- **admin**: listed in `ADMIN_GITHUB_LOGINS` (or the break-glass password login). Creates and deletes projects,
  decides join requests, sets member roles, and can do anything an owner can on every project.
- **owner** of a project: changes it directly (settings, tickets, requirements, drafts, imports) and decides
  members' proposals.
- **member** of a project: reads it and runs its jobs. A member's change to tickets or requirements is stored as
  a *proposal* (202 `{proposal, notice}`) for an owner to approve.

Someone outside a project gets 404 for it, the same as for a project that does not exist.

## Errors

Every error is JSON `{"error": "<a sentence for the person>"}`; a few add fields (named on the endpoint).

| Status | Meaning |
|---|---|
| 400 | The input is wrong: a missing or bad field, or a rule of the service (the message says which). |
| 401 | Not signed in, or the bearer token is unknown or revoked. |
| 403 | Signed in but not allowed (a member where an owner is needed, not the admin), or a cookie request without a valid `X-CSRF-Token`. |
| 404 | It does not exist, or you cannot see it. |
| 409 | It changed under you: a job that already ended, a stale proposal (`stale: true, current`). |
| 429 | Slow down: too many device logins or public-board reads from one address, or your token budget is reached (`reason: "budget"`, with `Retry-After`). |
| 500 | The server failed. Nothing was changed. |
"""

TAGS = [
    {"name": "session", "description": "Who is signed in, the CSRF token, the password login."},
    {"name": "auth", "description": "Sign in with GitHub (browser redirects)."},
    {"name": "tokens", "description": "API tokens for scripts and `trun`."},
    {"name": "device", "description": "The device login behind `trun login`."},
    {"name": "projects", "description": "Create, read, change and delete projects."},
    {"name": "members", "description": "Join projects, by request or by invitation; owners (or the admin) decide requests and invite, the admin sets roles."},
    {"name": "requirements", "description": "The requirement catalogue of a project, and drafting tickets from it."},
    {"name": "imports", "description": "Import and export work items and requirements files."},
    {"name": "proposals", "description": "Members' changes waiting for an owner."},
    {"name": "tickets", "description": "The board and its tickets."},
    {"name": "jobs", "description": "How `trun` takes work, keeps its lease and reports. See docs/agents-protocol.md."},
    {"name": "budgets", "description": "Per-user, per-project token budgets (a soft limit per day, week or month)."},
    {"name": "usage", "description": "Token usage of job runs."},
    {"name": "github", "description": "The GitHub App: the webhook, a project's repository link, config and skills."},
    {"name": "style", "description": "A project's style guide (legacy)."},
    {"name": "map", "description": "The project map."},
    {"name": "files", "description": "Ticket attachments."},
    {"name": "sharing", "description": "Public boards and view-only share links."},
]

# Sentences for the endpoint descriptions.
ANY = "**Auth:** any signed-in user (Bearer token, or cookie + X-CSRF-Token)."
MEMBER = "**Auth:** signed in, and a member, owner or the admin of the project. Anyone else gets 404."
OWNER = "**Auth:** signed in, and an owner of the project or the admin. A member gets 403; anyone else 404."
PROPOSE = ("**Auth:** signed in, and in the project. An owner or the admin changes it directly. A member's call is "
           "stored as a proposal for the owners instead: **202** `{proposal, notice}`.")
ADMIN = "**Auth:** the admin only. Anyone else gets 403."
PUBLIC = "**Auth:** none."


def describe(auth: str, text: str = "") -> str:
    return (text.strip() + "\n\n" + auth) if text.strip() else auth


def errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    """The `responses` entries for these error statuses, each with the {error} body."""
    words = {400: "Bad input.", 401: "Not signed in.", 403: "Not allowed.", 404: "Not found, or not yours to see.",
             409: "It changed under you.", 429: "Too many requests."}
    return {code: {"model": ErrorOut, "description": words.get(code, "Error.")} for code in codes}


SIGNED_IN_ERRORS = errors(400, 401, 403, 404)


PUBLIC_OP = {"security": []}  # openapi_extra of a route that needs no login (the document's default is: signed in)


def install_openapi(app: FastAPI) -> None:
    """app.openapi(): FastAPI's document, plus the request body schemas (schemas.BODY_MODELS) and the two ways to
    sign in, required by default (the public routes say `security: []`)."""
    base = app.openapi

    def openapi() -> dict[str, Any]:
        if app.openapi_schema:
            return app.openapi_schema
        schema = base()
        components = schema.setdefault("components", {})
        stored = components.setdefault("schemas", {})
        if BODY_MODELS:
            _, defs = models_json_schema([(m, "validation") for m in BODY_MODELS.values()],
                                         ref_template="#/components/schemas/{model}")
            for name, value in defs.get("$defs", {}).items():
                stored.setdefault(name, value)
        components["securitySchemes"] = {
            "bearer": {"type": "http", "scheme": "bearer",
                       "description": "An API token: the Profile page, POST /api/tokens, or `trun login`."},
            "cookie": {"type": "apiKey", "in": "cookie", "name": "os_ticket_runner",
                       "description": "The web app's session. Changes also need the X-CSRF-Token header."},
        }
        # Every operation needs a login unless it says otherwise (PUBLIC_OP).
        schema["security"] = [{"bearer": []}, {"cookie": []}]
        app.openapi_schema = schema
        return schema

    app.openapi = openapi  # type: ignore[method-assign]


def _csp_hashes(html: str) -> str:
    hashes = []
    for script in re.findall(r"<script>(.*?)</script>", html, flags=re.S):
        digest = base64.b64encode(hashlib.sha256(script.encode("utf-8")).digest()).decode("ascii")
        hashes.append("'sha256-" + digest + "'")
    return " ".join(hashes)


def add_docs_route(app: FastAPI, openapi_url: str = "/api/openapi.json") -> None:
    """GET /api/docs: Swagger UI. It loads its script and style from cdn.jsdelivr.net, so the page gets its own
    Content-Security-Policy (the app's default one allows only this origin, and would leave the page blank)."""
    from fastapi.responses import HTMLResponse

    @app.get("/api/docs", include_in_schema=False)
    def swagger_ui() -> HTMLResponse:
        page = get_swagger_ui_html(openapi_url=openapi_url, title="T-run API",
                                   swagger_ui_parameters={"tryItOutEnabled": False})
        html = page.body.decode("utf-8")
        csp = ("default-src 'self'; script-src 'self' https://cdn.jsdelivr.net " + _csp_hashes(html) + "; "
               "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; img-src 'self' data: https://fastapi.tiangolo.com; "
               "connect-src 'self'; form-action 'self'; base-uri 'none'; object-src 'none'; frame-ancestors 'none'")
        return HTMLResponse(html, headers={"Content-Security-Policy": csp, "Cache-Control": "no-cache"})
