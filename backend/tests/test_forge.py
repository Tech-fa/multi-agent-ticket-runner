"""Ports of the "forge: ..." tests in tests/run.php (src/forge.php, src/bitbucket.php)."""

import base64
import json
import subprocess

import pytest

from ticket_runner.services.bitbucket import bb_auth_from_remote, bb_client, bb_parse_pr_url, bb_review_snapshot
from ticket_runner.services.forge import (
    forge_checkout_for_pr,
    forge_checkout_problem,
    forge_github_token,
    forge_kind,
    forge_pr_lookup,
    forge_pr_number,
    forge_redact,
    forge_with_github_token,
)
from ticket_runner.services.github import gh_token


def forge_temp_checkout(tmp_path, name: str, origin: str) -> str:
    d = tmp_path / ("ticket-runner-forge-" + name)
    d.mkdir()
    subprocess.run(["git", "-C", str(d), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(d), "remote", "add", "origin", origin], check=True)
    return str(d)


def test_forge_the_host_and_the_credentials_come_from_each_origin_url():
    assert forge_kind("https://x-token-auth:abc@bitbucket.org/smg/app.git") == "bitbucket", "bitbucket remote"
    assert forge_kind("git@github.com:o/r.git") == "github", "github ssh remote"
    assert forge_kind("https://bitbucket.org/smg/app/pull-requests/7") == "bitbucket", "bitbucket pr"
    assert forge_kind("https://gitlab.com/o/r.git") == "", "unknown host"
    assert bb_auth_from_remote("https://x-token-auth:tok%2Fen@bitbucket.org/smg/app.git") == "Bearer tok/en", "access token"
    assert bb_auth_from_remote("https://ali:app-pass@bitbucket.org/smg/app.git") == "Basic " + base64.b64encode(b"ali:app-pass").decode(), "app password"
    assert bb_auth_from_remote("https://ali@bitbucket.org/smg/app.git") is None and bb_auth_from_remote("git@bitbucket.org:smg/app.git") is None, "no credentials"
    assert forge_github_token("https://x-access-token:ghs_1@github.com/o/r.git") == "ghs_1", "github x-access-token"
    assert forge_github_token("https://ghp_2@github.com/o/r.git") == "ghp_2", "github token as user"
    assert forge_github_token("git@github.com:o/r.git") == "", "ssh has no token"
    assert forge_redact("fatal: https://x-token-auth:SECRET@bitbucket.org/smg/app.git denied") == "fatal: https://bitbucket.org/smg/app.git denied", "token not redacted"
    assert bb_parse_pr_url("https://bitbucket.org/smg/app/pull-requests/12/overview") == ["smg", "app", 12], "bitbucket pr with suffix"
    assert forge_pr_number("https://bitbucket.org/smg/app/pull-requests/12") == 12 and forge_pr_number("https://github.com/o/r/pull/3") == 3, "pr numbers"


def test_forge_a_token_in_a_github_origin_is_used_for_gh_then_gh_token_again(monkeypatch):
    monkeypatch.setenv("GH_TOKEN", "ghp_env")
    inside = forge_with_github_token("https://x-access-token:ghs_repo@github.com/o/r.git", gh_token)
    assert inside == "ghs_repo", "origin token not used: " + inside
    assert gh_token() == "ghp_env", "token override leaked out"
    assert forge_with_github_token("git@github.com:o/r.git", gh_token) == "ghp_env", "GH_TOKEN fallback missing"


def test_forge_each_pull_request_is_read_with_the_checkout_it_belongs_to(tmp_path):
    app = forge_temp_checkout(tmp_path, "app", "https://x-token-auth:APPTOKEN@bitbucket.org/smg/app.git")
    cy = forge_temp_checkout(tmp_path, "cy", "https://x-token-auth:CYTOKEN@bitbucket.org/smg/app-cypress.git")
    bare = forge_temp_checkout(tmp_path, "bare", "https://bitbucket.org/smg/other.git")
    assert forge_checkout_for_pr("https://bitbucket.org/SMG/App-Cypress/pull-requests/2", [app, cy]) == cy, "cypress checkout not matched"
    assert forge_checkout_for_pr("https://github.com/smg/app/pull/2", [app, cy]) is None, "other host matched"
    assert forge_checkout_problem(app) == "", "good checkout flagged"
    assert "without a token" in forge_checkout_problem(bare), "missing token not flagged"
    seen = []

    def http(method, url, auth, payload):
        seen.append(method + " " + url + " " + auth)
        return 200, {"state": "OPEN", "description": "## Testing\nnpx cypress run"}

    found = forge_pr_lookup("https://bitbucket.org/smg/app-cypress/pull-requests/2", [app, cy], http)
    assert found == {"state": "OPEN", "body": "## Testing\nnpx cypress run"}, "lookup result wrong"
    assert seen == ["GET https://api.bitbucket.org/2.0/repositories/smg/app-cypress/pullrequests/2 Bearer CYTOKEN"], "wrong request or token: " + " | ".join(seen)
    assert forge_pr_lookup("https://bitbucket.org/smg/other/pull-requests/1", [bare], http) is None, "read without a token"


