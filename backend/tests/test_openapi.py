"""The OpenAPI document (/api/openapi.json) and Swagger UI (/api/docs), and the GitHub project create of
POST /api/projects."""

from __future__ import annotations

import re
from pathlib import Path

from _api_fixtures import client, env, login_as, new_client, sign_in  # noqa: F401
from _github_fixtures import app_env, repo_routes  # noqa: F401

def _doc(client) -> dict:  # noqa: F811
    r = client.get("/api/openapi.json")
    assert r.status_code == 200, r.text
    return r.json()


def _body_schema(doc: dict, path: str, method: str = "post") -> dict:
    body = doc["paths"][path][method]["requestBody"]
    ref = body["content"]["application/json"]["schema"]["$ref"]
    assert ref.startswith("#/components/schemas/")
    return doc["components"]["schemas"][ref.rsplit("/", 1)[1]]


def test_project_create_and_requirement_add_have_request_schemas(client):  # noqa: F811
    doc = _doc(client)
    create = _body_schema(doc, "/api/projects")
    assert create["required"] == ["name"]
    for field in ("name", "github_repo", "base_branch", "key_prefix", "parallel", "review_threshold", "auto_approve"):
        assert field in create["properties"], field
    for legacy in ("directory", "checkout_skill", "cypress_directory"):
        assert create["properties"][legacy].get("deprecated") is True, legacy

    req = _body_schema(doc, "/api/projects/{project_id}/requirements")
    assert set(req["required"]) == {"kind", "text"}
    assert req["properties"]["kind"]["enum"] == ["functional", "non-functional", "business", "constraint", "interface",
                                                 "data", "transition"]
    priority = req["properties"]["priority"]["anyOf"][0]
    assert priority["enum"] == ["must", "should", "could", ""]

    # Responses: the created project, and a member's 202 proposal.
    op = doc["paths"]["/api/projects"]["post"]
    assert "201" in op["responses"] and op["responses"]["400"]["content"]["application/json"]["schema"]["$ref"].endswith("/RepoNotInstalledOut")
    req_op = doc["paths"]["/api/projects/{project_id}/requirements"]["post"]
    assert {"201", "202", "400", "401", "403", "404"} <= set(req_op["responses"])


def test_every_route_has_its_own_summary_and_auth_is_documented(client):  # noqa: F811
    doc = _doc(client)
    assert "## Errors" in doc["info"]["description"] and "429" in doc["info"]["description"]
    assert doc["security"] == [{"bearer": []}, {"cookie": []}]
    assert set(doc["components"]["securitySchemes"]) == {"bearer", "cookie"}
    missing = []
    for path, ops in doc["paths"].items():
        for method, op in ops.items():
            # FastAPI's fallback summary is the function name in title case: an explicit one differs.
            fallback = op["operationId"].split("_api_")[0].replace("_", " ").title()
            if not op.get("summary") or op["summary"] == fallback:
                missing.append(f"{method.upper()} {path}")
            if "security" not in op:
                assert "**Auth:**" in op.get("description", ""), f"{method.upper()} {path}"
    assert missing == []
    assert doc["paths"]["/api/session"]["get"]["security"] == []
    assert doc["paths"]["/api/device/start"]["post"]["security"] == []
    assert "security" not in doc["paths"]["/api/projects"]["post"]  # the document's default: signed in
    assert "any signed-in user" in doc["paths"]["/api/projects"]["post"]["description"]


def test_docs_page_is_public_with_its_own_csp(client):  # noqa: F811
    r = client.get("/api/docs")
    assert r.status_code == 200 and "swagger-ui" in r.text
    csp = r.headers["content-security-policy"]
    assert "https://cdn.jsdelivr.net" in csp and "'sha256-" in csp and "'unsafe-eval'" not in csp


def test_responses_are_unchanged_by_the_documented_models(client):  # noqa: F811
    """A response model only documents: the handler's JSON goes out as it is (no field dropped or added)."""
    h = sign_in(client)
    r = client.post("/api/projects", json={"name": "Shop", "key_prefix": "S"}, headers=h)
    assert r.status_code == 201
    project = r.json()["project"]
    assert project["directory"] == "" and project["role"] == "admin" and "hue" in project
    pid = project["id"]
    r = client.post(f"/api/projects/{pid}/requirements", json={"kind": "functional", "text": "Pay by card."}, headers=h)
    assert r.status_code == 201 and r.json() == {"id": "FR-01", "notice": "Added FR-01."}


