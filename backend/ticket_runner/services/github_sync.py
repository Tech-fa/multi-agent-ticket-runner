"""Keeping the server's picture of GitHub up to date: project repositories and their App installation,
webhook events, the pr_state cache, and the polling fallback the worker runs.

Everything here READS GitHub (through services.github_app) and writes only to the local database.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from ..config import now_iso
from ..db import Connection, fetch_all, fetch_one, lock, lock_project, transaction
from .github_app import GitHubApp, GitHubAppError, app_client, clean_github_repo, install_url, split_repo

DELIVERY_KEEP_DAYS = 7
CONFIG_STALE_MINUTES = 10
PR_STALE_MINUTES = 5
POLL_MAX_PRS = 50
REVIEW_THRESHOLD_MAX = 50

FAILED_CONCLUSIONS = {"failure", "timed_out", "cancelled", "action_required", "startup_failure"}
PASSED_CONCLUSIONS = {"success", "neutral", "skipped"}


def _ago(iso: str) -> float | None:
    """Seconds since an ISO time, or None when it is empty or unreadable."""
    if not iso:
        return None
    try:
        then = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return None
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - then).total_seconds()


# --- projects and their repository ----------------------------------------------------------------------

def projects_for_repo(db: Connection, repo: str) -> list[dict]:
    return fetch_all(db, "SELECT * FROM projects WHERE github_repo <> '' AND lower(github_repo) = lower(:r) ORDER BY id",
                     {"r": repo})


def check_repo_installed(client: GitHubApp | None, github_repo: str) -> int:
    """The installation id of the App on github_repo. Raises RepoNotInstalled (a ValueError) when it is not
    installed, and ValueError when the App is not configured."""
    if client is None:
        raise ValueError("The GitHub App is not configured on this server, so a repository cannot be linked yet. "
                         "See docs/github-app.md.")
    owner, name = split_repo(github_repo)
    try:
        found = client.find_installation(owner, name)
    except GitHubAppError as e:
        raise ValueError("Could not check the GitHub App on " + github_repo + ": " + str(e)) from None
    if found is None:
        raise RepoNotInstalled(github_repo)
    return int(found["id"])


class RepoNotInstalled(ValueError):
    def __init__(self, repo: str) -> None:
        self.repo = repo
        self.install_url = install_url()
        text = "The GitHub App is not installed on " + repo + "."
        if self.install_url:
            text += " Install it: " + self.install_url
        super().__init__(text)


def set_project_repo(db: Connection, project_id: int, github_repo: str, installation_id: int | None) -> None:
    """Link (or unlink, with '') a project to a repository. A new repository forgets the old config, skills and design page."""
    row = fetch_one(db, "SELECT github_repo FROM projects WHERE id = :id", {"id": project_id})
    if row is None:
        raise ValueError("That project does not exist.")
    changed = str(row["github_repo"] or "").lower() != github_repo.lower()
    with transaction(db):
        lock_project(db, project_id)
        db.execute("UPDATE projects SET github_repo = :r, installation_id = :i, updated_at = :now WHERE id = :id",
                   {"r": github_repo, "i": installation_id, "now": now_iso(), "id": project_id})
        if changed:
            db.execute("""UPDATE projects SET config_sha = '', config_json = '', config_error = '', config_warnings = '',
                           config_checked_at = '', default_branch = '', codeowners = '' WHERE id = :id""", {"id": project_id})
            db.execute("DELETE FROM project_skill_cache WHERE project_id = :id", {"id": project_id})
            db.execute("DELETE FROM project_knowledge_cache WHERE project_id = :id", {"id": project_id})
            db.execute("UPDATE projects SET knowledge_commit = '', knowledge_warnings = '' WHERE id = :id", {"id": project_id})
            db.execute("DELETE FROM project_design_cache WHERE project_id = :id", {"id": project_id})


def set_review_threshold(db: Connection, project_id: int, raw: str) -> None:
    raw = raw.strip()
    if re.fullmatch(r"[0-9]{1,3}", raw) is None or not 1 <= int(raw) <= REVIEW_THRESHOLD_MAX:
        raise ValueError(f"The review threshold must be a whole number from 1 to {REVIEW_THRESHOLD_MAX}.")
    db.execute("UPDATE projects SET review_threshold = :n, updated_at = :now WHERE id = :id",
               {"n": int(raw), "now": now_iso(), "id": project_id})


def backfill_repos(db: Connection) -> list[str]:
    """Fill github_repo from each project's local checkout origin (existing projects). Local git config only:
    no network. Returns one line per project looked at."""
    from .forge import forge_kind, forge_remote, forge_repo

    lines: list[str] = []
    for project in fetch_all(db, "SELECT id, name, directory, github_repo FROM projects ORDER BY id"):
        label = f"{project['id']} {project['name']}"
        if str(project["github_repo"] or "") != "":
            lines.append(label + ": already " + str(project["github_repo"]))
            continue
        directory = str(project["directory"] or "")
        remote = forge_remote(directory) if directory else None
        if remote is None:
            lines.append(label + ": skipped (no checkout with an origin)")
            continue
        parts = forge_repo(remote)
        if forge_kind(remote) != "github" or parts is None:
            lines.append(label + ": skipped (origin is not GitHub)")
            continue
        try:
            repo = clean_github_repo(parts[0] + "/" + parts[1])
        except ValueError:
            lines.append(label + ": skipped (origin is not owner/name)")
            continue
        db.execute("UPDATE projects SET github_repo = :r, updated_at = :now WHERE id = :id",
                   {"r": repo, "now": now_iso(), "id": int(project["id"])})
        lines.append(label + ": " + repo)
    return lines


# --- webhooks -------------------------------------------------------------------------------------------

def verify_signature(secret: str, body: bytes, header: str) -> bool:
    """X-Hub-Signature-256 = "sha256=" + HMAC-SHA256(secret, body), compared in constant time."""
    if secret == "" or not header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode("ascii"), header.strip().encode("ascii", "replace"))


def record_delivery(db: Connection, delivery_id: str, event: str) -> bool:
    """True the first time a delivery is seen. Deliveries older than DELIVERY_KEEP_DAYS are forgotten."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=DELIVERY_KEEP_DAYS)).replace(microsecond=0).isoformat()
    db.execute("DELETE FROM github_deliveries WHERE received_at < :cutoff", {"cutoff": cutoff})
    cur = db.execute("INSERT INTO github_deliveries (delivery_id, event, received_at) VALUES (:d, :e, :now) ON CONFLICT DO NOTHING",
                     {"d": delivery_id, "e": event, "now": now_iso()})
    return cur.rowcount == 1


