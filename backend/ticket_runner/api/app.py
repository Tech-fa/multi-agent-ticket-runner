"""The FastAPI app: the JSON API under /api, and the built SPA (frontend/dist) everywhere else.

Run: .venv/bin/uvicorn ticket_runner.api.app:app --port 8000
"""

from __future__ import annotations

import json
import logging
import os
import re
from contextlib import asynccontextmanager
from pathlib import Path

import psycopg
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .. import cliversion
from ..config import boot
from ..db import Connection, close_pools
from ..version import app_version
from .deps import ApiError, Db, frontend_dist, ok, session_user
from .routers import design as design_router
from .routers import auth, budgets, files, github, imports, jobs, map as map_router, members, profile, projects, proposals, requirements, session, sharing, style, tickets, tokens, usage
from . import openapi
from .session import SessionMiddleware, secret_key

# web_start()'s CSP, plus data: images, GitHub avatars and no plugins. The SPA has no inline script or style.
SPA_CSP = ("default-src 'self'; img-src 'self' data: https://avatars.githubusercontent.com; style-src 'self'; form-action 'self'; base-uri 'none'; "
           "object-src 'none'; frame-ancestors 'none'")

_SHARE_IN_LOG = re.compile(r"(/(?:api/)?share/)[A-Za-z0-9_-]+")
_BOARD_PATH = re.compile(r"^projects/([1-9][0-9]*)/board/?$")
_SHARE_PATH = re.compile(r"^share/([A-Za-z0-9_-]+)/?$")


class _RedactShareCodes(logging.Filter):
    """Share codes sit in the URL. Keep them out of access logs."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = _SHARE_IN_LOG.sub(r"\1[redacted]", record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(_SHARE_IN_LOG.sub(r"\1[redacted]", a) if isinstance(a, str) else a for a in record.args)
        elif isinstance(record.args, dict):
            record.args = {k: (_SHARE_IN_LOG.sub(r"\1[redacted]", v) if isinstance(v, str) else v)
                           for k, v in record.args.items()}
        return True


def _install_share_log_filter() -> None:
    filt = _RedactShareCodes()
    for name in ("uvicorn.access", "uvicorn.error", "uvicorn"):
        logging.getLogger(name).addFilter(filt)


class SecurityHeaders:
    """web_start() headers on every response, unless the route set its own (the style page does)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        is_api = scope.get("path", "").startswith("/api/")

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers.setdefault("X-Content-Type-Options", "nosniff")
                headers.setdefault("X-Frame-Options", "DENY")
                headers.setdefault("Referrer-Policy", "same-origin")
                headers.setdefault("Content-Security-Policy", SPA_CSP)
                if is_api:
                    headers.setdefault("Cache-Control", "no-store")
            await send(message)

        await self.app(scope, receive, send_wrapper)


