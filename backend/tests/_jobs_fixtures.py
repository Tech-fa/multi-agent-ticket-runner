"""Shared pieces of the jobs tests: people, a GitHub project, tickets, and the GitHub shapes the App reads.
GitHub is a FakeGitHub (never the network)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from _github_fixtures import FakeGitHub, make_client
from ticket_runner.config import now_iso
from ticket_runner.db import Connection, fetch_one

REPO = "acme/shop"
SHA = "a" * 40
T0 = datetime(2026, 12, 16, 10, 0, 0, tzinfo=timezone.utc)
SKILL = ".agents/skills/project/SKILL.md"
CONFIG_YML = f"""version: 1
skills:
  always: [AGENTS.md]
  when_relevant: [docs/style.md]
test: npm test
pull_request:
  required_sections: [Screenshots]
  skill_must_change: {SKILL}
review:
  merge_method: squash
"""
GOOD_BODY = ("Does the thing.\n\n## Testing\n\n`npm test`\n\n## Screenshots\n\nNone needed: no UI.\n"
             "\n## Knowledge\n\nThis change does not alter how the project behaves.\n")


def at(minutes: float = 0) -> datetime:
    return T0 + timedelta(minutes=minutes)


def user(db: Connection, login: str, gid: int, admin: bool = False) -> dict:
    db.execute("""INSERT INTO users (github_id, login, name, avatar_url, role, created_at)
                  VALUES (:g, :l, :l, :a, :r, :now)""",
               {"g": gid, "l": login, "a": f"https://avatars.githubusercontent.com/u/{gid}", "r": "admin" if admin else "user",
                "now": now_iso()})
    return fetch_one(db, "SELECT * FROM users WHERE login = :l", {"l": login})


def project(db: Connection, name: str = "Shop", repo: str = REPO, prefix: str = "S", parallel: int = 2,
            threshold: int = 3, runner_on: int = 1, installed: bool = True, config_error: str = "") -> int:
    from ticket_runner.services.project_config import config_json, parse_config

    cfg = "" if config_error else json.dumps(config_json(parse_config(CONFIG_YML)))
    cur = db.execute(
        """INSERT INTO projects (name, directory, base_branch, key_prefix, created_at, updated_at, github_repo,
              installation_id, runner_on, parallel, review_threshold, config_json, config_error)
           VALUES (:n, '', 'main', :p, :now, :now, :repo, :inst, :on, :par, :th, :cfg, :err) RETURNING id""",
        {"n": name, "p": prefix, "now": now_iso(), "repo": repo, "inst": 777 if installed else None, "on": runner_on,
         "par": parallel, "th": threshold, "cfg": cfg, "err": config_error},
    )
    return int(cur.fetchone()["id"])


def member(db: Connection, project_id: int, u: dict, role: str = "member", status: str = "approved") -> None:
    db.execute("""INSERT INTO project_members (project_id, user_id, role, status, requested_at)
                  VALUES (:p, :u, :r, :s, :now)""", {"p": project_id, "u": int(u["id"]), "r": role, "s": status, "now": now_iso()})


_seq = {"n": 0}


def ticket(db: Connection, project_id: int, key: str, status: str = "todo", **cols) -> dict:
    _seq["n"] += 1
    base = {"ticket_key": key, "summary": "Do " + key, "description": "Details of " + key, "status": status,
            "created_at": (datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=_seq["n"])).isoformat(), "updated_at": now_iso(), "project_id": project_id,
            "sort_order": _seq["n"]}
    base.update(cols)
    names = ", ".join(base)
    db.execute(f"INSERT INTO tickets ({names}) VALUES ({', '.join(':' + k for k in base)})", base)
    return row(db, key)


def row(db: Connection, key: str) -> dict:
    return fetch_one(db, "SELECT * FROM tickets WHERE ticket_key = :k", {"k": key})


def run(db: Connection, run_id: str) -> dict:
    return fetch_one(db, "SELECT * FROM job_runs WHERE id = :id", {"id": run_id})


def pr_obj(number: int = 5, ref: str = "S-1", sha: str = SHA, state: str = "open", merged: bool = False,
           body: str = GOOD_BODY, author: str = "alice", mergeable=True) -> dict:
    return {"number": number, "state": state, "merged": merged, "mergeable": mergeable, "body": body,
            "html_url": f"https://github.com/{REPO}/pull/{number}", "head": {"ref": ref, "sha": sha},
            "base": {"ref": "main"}, "user": {"login": author}}


def changed(*names: str, patch: str = "@@ -1,2 +1,3 @@\n a\n+b\n c") -> list[dict]:
    return [{"filename": n, "status": "modified", "patch": patch} for n in names]


def pr_routes(pr: dict, files: list[dict] | None = None, reviews: list[dict] | None = None, checks: list[dict] | None = None,
              comments: list[dict] | None = None) -> dict:
    n = pr["number"]
    sha = pr["head"]["sha"]
    return {
        f"GET /repos/{REPO}/pulls/{n}": pr,
        f"GET /repos/{REPO}/pulls/{n}/files": files if files is not None else changed("src/a.py", SKILL),
        f"GET /repos/{REPO}/pulls/{n}/reviews": reviews or [],
        f"GET /repos/{REPO}/pulls/{n}/comments": [],
        f"GET /repos/{REPO}/issues/{n}/comments": comments or [],
        f"GET /repos/{REPO}/commits/{sha}/check-runs": {"total_count": len(checks or []), "check_runs": checks or []},
        f"GET /repos/{REPO}/commits/{sha}/status": {"state": "pending", "sha": sha, "statuses": []},
    }


def review(login: str, state: str, when: str = "2026-12-16T10:05:00Z", rid: int = 1, sha: str = SHA, body: str = "") -> dict:
    return {"id": rid, "user": {"login": login, "type": "User"}, "state": state, "submitted_at": when, "commit_id": sha,
            "body": body, "html_url": f"https://github.com/{REPO}/pull/5#pullrequestreview-{rid}"}


def check(name: str, conclusion: str | None, status: str = "completed") -> dict:
    return {"name": name, "status": status, "conclusion": conclusion,
            "html_url": f"https://github.com/{REPO}/runs/{abs(hash(name)) % 1000}"}


def app(routes: dict | None = None):
    fake = FakeGitHub(routes or {})
    return make_client(fake), fake
