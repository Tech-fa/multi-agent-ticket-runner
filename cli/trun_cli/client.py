"""The only way trun talks to the server.

Every request body is built here from fixed fields: there is no "send this dict" method, and no body has a
field for a GitHub token. As a second guard, every request (path, query and body) is scrubbed of the secrets
registered with the client (the trun token, the GitHub token, secret-looking job environment values, the commit
email) and of known secret shapes before it leaves, so even an agent that prints a secret into the chat log cannot send it.

Tests replace HTTP_FACTORY to serve the real backend app in-process.
"""

from __future__ import annotations

import json
import threading
from typing import Any, Callable
from urllib.parse import urlparse

import httpx

from . import __version__

REDACTED = "[redacted]"
HTTP_FACTORY: Callable[[str], httpx.Client] | None = None
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
MAX_DOWNLOAD_BYTES = 20 * 1024 * 1024


def server_url_problem(server: str, *, from_config: bool = False) -> str:
    """Why this server URL must not be used, or "" when it is https (or http on loopback)."""
    raw = (server or "").strip()
    parsed = urlparse(raw)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower().rstrip(".")
    if scheme == "https" and host:
        return ""
    if scheme == "http" and host in LOOPBACK_HOSTS:
        return ""
    if from_config and scheme == "http":
        https = "https://" + raw.split("://", 1)[-1]
        return f"{raw} uses http://. Log in again with https:// (`trun login {https}`)."
    if scheme == "http":
        return (f"{raw} uses http://. trun only talks to https:// servers, "
                "except localhost, 127.0.0.1 and ::1.")
    return f"{raw} is not an https:// server."