def forget_delivery(db: Connection, delivery_id: str) -> None:
    db.execute("DELETE FROM github_deliveries WHERE delivery_id = :d", {"d": delivery_id})


def _repo_name(payload: dict) -> str:
    repo = payload.get("repository")
    return str(repo.get("full_name") or "") if isinstance(repo, dict) else ""


def handle_event(db: Connection, event: str, payload: dict, client: GitHubApp | None) -> str:
    """Apply one webhook event. Returns a short line saying what was done (or 'ignored')."""
    if not isinstance(payload, dict):
        return "ignored"
    if event == "installation":
        result = _on_installation(db, payload)
        if client is not None:
            from .knowledge import retry_pending_checks
            retry_pending_checks(db, client)
        return result
    if event == "installation_repositories":
        result = _on_installation_repositories(db, payload)
        if client is not None:
            from .knowledge import retry_pending_checks
            retry_pending_checks(db, client)
        return result
    if event == "push":
        return _on_push(db, payload, client)
    if event in ("pull_request", "pull_request_review"):
        return _on_pull_request(db, event, payload, client)
    if event in ("check_run", "check_suite", "status"):
        return _on_checks(db, event, payload, client)
    if event in ("issue_comment", "pull_request_review_comment"):
        return _on_comment(db, event, payload)
    return "ignored"


def _installation_id(payload: dict) -> int:
    inst = payload.get("installation")
    return int(inst.get("id") or 0) if isinstance(inst, dict) else 0


def _set_installation(db: Connection, repos: list[str], installation_id: int | None) -> int:
    n = 0
    for repo in repos:
        cur = db.execute("UPDATE projects SET installation_id = :i WHERE github_repo <> '' AND lower(github_repo) = lower(:r)",
                         {"i": installation_id, "r": repo})
        n += cur.rowcount
    return n


def _full_names(items: Any) -> list[str]:
    return [str(r["full_name"]) for r in (items or []) if isinstance(r, dict) and r.get("full_name")]


def _on_installation(db: Connection, payload: dict) -> str:
    action = str(payload.get("action") or "")
    inst_id = _installation_id(payload)
    if inst_id < 1:
        return "ignored"
    if action in ("deleted", "suspend"):
        cur = db.execute("UPDATE projects SET installation_id = NULL WHERE installation_id = :i", {"i": inst_id})
        return f"installation {action}: cleared {cur.rowcount}"
    if action in ("created", "unsuspend", "new_permissions_accepted"):
        n = _set_installation(db, _full_names(payload.get("repositories")), inst_id)
        inst = payload.get("installation") or {}
        account = (inst.get("account") or {}).get("login") if isinstance(inst, dict) else None
        if isinstance(inst, dict) and inst.get("repository_selection") == "all" and account:
            cur = db.execute("""UPDATE projects SET installation_id = :i
                               WHERE github_repo <> '' AND lower(github_repo) LIKE lower(:owner) || '/%'""",
                             {"i": inst_id, "owner": str(account)})
            n = max(n, cur.rowcount)
        return f"installation {action}: set {n}"
    return "ignored"