def test_create_a_github_project_with_every_setting(client, app_env):  # noqa: F811
    app_env.routes.update(repo_routes("acme/shop", {"ticket-runner.yml": "version: 1\ntest: npm test\n"}))
    h = sign_in(client)
    r = client.post("/api/projects", json={"name": "Shop", "github_repo": "acme/shop", "base_branch": "develop",
                                           "key_prefix": "SH", "parallel": 3, "review_threshold": 5,
                                           "auto_approve": True, "human_interview": True, "testing_branch": "testing"}, headers=h)
    assert r.status_code == 201, r.text
    p = r.json()["project"]
    assert (p["github_repo"], p["installed"], p["base_branch"], p["key_prefix"], p["parallel"], p["review_threshold"],
            p["auto_approve"]) == ("acme/shop", True, "develop", "SH", 3, 5, True)
    assert p["human_interview"] is True and p["testing_branch"] == "testing"
    assert p["directory"] == "" and p["role"] == "admin"


def test_a_bad_setting_creates_nothing_and_asks_github_nothing(client, app_env):  # noqa: F811
    app_env.routes.update(repo_routes("acme/shop"))
    h = sign_in(client)
    for body, words in (({"parallel": 9}, "1 to 8"), ({"review_threshold": 0}, "review threshold"),
                        ({"key_prefix": "1x"}, "Ticket prefix"), ({"name": ""}, "name of 1 to 80")):
        r = client.post("/api/projects", json={"name": "Shop", "github_repo": "acme/shop", **body}, headers=h)
        assert r.status_code == 400 and words in r.json()["error"], (body, r.text)
    assert client.get("/api/projects").json()["projects"] == []
    assert app_env.paths() == []


def test_a_project_without_a_repository_is_the_admins(client, monkeypatch):  # noqa: F811
    other = new_client(client)
    oh = login_as(other, monkeypatch, "pat", 42)
    r = other.post("/api/projects", json={"name": "Mine"}, headers=oh)
    assert r.status_code == 400 and "write access" in r.json()["error"]


# --- docs/getting-started.md -------------------------------------------------------------------------------------

GUIDE = Path(__file__).resolve().parents[2] / "docs" / "getting-started.md"
NOT_IN_SCHEMA = {("GET", "/api/health")}


def _curl_calls(text: str) -> list[tuple[str, str]]:
    """(method, path) of every curl in the guide (a line continued with \\ counts as one)."""
    calls = []
    for command in re.findall(r"curl -s[^\n]*(?:\\\n[^\n]*)*", text):
        url = re.search(r"\$TR(/api/[^\s\"?']*)", command)
        assert url, command
        method = re.search(r"-X (\w+)", command)
        calls.append((method.group(1) if method else ("POST" if " -F " in command else "GET"), url.group(1)))
    return calls


def _matches(template: str, path: str) -> bool:
    pattern = "^" + re.sub(r"\\\{[^}]+\\\}", "[^/]+", re.escape(template)) + "$"
    return re.match(pattern, path) is not None


def test_every_curl_in_the_getting_started_guide_is_a_real_endpoint(client):  # noqa: F811
    doc = _doc(client)
    calls = _curl_calls(GUIDE.read_text(encoding="utf-8"))
    assert len(calls) > 30
    wrong = [(m, p) for m, p in calls if (m, p) not in NOT_IN_SCHEMA
             and not any(_matches(t, p) and m.lower() in ops for t, ops in doc["paths"].items())]
    assert wrong == []


def test_the_guide_requirements_file_imports(client):  # noqa: F811
    text = GUIDE.read_text(encoding="utf-8")
    block = re.search(r"<!-- requirements-example[^>]*-->\n```json\n(.*?)```", text, flags=re.S).group(1)
    h = sign_in(client)
    pid = client.post("/api/projects", json={"name": "Shop"}, headers=h).json()["project"]["id"]
    r = client.post(f"/api/projects/{pid}/import", files={"work_items": ("requirements.json", block.encode(), "application/json")},
                    headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["result"]["requirements"]["added"] == ["FR-PAY-01", "FR-PAY-02", "NFR-PERF-01"]