class TrunVersion:
    """Says the app's and the expected trun's version on every response, and answers an older trun 426 before it
    reaches a route (cliversion.py). Outermost, so even a refused request carries the headers."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        expected = cliversion.expected_cli_version()
        stamp = [(b"x-ticket-runner-version", app_version().encode())]
        if expected:
            stamp.append((b"x-trun-version", expected.encode()))
        agent = ""
        for name, value in scope.get("headers") or []:
            if name == b"user-agent":
                agent = value.decode("latin-1")
        version = cliversion.update_required(scope.get("path", ""), agent)
        if version:
            body = json.dumps({
                "error": f"This server needs trun {version}; this is trun {cliversion.trun_version_of(agent)}. "
                         "trun updates itself from the server.",
                "reason": "update", "version": version, "download": "/api/cli/" + (cliversion.cli_wheel() or Path("")).name,
            }).encode()
            await send({"type": "http.response.start", "status": 426, "headers": [
                (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                (b"cache-control", b"no-store"), *stamp]})
            await send({"type": "http.response.body", "body": body})
            return

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in stamp:
                    headers[name.decode()] = value.decode()
            await send(message)

        await self.app(scope, receive, send_wrapper)


def _error(status: int, message: str):
    return ok({"error": message}, status)


def create_app() -> FastAPI:
    boot()
    _install_share_log_filter()
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        close_pools()  # the request connections go back to Postgres on shutdown

    app = FastAPI(title="T-run API", version=app_version(), description=openapi.DESCRIPTION,
                  openapi_tags=openapi.TAGS, docs_url=None, redoc_url=None, openapi_url="/api/openapi.json",
                  lifespan=lifespan)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        message = exc.detail if isinstance(exc.detail, str) else "Not found."
        return _error(exc.status_code, message)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        errors = exc.errors()
        where = ".".join(str(p) for p in errors[0].get("loc", [])) if errors else ""
        return _error(400, ("Bad value for " + where + ".") if where else "Bad request.")

    @app.exception_handler(ValueError)
    async def value_error(request: Request, exc: ValueError):
        # InvalidArgumentException in the PHP: the message is meant for the person.
        return _error(400, str(exc))

    @app.exception_handler(ModuleNotFoundError)
    async def missing_module(request: Request, exc: ModuleNotFoundError):
        name = exc.name or ""
        if name.startswith("ticket_runner.services."):
            return _error(503, "Not available yet: " + name.rsplit(".", 1)[-1] + " is not ported.")
        return _error(500, "That did not work. Nothing was changed.")

    @app.exception_handler(psycopg.Error)
    async def db_error(request: Request, exc: psycopg.Error):
        return _error(500, "That did not work. Nothing was changed.")

    @app.exception_handler(RuntimeError)
    async def runtime_error(request: Request, exc: RuntimeError):
        # RuntimeException: the runner did not start, a file could not be stored, ...
        return _error(500, str(exc) or "That did not work. Nothing was changed.")

    # members first: its /api/projects/directory must win over /api/projects/{project_id}.
    app.include_router(github.webhook_router)
    app.include_router(github.install_router)
    for module in (session, auth, members, tokens, github, projects, style, jobs, tickets, files, imports, requirements, proposals, map_router, usage, budgets, profile):
        app.include_router(module.router)
    app.include_router(profile.confirm_router)
    app.include_router(sharing.router)
    app.include_router(sharing.owner_router)
    app.include_router(tokens.device_router)
    app.include_router(design_router.router)  # design themes (docs/design.md)

    @app.get("/api/health", include_in_schema=False)
    def health(db: Connection = Db):
        """The container health check: the database answers SELECT 1. The first connection of the process runs the
        migrations, so a healthy web container has migrated the database (the compose worker waits for that). Any
        database error is a 500 (the psycopg.Error handler)."""
        db.execute("SELECT 1").fetchone()
        return ok({"ok": True, "version": app_version()})

    @app.get("/api/cli", include_in_schema=False)
    def cli_info():
        """Public: the trun version this server expects, and where to download it."""
        wheel = cliversion.cli_wheel()
        if wheel is None:
            raise ApiError(404, "This server does not carry trun.")
        return ok({"version": cliversion.expected_cli_version(), "download": "/api/cli/" + wheel.name})

    @app.get("/api/cli/{name}", include_in_schema=False)
    def cli_download(name: str):
        """Public: the trun wheel, by its exact file name."""
        wheel = cliversion.cli_wheel()
        if wheel is None or name != wheel.name:
            raise ApiError(404, "Not found.")
        return FileResponse(wheel, media_type="application/octet-stream", filename=wheel.name)

    openapi.install_openapi(app)
    openapi.add_docs_route(app)  # public, like /api/openapi.json (see openapi.py)

    @app.api_route("/api/{rest:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"], include_in_schema=False)
    async def api_not_found(rest: str):
        raise ApiError(404, "Not found.")

    dist = frontend_dist()
    if os.path.isfile(os.path.join(dist, "index.html")):
        root = os.path.realpath(dist)

        @app.get("/{path:path}", include_in_schema=False)
        async def spa(path: str, request: Request, db: Connection = Db):
            """A built file when it exists, else index.html so client routes load the app."""
            if path != "":
                candidate = os.path.realpath(os.path.join(root, path))
                if candidate.startswith(root + os.sep) and os.path.isfile(candidate):
                    return FileResponse(candidate)
            headers = {"Cache-Control": "no-cache"}
            status = 200
            board = _BOARD_PATH.fullmatch(path)
            share = _SHARE_PATH.fullmatch(path)
            if board or share or path.startswith("share/"):
                headers["X-Robots-Tag"] = "noindex"
            if share or path.startswith("share/"):
                headers["Referrer-Policy"] = "no-referrer"
            # Signed-out visitors get 404 HTML for a private board or a dead share link, so the
            # address looks the same as a missing project. Signed-in people still get the app:
            # members see the real board, and a stranger sees Request to join.
            if board is not None and session_user(db, request) is None:
                from ..services.projects import project_by_id
                from ..services.sharing import project_is_public

                project = project_by_id(db, int(board.group(1)))
                if project is None or not project_is_public(project):
                    status = 404
            elif share is not None or path.startswith("share/"):
                from ..services.sharing import project_by_share_code

                code = share.group(1) if share is not None else path.split("/", 1)[-1].rstrip("/")
                if project_by_share_code(db, code) is None:
                    status = 404
            return FileResponse(os.path.join(root, "index.html"), headers=headers, status_code=status)

    app.add_middleware(SessionMiddleware, key=secret_key)
    app.add_middleware(SecurityHeaders)
    app.add_middleware(TrunVersion)
    return app


_app: FastAPI | None = None


def __getattr__(name: str):
    """The module-level `app` uvicorn loads, built on first access so importing this module has no side effects."""
    global _app
    if name == "app":
        if _app is None:
            _app = create_app()
        return _app
    raise AttributeError(name)