def _on_installation_repositories(db: Connection, payload: dict) -> str:
    inst_id = _installation_id(payload)
    added = _set_installation(db, _full_names(payload.get("repositories_added")), inst_id or None)
    removed = _set_installation(db, _full_names(payload.get("repositories_removed")), None)
    return f"installation repositories: set {added}, cleared {removed}"


def _on_push(db: Connection, payload: dict, client: GitHubApp | None) -> str:
    ref = str(payload.get("ref") or "")
    if not ref.startswith("refs/heads/"):
        return "ignored"
    branch = ref[len("refs/heads/"):]
    inst_id = _installation_id(payload)
    refreshed = 0
    for project in projects_for_repo(db, _repo_name(payload)):
        if inst_id > 0 and int(project.get("installation_id") or 0) != inst_id:
            db.execute("UPDATE projects SET installation_id = :i WHERE id = :id", {"i": inst_id, "id": int(project["id"])})
            project["installation_id"] = inst_id
        if str(project.get("base_branch") or "main") != branch:
            continue
        # GitHub waits only 10 s for the reply, and a refresh is several API calls. Mark the config stale;
        # the worker's next tick (poll_github) reads it again.
        db.execute("UPDATE projects SET config_checked_at = '' WHERE id = :id", {"id": int(project["id"])})
        refreshed += 1
    return f"push {branch}: marked {refreshed} for refresh"


# --- pr_state -------------------------------------------------------------------------------------------

def pr_state_row(db: Connection, repo: str, number: int, for_update: bool = False) -> dict | None:
    """The stored pull request. for_update (inside a transaction, for a read-modify-write): the pull request's
    advisory lock (it covers a row that does not exist yet) and the row locked FOR UPDATE, held to the commit."""
    sql = "SELECT * FROM pr_state WHERE repo = :r AND number = :n"
    if for_update and db.in_transaction:
        lock(db, "pr", repo.lower(), int(number))
        sql += " FOR UPDATE"
    row = fetch_one(db, sql, {"r": repo, "n": int(number)})
    if row is None:
        return None
    row["reviews"] = _loads(row.get("reviews"))
    row["checks"] = _loads(row.get("checks"))
    try:
        comments = json.loads(str(row.get("comments") or "[]"))
    except ValueError:
        comments = []
    row["comments"] = [c for c in comments if isinstance(c, dict)] if isinstance(comments, list) else []
    row["requested_reviewers"] = _loads_list(row.get("requested_reviewers"))
    row["files"] = [str(p) for p in _loads_list(row.get("files")) if str(p)]
    return row


def _loads(text: Any) -> dict:
    try:
        value = json.loads(text) if isinstance(text, str) and text else {}
    except ValueError:
        value = {}
    return value if isinstance(value, dict) else {}


def _loads_list(text: Any) -> list:
    if isinstance(text, list):
        return text
    try:
        value = json.loads(text) if isinstance(text, str) and text else []
    except ValueError:
        value = []
    return value if isinstance(value, list) else []


def _mergeable(value: Any) -> int | None:
    return None if value is None else (1 if value else 0)


def summarize_reviews(by_user: dict[str, dict]) -> dict:
    """{by_user: {login: {state, submitted_at, commit_id}}, approved: [logins], changes_requested: [logins]}.
    Only each reviewer's latest decisive review counts; COMMENTED never overrides a decision."""
    approved = sorted(u for u, r in by_user.items() if r.get("state") == "APPROVED")
    changes = sorted(u for u, r in by_user.items() if r.get("state") == "CHANGES_REQUESTED")
    return {"by_user": by_user, "approved": approved, "changes_requested": changes}


def _add_review(by_user: dict, review: dict) -> None:
    user = review.get("user") if isinstance(review.get("user"), dict) else {}
    login = str(user.get("login") or "")
    state = str(review.get("state") or "").upper()
    if login == "" or state == "":
        return
    if state == "PENDING":
        return
    prev = by_user.get(login)
    # A plain comment does not replace an approval or a change request.
    if state == "COMMENTED" and prev is not None and prev.get("state") in ("APPROVED", "CHANGES_REQUESTED"):
        return
    by_user[login] = {"state": state, "submitted_at": str(review.get("submitted_at") or ""),
                      "commit_id": str(review.get("commit_id") or ""),
                      "author_association": str(review.get("author_association") or review.get("authorAssociation") or "")}