def test_forge_a_bitbucket_review_becomes_the_same_snapshot_as_a_github_one():
    pages = {
        "/pullrequests/5": (200, {"state": "OPEN", "participants": [
            {"role": "REVIEWER", "approved": True, "state": "approved", "user": {"display_name": "Sara", "account_id": "a1"}},
        ]}),
        "/pullrequests/5/comments?pagelen=100": (200, {"values": [
            {"id": 11, "content": {"raw": "Rename this column."}, "created_on": "2026-12-09T10:00:00+00:00", "user": {"display_name": "Sara", "type": "user"}, "inline": {"path": "app/x.py"}, "links": {"html": {"href": "https://bitbucket.org/smg/app/pull-requests/5#comment-11"}}},
            {"id": 12, "content": {"raw": "Build passed"}, "created_on": "2026-12-09T10:01:00+00:00", "user": {"display_name": "CI", "type": "app_user"}},
            {"id": 13, "content": {"raw": "gone"}, "deleted": True, "created_on": "2026-12-09T10:02:00+00:00", "user": {"display_name": "Sara"}},
        ], "next": "https://api.bitbucket.org/2.0/repositories/smg/app/pullrequests/5/comments?page=2"}),
        "/pullrequests/5/comments?page=2": (200, {"values": [
            {"id": 14, "content": {"raw": "And add a test."}, "created_on": "2026-12-09T10:03:00+00:00", "user": {"display_name": "Omar"}},
        ]}),
    }

    def http(method, url, auth, payload):
        key = url[len("https://api.bitbucket.org/2.0/repositories/smg/app"):]
        return pages.get(key, (404, None))

    client = bb_client("Bearer t", http)
    with pytest.raises(RuntimeError) as e:
        client("GET", "https://evil.example/steal")
    assert "another host" in str(e.value), str(e.value)

    # The snapshot needs review_store_comment / merge_pr_comments / review_pull_accepted / review_verdict.
    review = pytest.importorskip("ticket_runner.services.review")
    snap = bb_review_snapshot(client, "https://bitbucket.org/smg/app/pull-requests/5")
    assert snap["state"] == "OPEN" and snap["review_decision"] == "APPROVED", "approval not read"
    ids = [c["id"] for c in snap["comments"]]
    assert ids == ["inline:11", "14"], "comments wrong: " + json.dumps(ids)
    assert snap["comments"][0]["kind"] == "inline" and snap["comments"][0]["author"] == "Sara", "inline comment shape"
    assert review.review_pull_accepted(snap), "approved bitbucket pr not accepted"

    pages["/pullrequests/5"] = (200, {"state": "OPEN", "participants": [
        {"approved": True, "state": "approved", "user": {"display_name": "Sara"}},
        {"approved": False, "state": "changes_requested", "participated_on": "2026-12-09T11:00:00+00:00", "user": {"display_name": "Omar", "account_id": "o2"}},
    ]})
    snap = bb_review_snapshot(client, "https://bitbucket.org/smg/app/pull-requests/5")
    assert snap["review_decision"] == "CHANGES_REQUESTED" and not review.review_pull_accepted(snap), "changes requested still accepted"
    verdict = review.review_verdict("2026-12-09T09:00:00+00:00", [], [snap])
    assert verdict["action"] == "todo", "changes requested did not send the ticket back: " + verdict["action"]
    pages["/pullrequests/5"] = (200, {"state": "DECLINED"})
    assert bb_review_snapshot(client, "https://bitbucket.org/smg/app/pull-requests/5")["state"] == "CLOSED", "declined is not closed"


def test_forge_pr_php_refuses_a_checkout_whose_origin_has_no_token_without_printing_the_url(tmp_path):
    # Function level: bin/pr.php prints "This checkout " + forge_checkout_problem(cwd) + "." and exits 1.
    d = forge_temp_checkout(tmp_path, "pr", "https://ali@bitbucket.org/smg/app.git")
    problem = forge_checkout_problem(d)
    assert "Bitbucket origin without a token" in problem, "unexpected: " + problem
    assert "ali@bitbucket.org" not in problem, "the origin URL was printed"