class ApiError(Exception):
    def __init__(self, status: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.data = data


class BudgetReached(ApiError):
    """POST /api/jobs/next answered 429 {reason: "budget"}: the user's token budget for this period is reached.
    budget is the server's budget status (GET /api/projects/{id}/budget)."""

    def __init__(self, message: str, budget: dict) -> None:
        super().__init__(429, message, {"reason": "budget", "budget": budget})
        self.budget = budget


class UpdateRequired(Exception):
    """The server needs a newer trun (it answered 426 {reason: "update"}). Not an ApiError on purpose: the places
    that retry on an ApiError must not swallow it. main() installs version from download and starts again."""

    def __init__(self, version: str, download: str, message: str = "", server: str = "") -> None:
        super().__init__(message or f"This server needs trun {version}.")
        self.version = version
        self.download = download
        self.server = server


def _default_http(server: str) -> httpx.Client:
    return httpx.Client(base_url=server, timeout=httpx.Timeout(120.0, connect=15.0),
                        headers={"User-Agent": "trun/" + __version__}, follow_redirects=False)


def usage_body(usage: dict | None) -> dict | None:
    """Only the usage fields the server knows. None when there is no usage to send."""
    if not usage or usage.get("source") not in ("measured", "self_reported"):
        return None
    out: dict[str, Any] = {k: int(usage.get(k) or 0) for k in
                           ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")}
    if usage.get("cost_usd") is not None:
        out["cost_usd"] = float(usage["cost_usd"])
    if usage.get("model"):
        out["model"] = str(usage["model"])[:100]
    out["source"] = usage["source"]
    return out


def _with_usage(body: dict, usage: dict | None) -> dict:
    cleaned = usage_body(usage)
    if cleaned:
        body["usage"] = cleaned
    return body


class Api:
    def __init__(self, server: str, token: str = "", http: httpx.Client | None = None) -> None:
        self.server = server.rstrip("/")
        problem = server_url_problem(self.server)
        if problem:
            raise ApiError(0, problem)
        self.token = token
        self._http = http
        self._secrets: set[str] = set()
        self._lock = threading.Lock()
        self.add_secret(token)
        # The trun version the server expects (its X-Trun-Version header), "" until a response said it.
        self.expected_version = ""

    # --- plumbing -------------------------------------------------------------------------------------------

    def add_secret(self, value: str) -> None:
        """Remove this value from every request. Short values would eat ordinary words, except an email address."""
        value = (value or "").strip()
        if len(value) >= 8 or "@" in value:
            with self._lock:
                self._secrets.add(value)

    def scrub(self, text: str) -> str:
        with self._lock:
            secrets = sorted(self._secrets, key=len, reverse=True)
        for s in secrets:
            if s in text:
                text = text.replace(s, REDACTED)
        from .log_scrub import scrub_secrets

        return scrub_secrets(text)

    def _scrub_json(self, value: Any) -> Any:
        """Scrub strings inside a request body before it is serialized, so a pattern cannot eat JSON syntax."""
        if isinstance(value, str):
            return self.scrub(value)
        if isinstance(value, list):
            return [self._scrub_json(item) for item in value]
        if isinstance(value, dict):
            return {key: self._scrub_json(item) for key, item in value.items()}
        return value

    @property
    def http(self) -> httpx.Client:
        if self._http is None:
            factory = HTTP_FACTORY or _default_http
            self._http = factory(self.server)
        return self._http

    def close(self) -> None:
        if self._http is not None:
            self._http.close()
            self._http = None

    def _request(self, method: str, path: str, body: dict | None = None, params: dict | None = None,
                 auth: bool = True, raw: bool = False, upload: tuple[str, str, str, dict] | None = None) -> Any:
        """upload: (form field, filename, file text, other form fields) sends multipart/form-data instead of JSON.
        The file text and the fields are scrubbed like any body."""
        path = self.scrub(path)
        headers = {"Accept": "application/json"}
        if auth:
            if not self.token:
                raise ApiError(401, "Not signed in. Run `trun login <server>` first.")
            headers["Authorization"] = "Bearer " + self.token
        content = None
        files = data = None
        if upload is not None:
            field, filename, text, fields = upload
            files = {field: (filename, self.scrub(text).encode("utf-8"), "application/json")}
            data = {k: self.scrub(str(v)) for k, v in fields.items()}
        elif body is not None:
            headers["Content-Type"] = "application/json"
            content = json.dumps(self._scrub_json(body)).encode("utf-8")
        if params:
            params = {k: self.scrub(str(v)) for k, v in params.items()}
        try:
            response = self.http.request(method, self.server + path, content=content, params=params, headers=headers,
                                         files=files, data=data)
        except httpx.HTTPError as e:
            raise ApiError(0, f"Could not reach {self.server}: {e}") from None
        expected = str(response.headers.get("x-trun-version") or "")
        if expected:
            self.expected_version = expected
        if response.status_code == 426:
            try:
                refusal = response.json() or {}
            except ValueError:
                refusal = {}
            if isinstance(refusal, dict) and refusal.get("reason") == "update":
                raise UpdateRequired(str(refusal.get("version") or expected), str(refusal.get("download") or ""),
                                     str(refusal.get("error") or ""), self.server)
        if raw:
            if response.status_code >= 400:
                message = ""
                try:
                    message = str((response.json() or {}).get("error") or "")
                except (ValueError, AttributeError):
                    pass
                raise ApiError(response.status_code, message or f"{method} {path} failed ({response.status_code}).")
            return response.content
        if response.status_code == 204:
            return None
        try:
            data = response.json() if response.content else {}
        except ValueError:
            data = {"error": response.text[:500]}
        if response.status_code >= 400:
            message = data.get("error") if isinstance(data, dict) else None
            raise ApiError(response.status_code, str(message or f"{method} {path} failed ({response.status_code})."), data)
        if isinstance(data, dict):
            data.setdefault("_status", response.status_code)
        return data

    # --- device login and tokens ----------------------------------------------------------------------------

    def device_start(self, machine: str) -> dict:
        return self._request("POST", "/api/device/start", {"machine": machine}, auth=False)

    def device_token(self, device_code: str) -> dict:
        return self._request("POST", "/api/device/token", {"device_code": device_code}, auth=False)

    def revoke_token(self, token_id: int) -> dict:
        return self._request("DELETE", f"/api/tokens/{int(token_id)}")

    def session(self) -> dict:
        return self._request("GET", "/api/session")

    # --- jobs -----------------------------------------------------------------------------------------------

    def download_cli(self, path: str) -> bytes:
        """The trun wheel the server serves (public, no token sent). Refuses redirects and files over 20 MB."""
        path = self.scrub(path)
        try:
            with self.http.stream("GET", self.server + path, headers={"Accept": "application/octet-stream"}) as response:
                if 300 <= response.status_code < 400:
                    raise ApiError(response.status_code, "The server redirected the download. Refusing it.")
                expected = str(response.headers.get("x-trun-version") or "")
                if expected:
                    self.expected_version = expected
                if response.status_code >= 400:
                    raise ApiError(response.status_code, f"GET {path} failed ({response.status_code}).")
                length = response.headers.get("content-length")
                if length:
                    try:
                        if int(length) > MAX_DOWNLOAD_BYTES:
                            raise ApiError(0, "The download is larger than 20 MB.")
                    except ValueError:
                        pass
                chunks: list[bytes] = []
                total = 0
                for chunk in response.iter_bytes():
                    total += len(chunk)
                    if total > MAX_DOWNLOAD_BYTES:
                        raise ApiError(0, "The download is larger than 20 MB.")
                    chunks.append(chunk)
                return b"".join(chunks)
        except ApiError:
            raise
        except httpx.HTTPError as e:
            raise ApiError(0, f"Could not reach {self.server}: {e}") from None

    def next_job(self, machine: str, agent: str, kinds: list[str] | None = None, project_id: int | None = None,
                 interactive: bool = False, can: list[str] | None = None, model: str = "",
                 review_model: str = "", usage_limit_until: str = "") -> dict | None:
        body: dict[str, Any] = {"machine": machine, "agent": agent}
        if can:
            body["can"] = [str(c) for c in can]  # reviews whose ticket needs these are offered too
        if interactive:
            body["interactive"] = True  # no supervising loop beats for it: the server gives it a longer lease
        if kinds is not None:
            body["kinds"] = [str(k) for k in kinds]
        if project_id is not None:
            body["project_id"] = int(project_id)
        if model:
            body["model"] = str(model)[:100]
        if review_model:
            body["review_model"] = str(review_model)[:100]
        if usage_limit_until:
            body["usage_limit_until"] = str(usage_limit_until)[:40]
        try:
            return self._request("POST", "/api/jobs/next", body)
        except ApiError as e:
            if e.status == 429 and isinstance(e.data, dict) and e.data.get("reason") == "budget":
                raise BudgetReached(e.message, dict(e.data.get("budget") or {})) from None
            raise

    def budget(self, project_id: int) -> dict | None:
        """The user's token budget for one project and this period's usage. None from a server without budgets (404)."""
        try:
            return self._request("GET", f"/api/projects/{int(project_id)}/budget")
        except ApiError as e:
            if e.status == 404:
                return None
            raise

    def github_token(self, run_id: str) -> dict:
        return self._request("POST", f"/api/jobs/{run_id}/github-token", {})

    def heartbeat(self, run_id: str, usage: dict | None = None) -> dict:
        return self._request("POST", f"/api/jobs/{run_id}/heartbeat", _with_usage({}, usage))

    def log(self, run_id: str, lines: list[str]) -> dict:
        raw = [str(x) for x in lines]
        if len(raw) <= 1:
            scrubbed = [self.scrub(line) for line in raw]
        else:
            # A private-key block spans lines; scrub the batch as one text, then split it back.
            scrubbed = self.scrub("\n".join(raw)).split("\n")
        return self._request("POST", f"/api/jobs/{run_id}/log", {"lines": scrubbed})

    def release(self, run_id: str, reason: str, usage: dict | None = None, usage_limit: bool = False) -> dict:
        body: dict[str, Any] = {"reason": str(reason)[:1000]}
        if usage_limit:
            body["usage_limit"] = True
        return self._request("POST", f"/api/jobs/{run_id}/release", _with_usage(body, usage))

    def final_usage(self, run_id: str, usage: dict | None) -> dict | None:
        body = _with_usage({}, usage)
        if "usage" not in body:
            return None
        return self._request("POST", f"/api/jobs/{run_id}/usage", body)

    def report_done(self, run_id: str, pr_urls: list[str], test_cmd: str, test_output: str = "",
                    usage: dict | None = None) -> dict:
        body = {"kind": "done", "pr_urls": [str(u) for u in pr_urls], "test_cmd": str(test_cmd),
                "test_output": str(test_output)[-16000:]}
        return self._request("POST", f"/api/jobs/{run_id}/report", _with_usage(body, usage))

    def report_need_help(self, run_id: str, note: str, usage: dict | None = None, *,
                         steps: str = "", reply: str = "", needs_person: bool = False) -> dict:
        body: dict[str, Any] = {"kind": "need_help", "note": str(note)[:4000]}
        if str(steps).strip() != "":
            body["steps"] = str(steps)[:4000]
        if str(reply).strip() != "":
            body["reply"] = str(reply)[:2000]
        if needs_person:
            body["needs_person"] = True
        return self._request("POST", f"/api/jobs/{run_id}/report", _with_usage(body, usage))

    def report_review(self, run_id: str, outcome: str, merged: bool = False, note: str = "",
                      usage: dict | None = None) -> dict:
        body = {"kind": "review", "outcome": str(outcome), "merged": bool(merged), "note": str(note)[:4000]}
        return self._request("POST", f"/api/jobs/{run_id}/report", _with_usage(body, usage))

    def report_draft(self, run_id: str, answer: Any, usage: dict | None = None) -> dict:
        if not isinstance(answer, (dict, str)):
            raise ValueError("The draft answer must be a JSON object or text.")
        return self._request("POST", f"/api/jobs/{run_id}/report", _with_usage({"kind": "draft", "answer": answer}, usage))

    def report_merge(self, run_id: str, merged: bool, error: str = "", usage: dict | None = None) -> dict:
        body = {"kind": "merge", "merged": bool(merged), "error": str(error)[:2000]}
        return self._request("POST", f"/api/jobs/{run_id}/report", _with_usage(body, usage))

    def my_runs(self) -> list[dict]:
        return list((self._request("GET", "/api/jobs/mine") or {}).get("runs") or [])

    def file_bytes(self, url: str) -> bytes:
        if not url.startswith("/api/files/"):
            raise ApiError(400, "Not a ticket file URL: " + url)
        return self._request("GET", url, raw=True)

    # --- projects, tickets, proposals -----------------------------------------------------------------------

    def projects(self) -> list[dict]:
        return list((self._request("GET", "/api/projects") or {}).get("projects") or [])

    def project(self, project_id: int) -> dict:
        """{project, documents, ...} (GET /api/projects/{id})."""
        return self._request("GET", f"/api/projects/{int(project_id)}")

    def create_project(self, name: str, github_repo: str = "", base_branch: str = "", key_prefix: str = "",
                       parallel: int | None = None, review_threshold: int | None = None,
                       auto_approve: bool | None = None, needs_design: bool = True) -> dict:
        """POST /api/projects (the admin). Empty or None fields are left out, so the server's defaults apply."""
        body: dict[str, Any] = {"name": str(name)}
        for field, value in (("github_repo", github_repo), ("base_branch", base_branch), ("key_prefix", key_prefix)):
            if value:
                body[field] = str(value)
        for field, number in (("parallel", parallel), ("review_threshold", review_threshold)):
            if number is not None:
                body[field] = int(number)
        if auto_approve is not None:
            body["auto_approve"] = bool(auto_approve)
        if not needs_design:
            body["needs_design"] = False
        return self._request("POST", "/api/projects", body)

    def requirements(self, project_id: int, kind: str = "", state: str = "") -> dict:
        """The requirement catalogue with coverage (GET /api/projects/{id}/requirements)."""
        params = {k: v for k, v in (("kind", kind), ("state", state)) if v}
        return self._request("GET", f"/api/projects/{int(project_id)}/requirements", params=params or None)

    def ticket(self, key: str) -> dict:
        return self._request("GET", f"/api/tickets/{key}")

    def ticket_form(self, project_id: int, bug_of: str = "") -> dict:
        params = {"bug_of": bug_of} if bug_of else None
        return self._request("GET", f"/api/projects/{int(project_id)}/ticket-form", params=params)

    def create_ticket(self, project_id: int, ticket_input: dict, reason: str = "", from_ticket: str = "") -> dict:
        body = _ticket_body(ticket_input, reason, from_ticket)
        return self._request("POST", f"/api/projects/{int(project_id)}/tickets", body)

    def edit_ticket(self, key: str, ticket_input: dict, reason: str = "", from_ticket: str = "") -> dict:
        return self._request("PUT", f"/api/tickets/{key}", _ticket_body(ticket_input, reason, from_ticket))

    def add_requirement(self, project_id: int, fields: dict, reason: str = "", from_ticket: str = "") -> dict:
        body = {k: str(fields.get(k) or "") for k in ("id", "area", "kind", "priority", "text", "source")}
        body.update(_why(reason, from_ticket))
        return self._request("POST", f"/api/projects/{int(project_id)}/requirements", body)

    def edit_requirement(self, project_id: int, rid: str, fields: dict, reason: str = "", from_ticket: str = "") -> dict:
        body = {k: str(fields.get(k) or "") for k in ("kind", "priority", "text", "source")}
        body.update(_why(reason, from_ticket))
        return self._request("PUT", f"/api/projects/{int(project_id)}/requirements/{rid}", body)

    def export_document(self, project_id: int, backlog: bool = False) -> bytes:
        """The project's requirements (or, with backlog, its whole backlog) as a work items JSON file."""
        return self._request("GET", f"/api/projects/{int(project_id)}/export/" + ("backlog" if backlog else "requirements"), raw=True)

    def import_document(self, project_id: int, filename: str, text: str, check: bool = False, reason: str = "") -> dict:
        """Import a work items or requirements-only file. check only reports what would change. A member's real
        import becomes a proposal."""
        fields = _why(reason, "")
        return self._request("POST", f"/api/projects/{int(project_id)}/import", params={"check": "1"} if check else None,
                             upload=("work_items", filename, text, fields))

    def export_files(self, project_id: int) -> list[dict]:
        return list((self._request("GET", f"/api/projects/{int(project_id)}/export") or {}).get("files") or [])


TICKET_FIELDS = (
    "summary", "description", "epic", "phase", "priority", "estimate", "max_minutes", "bug_of", "depends_on", "goal",
    "short_name", "why", "provides", "terms", "scope_in", "scope_out", "deliverables", "tools", "entities", "decisions",
    "looks", "checks", "dod", "requirements", "criteria", "metrics",
)


def _why(reason: str, from_ticket: str) -> dict:
    out = {}
    if reason:
        out["reason"] = str(reason)[:2000]
    if from_ticket:
        out["from_ticket"] = str(from_ticket)
    return out


def _ticket_body(ticket_input: dict, reason: str, from_ticket: str) -> dict:
    """TicketInput: only its known fields."""
    body: dict[str, Any] = {}
    for name in TICKET_FIELDS:
        if name not in ticket_input:
            continue
        value = ticket_input[name]
        if name in ("criteria", "metrics"):
            body[name] = [{str(k): str(v) for k, v in item.items()} for item in value or [] if isinstance(item, dict)]
        elif name == "depends_on":
            body[name] = [str(k) for k in value] if isinstance(value, list) else [s.strip() for s in str(value).split(",") if s.strip()]
        elif value is None:
            body[name] = ""
        else:
            body[name] = str(value)
    body.update(_why(reason, from_ticket))
    return body