def summarize_checks(runs: dict[str, str], urls: dict[str, str] | None = None) -> dict:
    """{total, pending, success, failure, names_failed, runs: {name: pending|success|failure}, urls: {name: url}}."""
    failed = sorted(n for n, s in runs.items() if s == "failure")
    return {"total": len(runs), "pending": sum(1 for s in runs.values() if s == "pending"),
            "success": sum(1 for s in runs.values() if s == "success"), "failure": len(failed),
            "names_failed": failed, "runs": runs,
            "urls": {n: u for n, u in (urls or {}).items() if n in runs and isinstance(u, str) and u.startswith("https://")}}


def comment_from_github(row: dict, kind: str) -> dict | None:
    """One pull request comment or review in the shape review.py stores on a ticket
    ({id, author, body, created_at, url, kind, state, bot, author_association}). None for something that is not one."""
    from .review import review_author_is_bot

    raw_id = row.get("id")
    if raw_id is None:
        return None
    user = row.get("user") if isinstance(row.get("user"), dict) else {}
    prefix = {"review": "review:", "inline": "inline:", "comment": "comment:"}[kind]
    return {
        "id": prefix + str(raw_id),
        "author": str(user.get("login") or ""),
        "body": str(row.get("body") or ""),
        "created_at": str((row.get("submitted_at") if kind == "review" else row.get("created_at")) or ""),
        "url": str(row.get("html_url") or ""),
        "kind": kind,
        "state": str(row.get("state") or "").upper() if kind == "review" else "",
        "bot": review_author_is_bot({"login": user.get("login"), "type": user.get("type")}),
        "author_association": str(row.get("author_association") or row.get("authorAssociation") or ""),
    }


def _note_ignored_comments(db: Connection, repo: str, number: int, comments: list[dict]) -> None:
    """Record comments that may not instruct an agent, once per ticket and comment id."""
    from .jobs import note_ignored_pr_comments

    note_ignored_pr_comments(db, repo, number, comments)


def merge_comments(old: list[dict], new: list[dict]) -> list[dict]:
    """Comments by id, the newest copy winning, in time order. At most 200 are kept."""
    by_id: dict[str, dict] = {}
    for c in list(old) + list(new):
        if isinstance(c, dict) and c.get("id"):
            by_id[str(c["id"])] = c
    rows = sorted(by_id.values(), key=lambda c: (str(c.get("created_at") or ""), str(c["id"])))
    return rows[-200:]


def check_run_state(run: dict) -> str:
    if str(run.get("status") or "") != "completed":
        return "pending"
    conclusion = str(run.get("conclusion") or "")
    if conclusion in PASSED_CONCLUSIONS:
        return "success"
    if conclusion in FAILED_CONCLUSIONS:
        return "failure"
    return "pending"


def status_state(state: str) -> str:
    return {"success": "success", "pending": "pending", "failure": "failure", "error": "failure"}.get(state, "pending")


def upsert_pr(db: Connection, repo: str, pr: dict) -> dict:
    """Store the fields of a GitHub pull request object. A new head sha starts with no checks."""
    number = int(pr.get("number") or 0)
    head = pr.get("head") if isinstance(pr.get("head"), dict) else {}
    user = pr.get("user") if isinstance(pr.get("user"), dict) else {}
    sha = str(head.get("sha") or "")
    gh_updated = str(pr.get("updated_at") or "")
    old = pr_state_row(db, repo, number, for_update=True)  # locked when the caller runs it in a transaction
    if old is not None and gh_updated != "" and str(old.get("gh_updated_at") or "") > gh_updated:
        return old  # an older snapshot delivered late: keep the newer state (GitHub's timestamps are ISO, UTC, Z)
    checks = old["checks"] if old is not None and old["head_sha"] == sha else summarize_checks({})
    reviews = old["reviews"] if old is not None else summarize_reviews({})
    mergeable_state = str(pr.get("mergeable_state") or "")
    if mergeable_state == "" and old is not None:
        mergeable_state = str(old.get("mergeable_state") or "")
    requested = requested_reviewers_from_pr(pr)
    if not requested and old is not None and "requested_reviewers" not in pr and "requested_teams" not in pr:
        requested = list(old.get("requested_reviewers") or [])
    review_decision = str(pr.get("review_decision") or pr.get("reviewDecision") or "")
    if review_decision == "" and old is not None:
        review_decision = str(old.get("review_decision") or "")
    files = old["files"] if old is not None else []
    db.execute(
        """INSERT INTO pr_state (repo, number, head_ref, head_sha, state, merged, mergeable, author_login, reviews, checks,
                                 updated_at, gh_updated_at, mergeable_state, review_decision, requested_reviewers, files)
         VALUES (:repo, :n, :ref, :sha, :state, :merged, :mergeable, :author, :reviews, :checks, :now, :gh,
                 :mstate, :decision, :requested, :files)
         ON CONFLICT(repo, number) DO UPDATE SET head_ref = excluded.head_ref, head_sha = excluded.head_sha,
            state = excluded.state, merged = excluded.merged, mergeable = excluded.mergeable,
            author_login = excluded.author_login, checks = excluded.checks, updated_at = excluded.updated_at,
            mergeable_state = excluded.mergeable_state, review_decision = excluded.review_decision,
            requested_reviewers = excluded.requested_reviewers,
            gh_updated_at = CASE WHEN excluded.gh_updated_at = '' THEN pr_state.gh_updated_at
                                 ELSE excluded.gh_updated_at END""",
        {"repo": repo, "n": number, "ref": str(head.get("ref") or ""), "sha": sha, "state": str(pr.get("state") or ""),
         "merged": 1 if pr.get("merged") or pr.get("merged_at") else 0, "mergeable": _mergeable(pr.get("mergeable")),
         "author": str(user.get("login") or ""), "reviews": json.dumps(reviews), "checks": json.dumps(checks), "now": now_iso(),
         "gh": gh_updated, "mstate": mergeable_state, "decision": review_decision,
         "requested": json.dumps(requested), "files": json.dumps(files)},
    )
    return pr_state_row(db, repo, number) or {}


def requested_reviewers_from_pr(pr: dict) -> list[str]:
    """Logins and team slugs GitHub lists as requested reviewers on a REST pull request object."""
    names: list[str] = []
    for user in pr.get("requested_reviewers") or []:
        login = str(user.get("login") or "") if isinstance(user, dict) else str(user or "")
        if login and login not in names:
            names.append(login)
    for team in pr.get("requested_teams") or []:
        if isinstance(team, dict):
            slug = str(team.get("slug") or team.get("name") or "")
        else:
            slug = str(team or "")
        if slug and slug not in names:
            names.append(slug)
    return names


def waiting_for_required_review(row: dict, ci_passed: bool) -> bool:
    """True when GitHub is waiting for a required review before the pull request can merge.

    GraphQL `reviewDecision` REVIEW_REQUIRED is enough. Otherwise REST `mergeable_state` `blocked` with CI
    passed and no changes requested."""
    mergeable_state = str(row.get("mergeable_state") or "").lower()
    # GitHub can merge: a stale REVIEW_REQUIRED from before the approval webhook must not keep waiting.
    if mergeable_state in ("clean", "unstable", "has_hooks"):
        return False
    decision = str(row.get("review_decision") or "").upper()
    if decision == "REVIEW_REQUIRED":
        return True
    if decision in ("APPROVED", "CHANGES_REQUESTED"):
        return False
    changes = (row.get("reviews") or {}).get("changes_requested") or []
    if changes:
        return False
    return mergeable_state == "blocked" and ci_passed


def _save_json(db: Connection, repo: str, number: int, field: str, value: dict) -> dict:
    db.execute(f"UPDATE pr_state SET {field} = :v, updated_at = :now WHERE repo = :r AND number = :n",
               {"v": json.dumps(value), "now": now_iso(), "r": repo, "n": int(number)})
    return pr_state_row(db, repo, number) or {}


def on_pr_state_changed(db: Connection, row: dict) -> None:
    """Called after every pr_state change: the CI gate and the review rules for the tickets of that pull
    request (services.jobs.on_pr_state_changed)."""
    from .jobs import on_pr_state_changed as gate

    gate(db, row)


def _on_pull_request(db: Connection, event: str, payload: dict, client: GitHubApp | None = None) -> str:
    repo = _repo_name(payload)
    pr = payload.get("pull_request")
    if repo == "" or not isinstance(pr, dict) or not projects_for_repo(db, repo):
        return "ignored"
    # Read-modify-write with the row locked (upsert_pr): concurrent deliveries for one pull request lose no update.
    with transaction(db):
        row = upsert_pr(db, repo, pr)
        if event == "pull_request_review" and isinstance(payload.get("review"), dict):
            by_user = dict((row.get("reviews") or {}).get("by_user") or {})
            review = dict(payload["review"])
            if str(payload.get("action") or "") == "dismissed":
                review["state"] = "DISMISSED"
            _add_review(by_user, review)
            row = _save_json(db, repo, int(row["number"]), "reviews", summarize_reviews(by_user))
            comment = comment_from_github(review, "review")
            if comment is not None and str(payload.get("action") or "") != "dismissed":
                row = _save_comments(db, repo, int(row["number"]), merge_comments(row.get("comments") or [], [comment]))
                _note_ignored_comments(db, repo, int(row["number"]), [comment])
    inst = _installation_id(payload)
    if client is not None and inst > 0:
        try:
            row = refresh_review_gate(db, client, repo, int(row["number"]), inst, pr)
        except GitHubAppError:
            pass
    if event == "pull_request_review":
        _mark_approval_reread(db, payload, row)
        row = pr_state_row(db, repo, int(row["number"])) or row
    on_pr_state_changed(db, row)
    return f"{event} #{row.get('number')}"


def _mark_approval_reread(db: Connection, payload: dict, row: dict) -> None:
    """After an approval, GitHub can still report REVIEW_REQUIRED for a short time. Ask the next poll to read again."""
    review = payload.get("review") if isinstance(payload.get("review"), dict) else {}
    if str(payload.get("action") or "") != "submitted":
        return
    if str(review.get("state") or "").lower() != "approved":
        return
    checks = row.get("checks") or {}
    ci_ok = int(checks.get("pending") or 0) == 0 and int(checks.get("failure") or 0) == 0
    soon = 1 if waiting_for_required_review(row, ci_ok) else 0
    db.execute("UPDATE pr_state SET reread_soon = :s WHERE repo = :r AND number = :n",
               {"s": soon, "r": str(row.get("repo") or ""), "n": int(row.get("number") or 0)})


def _save_comments(db: Connection, repo: str, number: int, comments: list[dict]) -> dict:
    db.execute("UPDATE pr_state SET comments = :v, updated_at = :now WHERE repo = :r AND number = :n",
               {"v": json.dumps(comments), "now": now_iso(), "r": repo, "n": int(number)})
    return pr_state_row(db, repo, number) or {}


def _on_comment(db: Connection, event: str, payload: dict) -> str:
    """issue_comment (on a pull request) and pull_request_review_comment: the comment is kept on the pull
    request's pr_state, for the review rules."""
    repo = _repo_name(payload)
    if repo == "" or not projects_for_repo(db, repo) or str(payload.get("action") or "") not in ("created", "edited"):
        return "ignored"
    if event == "issue_comment":
        issue = payload.get("issue") if isinstance(payload.get("issue"), dict) else {}
        if not isinstance(issue.get("pull_request"), dict):
            return "ignored"
        number, kind = int(issue.get("number") or 0), "comment"
    else:
        pr = payload.get("pull_request") if isinstance(payload.get("pull_request"), dict) else {}
        number, kind = int(pr.get("number") or 0), "inline"
    comment = comment_from_github(payload.get("comment") if isinstance(payload.get("comment"), dict) else {}, kind)
    if comment is None:
        return "ignored"
    with transaction(db):  # read-modify-write of the stored comments, the row locked
        row = pr_state_row(db, repo, number, for_update=True)
        if row is None:
            return "ignored"
        row = _save_comments(db, repo, number, merge_comments(row.get("comments") or [], [comment]))
    _note_ignored_comments(db, repo, number, [comment])
    on_pr_state_changed(db, row)
    return f"{event} #{number}"


def _check_targets(db: Connection, repo: str, sha: str, prs: Any) -> list[int]:
    numbers = {int(p["number"]) for p in (prs or []) if isinstance(p, dict) and isinstance(p.get("number"), int)}
    for row in fetch_all(db, "SELECT number FROM pr_state WHERE repo = :r AND head_sha = :sha", {"r": repo, "sha": sha}):
        numbers.add(int(row["number"]))
    return sorted(numbers)


def _on_checks(db: Connection, event: str, payload: dict, client: GitHubApp | None) -> str:
    repo = _repo_name(payload)
    if repo == "" or not projects_for_repo(db, repo):
        return "ignored"
    url: dict[str, str] = {}
    if event == "check_run":
        run = payload.get("check_run") if isinstance(payload.get("check_run"), dict) else {}
        sha, prs = str(run.get("head_sha") or ""), run.get("pull_requests")
        update: dict[str, str] | None = {str(run.get("name") or "check"): check_run_state(run)}
        url = {str(run.get("name") or "check"): str(run.get("html_url") or "")}
    elif event == "status":
        sha, prs = str(payload.get("sha") or ""), None
        update = {str(payload.get("context") or "status"): status_state(str(payload.get("state") or ""))}
        url = {str(payload.get("context") or "status"): str(payload.get("target_url") or "")}
    else:
        suite = payload.get("check_suite") if isinstance(payload.get("check_suite"), dict) else {}
        sha, prs = str(suite.get("head_sha") or ""), suite.get("pull_requests")
        update = None  # a suite says nothing per check: read them all again when we can
    done = 0
    for number in _check_targets(db, repo, sha, prs):
        if update is not None:
            # Many check_run events for one commit arrive together: merge each into the stored set under the
            # row locked (FOR UPDATE), or two deliveries read the same set and the second write drops the first's result.
            with transaction(db):
                row = pr_state_row(db, repo, number, for_update=True)
                if row is None or row["head_sha"] != sha:
                    continue  # unknown pull request, or checks of an older commit
                runs = dict((row.get("checks") or {}).get("runs") or {})
                runs.update(update)
                urls = dict((row.get("checks") or {}).get("urls") or {})
                urls.update(url)
                row = _save_json(db, repo, number, "checks", summarize_checks(runs, urls))
            on_pr_state_changed(db, row)
            done += 1
            continue
        row = pr_state_row(db, repo, number)
        if row is None or row["head_sha"] != sha:
            continue  # unknown pull request, or checks of an older commit
        if client is not None:
            row = refresh_checks(db, client, repo, number, sha, _installation_for(db, repo, payload))
        on_pr_state_changed(db, row)
        done += 1
    return f"{event}: {done} pull request(s)"


def _installation_for(db: Connection, repo: str, payload: dict | None = None) -> int:
    inst = _installation_id(payload or {})
    if inst > 0:
        return inst
    for p in projects_for_repo(db, repo):
        if int(p.get("installation_id") or 0) > 0:
            return int(p["installation_id"])
    return 0


def refresh_checks(db: Connection, client: GitHubApp, repo: str, number: int, sha: str, installation_id: int) -> dict:
    """Read every check run and commit status of sha and store the summary."""
    owner, name = split_repo(repo)
    runs: dict[str, str] = {}
    urls: dict[str, str] = {}
    for run in client.check_runs(installation_id, owner, name, sha):
        runs[str(run.get("name") or "check")] = check_run_state(run)
        urls[str(run.get("name") or "check")] = str(run.get("html_url") or "")
    for status in client.combined_status(installation_id, owner, name, sha)["statuses"]:
        runs[str(status.get("context") or "status")] = status_state(str(status.get("state") or ""))
        urls[str(status.get("context") or "status")] = str(status.get("target_url") or "")
    return _save_json(db, repo, number, "checks", summarize_checks(runs, urls))


def refresh_pr(db: Connection, client: GitHubApp, repo: str, number: int, installation_id: int) -> dict | None:
    """Read a pull request, its reviews and its checks from GitHub and store them. None when it is gone."""
    owner, name = split_repo(repo)
    pr = client.pull_request(installation_id, owner, name, number)
    if pr is None:
        return None
    row = upsert_pr(db, repo, pr)
    by_user: dict[str, dict] = {}
    comments: list[dict] = []
    for review in client.pull_request_reviews(installation_id, owner, name, number):
        _add_review(by_user, review)
        comment = comment_from_github(review, "review")
        if comment is not None:
            comments.append(comment)
    row = _save_json(db, repo, number, "reviews", summarize_reviews(by_user))
    try:
        comments += [c for c in (comment_from_github(r, "inline") for r in
                                 client.pull_request_review_comments(installation_id, owner, name, number)) if c]
        comments += [c for c in (comment_from_github(r, "comment") for r in
                                 client.issue_comments(installation_id, owner, name, number)) if c]
    except GitHubAppError:
        pass  # the comments stay as the webhooks left them
    row = _save_comments(db, repo, number, merge_comments(row.get("comments") or [], comments))
    _note_ignored_comments(db, repo, number, comments)
    row = refresh_review_gate(db, client, repo, number, installation_id, pr)
    if row.get("head_sha"):
        row = refresh_checks(db, client, repo, number, str(row["head_sha"]), installation_id)
    on_pr_state_changed(db, row)
    return row


def refresh_review_gate(db: Connection, client: GitHubApp, repo: str, number: int, installation_id: int,
                        pr: dict | None = None) -> dict:
    """Store GraphQL reviewDecision, requested reviewers, and the pull request's changed files."""
    owner, name = split_repo(repo)
    old = pr_state_row(db, repo, number)
    decision = str((old or {}).get("review_decision") or "")
    if pr is not None and ("requested_reviewers" in pr or "requested_teams" in pr):
        requested = requested_reviewers_from_pr(pr)
    else:
        requested = list((old or {}).get("requested_reviewers") or [])
    try:
        gate = client.pull_request_review_decision(installation_id, owner, name, number)
        decision = str(gate.get("review_decision") or "")
        requested = [str(n) for n in (gate.get("requested_reviewers") or []) if str(n)]
    except (GitHubAppError, AttributeError):
        pass
    files: list[str] = []
    try:
        files = [str(f.get("filename") or "") for f in client.pull_request_files(installation_id, owner, name, number)
                 if isinstance(f, dict) and f.get("filename")]
    except GitHubAppError:
        old = pr_state_row(db, repo, number)
        files = list((old or {}).get("files") or [])
    db.execute(
        """UPDATE pr_state SET review_decision = :d, requested_reviewers = :r, files = :f, updated_at = :now
           WHERE repo = :repo AND number = :n""",
        {"d": decision, "r": json.dumps(requested), "f": json.dumps(files), "now": now_iso(),
         "repo": repo, "n": int(number)},
    )
    return pr_state_row(db, repo, number) or {}


# --- polling fallback -----------------------------------------------------------------------------------

_PR_URL = re.compile(r"https://github\.com/([^/\s]+/[^/\s]+)/pull/(\d+)", re.I)


def tracked_prs(db: Connection) -> list[tuple[str, int, int]]:
    """(repo, number, installation_id) of every pull request on a ticket that is not done, whose repository
    is a project's repository with the App installed."""
    repos = {str(p["github_repo"]).lower(): (str(p["github_repo"]), int(p["installation_id"] or 0))
             for p in fetch_all(db, "SELECT github_repo, installation_id FROM projects WHERE github_repo <> ''")}
    out: dict[tuple[str, int], int] = {}
    for t in fetch_all(db, "SELECT pr_urls FROM tickets WHERE pr_urls <> '' AND status <> 'done'"):
        for m in _PR_URL.finditer(str(t["pr_urls"])):
            known = repos.get(m.group(1).lower())
            if known is not None and known[1] > 0:
                out[(known[0], int(m.group(2)))] = known[1]
    return [(r, n, i) for (r, n), i in out.items()]


def poll_github(db: Connection, client: GitHubApp | None) -> str:
    """The fallback for missed webhooks: refresh stale project configs (older than CONFIG_STALE_MINUTES) and
    the pr_state of tracked pull requests (older than PR_STALE_MINUTES). A pull request marked reread_soon
    (an approval webhook that still left it waiting) is read on this tick, not after 5 minutes. Skipped without an App."""
    from .project_config import refresh_project_config

    if client is None:
        return ""
    configs = 0
    problems: list[str] = []
    for project in fetch_all(db, "SELECT * FROM projects WHERE github_repo <> '' ORDER BY id"):
        age = _ago(str(project.get("config_checked_at") or ""))
        if age is not None and age < CONFIG_STALE_MINUTES * 60:
            continue
        try:
            refresh_project_config(db, project, client)
            configs += 1
        except (GitHubAppError, ValueError) as e:
            problems.append(str(e))
    from .knowledge import retry_pending_checks

    try:
        retry_pending_checks(db, client)
    except (GitHubAppError, ValueError) as e:
        problems.append(str(e))
    prs = 0
    for repo, number, inst in tracked_prs(db)[:POLL_MAX_PRS]:
        row = fetch_one(db, "SELECT updated_at, reread_soon FROM pr_state WHERE repo = :r AND number = :n",
                        {"r": repo, "n": number})
        soon = int((row or {}).get("reread_soon") or 0) == 1
        age = _ago(str(row["updated_at"])) if row else None
        if not soon and age is not None and age < PR_STALE_MINUTES * 60:
            continue
        try:
            refresh_pr(db, client, repo, number, inst)
            if soon:
                db.execute("UPDATE pr_state SET reread_soon = 0 WHERE repo = :r AND number = :n",
                           {"r": repo, "n": number})
            prs += 1
        except GitHubAppError as e:
            problems.append(str(e))
    if configs == 0 and prs == 0 and not problems:
        return ""
    line = f"github: {configs} config(s), {prs} pull request(s)"
    return line + ("; " + "; ".join(problems[:3]) if problems else "")


def tick_github(db: Connection) -> str:
    """The worker's GitHub step: poll_github with the App from the environment ('' when not configured)."""
    client = app_client()
    if client is None:
        return ""
    with client:
        return poll_github(db, client)
