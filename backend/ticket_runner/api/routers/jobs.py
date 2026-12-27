"""The jobs API: how `trun` on someone's machine takes work, keeps its lease, streams its log and reports.

Every route needs a login (a bearer API token, or the cookie session with CSRF). A run belongs to the user who
took it: anyone else gets 404. See docs/agents-protocol.md.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import Response

from ...db import Connection
from ..deps import SIGNED_IN, ApiError, Db, ok, user_of
from ..forms import read_body, text
from ..openapi import ANY, OWNER, SIGNED_IN_ERRORS, describe, errors
from .. import schemas as s
from ..schemas import json_body

router = APIRouter(prefix="/api", tags=["jobs"], dependencies=SIGNED_IN, responses=SIGNED_IN_ERRORS)

ENDED_409 = errors(409)
RUN = " The run must be yours (404 otherwise); a run that already ended is 409."


def _call(fn, *args, **kwargs) -> Any:
    """Run a jobs service call and map its errors: not yours 404, forbidden 403, ended 409, bad input 400."""
    from ...services.jobs import JobEnded, JobForbidden, JobNotFound

    try:
        return fn(*args, **kwargs)
    except JobNotFound as e:
        raise ApiError(404, str(e)) from None
    except JobForbidden as e:
        raise ApiError(403, str(e)) from None
    except JobEnded as e:
        raise ApiError(409, str(e)) from None


def _budget_reached(e: Any) -> Response:
    """429: the budget is a quota, and a client that knows nothing of budgets shows the error and backs off."""
    reset = datetime.fromisoformat(str(e.status["resets_at"]))
    wait = max(1, int((reset - datetime.now(timezone.utc)).total_seconds()))
    response = ok({"error": str(e), "reason": "budget", "budget": e.status}, 429)
    response.headers["Retry-After"] = str(wait)
    return response


def _usage(body: dict) -> Any:
    return body.get("usage")


@router.post("/jobs/next", summary="Take the next job", response_model=s.JobOut, openapi_extra=json_body(s.JobsNextIn),
             responses={204: {"description": "Nothing to do now."},
                        429: {"model": s.BudgetReachedOut, "description": "Your token budget for this period is reached "
                                                                          "(Retry-After says when it resets)."}},
             description=describe(ANY, """\
What `trun work` calls. One job from the projects you are an approved member of (or only project_id), with a
lease you keep with heartbeats: a merge first (no agent needed), then reviews and implementations taking turns
(reviews first when review_threshold of them wait), and a draft when there is neither. Two agents never get the
same job. 204 when there is nothing to do. When your token budget is reached only merges are handed out (else
429). See docs/agents-protocol.md."""))
async def jobs_next(request: Request, db: Connection = Db):
    """{machine, agent, kinds?, project_id?, interactive?, can?, model?, review_model?, usage_limit_until?} -> 200 job,
    or 204 when there is nothing to do, or 429 {error, reason: "budget", budget} (with Retry-After) when the user's
    token budget is reached and there is no merge job (merges use no tokens). usage_limit_until is the local reset
    time of this agent's own usage limit; the board shows the machine as waiting until then."""
    from ...services.jobs import KINDS, BudgetExceeded, next_job

    body, _ = await read_body(request)
    kinds = body.get("kinds")
    if kinds is not None and (not isinstance(kinds, list) or not all(isinstance(k, str) for k in kinds)):
        raise ValueError("kinds must be a list of implement, review, draft, merge.")
    project_id = body.get("project_id")
    if project_id is not None and (isinstance(project_id, bool) or not isinstance(project_id, int)):
        raise ValueError("project_id must be a number.")
    interactive = body.get("interactive", False)
    if not isinstance(interactive, bool):
        raise ValueError("interactive must be true or false.")
    can = body.get("can")
    if can is not None and (not isinstance(can, list) or not all(isinstance(c, str) for c in can)):
        raise ValueError("can must be a list such as [\"browser\"].")
    try:
        job = _call(next_job, db, user_of(request), text(body, "machine"), text(body, "agent"),
                    kinds if kinds is not None else KINDS, project_id, None, interactive, can,
                    text(body, "model"), text(body, "review_model"), text(body, "usage_limit_until"))
    except BudgetExceeded as e:
        return _budget_reached(e)
    if job is None:
        return Response(status_code=204)
    return ok(job)


@router.post("/jobs/{run_id}/github-token", summary="A short-lived GitHub token for this job",
             responses={**ENDED_409, 409: {"description": "The run ended, or the App may only read (reason app_read_only)."},
                        429: {"description": "A token was already issued for this run in the last 5 minutes."}},
             description=describe(ANY + RUN, """\
A GitHub App installation token for this job's repository only, gone within the hour. `{token, expires_at}`.
When the installation may only read, 409 `{error, reason: "app_read_only"}`. The token is never stored and
never written to the ticket history."""))
def jobs_github_token(run_id: str, request: Request, db: Connection = Db):
    from ...services.jobs import AppReadOnly, TokenRateLimited, github_token

    try:
        return ok(_call(github_token, db, user_of(request), run_id))
    except AppReadOnly as e:
        return ok({"error": str(e), "reason": "app_read_only"}, 409)
    except TokenRateLimited as e:
        return ok({"error": str(e), "reason": "rate_limit"}, 429)


@router.post("/jobs/{run_id}/heartbeat", summary="Keep a job's lease", response_model=s.LeaseOut,
             openapi_extra=json_body(s.UsageBody, required=False), responses=ENDED_409,
             description=describe(ANY + RUN, "Extends the lease. May carry the usage so far."))
async def jobs_heartbeat(run_id: str, request: Request, db: Connection = Db):
    from ...services.jobs import heartbeat

    body, _ = await read_body(request)
    return ok(_call(heartbeat, db, user_of(request), run_id, _usage(body)))


@router.post("/jobs/{run_id}/log", summary="Append to a job's log", response_model=s.LogOut,
             openapi_extra=json_body(s.LogIn), responses=ENDED_409, description=describe(ANY + RUN))
async def jobs_log(run_id: str, request: Request, db: Connection = Db):
    from ...services.jobs import append_log

    body, _ = await read_body(request)
    return ok(_call(append_log, db, user_of(request), run_id, body.get("lines")))


@router.post("/jobs/{run_id}/usage", summary="Send a job's final token usage", response_model=s.UsageOut,
             openapi_extra=json_body(s.UsageBody),
             description=describe(ANY + " The run must be yours.", "Accepted up to an hour after the run ended."))
async def jobs_usage(run_id: str, request: Request, db: Connection = Db):
    """{usage}: the final totals of a run that may already have ended (within the hour)."""
    from ...services.jobs import final_usage

    body, _ = await read_body(request)
    return ok(_call(final_usage, db, user_of(request), run_id, _usage(body)))


@router.post("/jobs/{run_id}/release", summary="Give a job back", response_model=s.RunNotice,
             openapi_extra=json_body(s.ReleaseIn, required=False), responses=ENDED_409,
             description=describe(ANY + RUN, "The ticket goes back to the queue (or the draft is queued again)."))
async def jobs_release(run_id: str, request: Request, db: Connection = Db):
    from ...services.jobs import release

    body, _ = await read_body(request)
    usage_limit = body.get("usage_limit", False)
    if not isinstance(usage_limit, bool):
        raise ValueError("usage_limit must be true or false.")
    return ok(_call(release, db, user_of(request), run_id, text(body, "reason"), _usage(body), None, usage_limit))


@router.post("/jobs/{run_id}/report", summary="Report a job's result", response_model=s.ReportOut,
             openapi_extra=json_body(s.ReportIn), responses=ENDED_409,
             description=describe(ANY + RUN, """\
kind:
- done: `{pr_urls: [url] (or pr: url), test_cmd, test_output?}`. The server checks the pull request through the
  GitHub App; a problem is a 400 and the ticket stays in progress.
- need_help: `{note, steps?, reply?, needs_person?}`
- review: `{outcome: approved|changes_requested|commented_approve, merged?, note?}`
- draft: `{answer: object|string}`
- merge: `{merged: bool, error?}`

Each may carry usage."""))
async def jobs_report(run_id: str, request: Request, db: Connection = Db):
    """{kind: done|need_help|review|draft, ...}:
    - done: {pr_urls: [url] (or pr: url), test_cmd, test_output?}
    - need_help: {note, steps?, reply?, needs_person?}
    - review: {outcome: approved|changes_requested|commented_approve, merged?: bool, note?}
    - draft: {answer: object|string}
    - merge: {merged: bool, error?} (a merge job: trun ran `gh pr merge` itself)
    Each may carry usage."""
    from ...services import jobs

    body, _ = await read_body(request)
    user = user_of(request)
    kind = text(body, "kind")
    usage = _usage(body)
    if kind == "done":
        urls = body.get("pr_urls")
        if urls is None:
            urls = [body.get("pr")] if body.get("pr") else []
        if not isinstance(urls, list):
            raise ValueError("pr_urls must be a list of pull request URLs.")
        return ok(_call(jobs.report_done, db, user, run_id, urls, text(body, "test_cmd"), text(body, "test_output"), usage))
    if kind == "need_help":
        from ...services.need_help import as_flag

        return ok(_call(jobs.report_need_help, db, user, run_id, text(body, "note"), usage,
                        steps=text(body, "steps"), reply=text(body, "reply"),
                        needs_person=as_flag(body.get("needs_person"))))
    if kind == "review":
        merged = body.get("merged", False)
        if not isinstance(merged, bool):
            raise ValueError("merged must be true or false.")
        return ok(_call(jobs.report_review, db, user, run_id, text(body, "outcome"), merged, text(body, "note"), usage))
    if kind == "draft":
        answer = body.get("answer")
        if not isinstance(answer, (dict, str)):
            raise ValueError("answer must be the JSON object (or the agent's output text).")
        return ok(_call(jobs.report_draft, db, user, run_id, answer, usage))
    if kind == "merge":
        merged = body.get("merged", False)
        if not isinstance(merged, bool):
            raise ValueError("merged must be true or false.")
        return ok(_call(jobs.report_merge, db, user, run_id, merged, text(body, "error"), usage))
    raise ValueError("kind must be done, need_help, review, draft or merge.")


@router.get("/jobs/mine", summary="List your open jobs", response_model=s.RunsOut, description=describe(ANY))
def jobs_mine(request: Request, db: Connection = Db):
    from ...services.jobs import my_runs

    return ok({"runs": my_runs(db, user_of(request))})


@router.get("/agents/me", summary="Whether your agent is connected", response_model=s.AgentsMeOut,
            description=describe(ANY, """\
True when this person's `trun work` asked for a job recently. The Connect your agent page polls this until it
turns true. `trun next` is no loop, so it does not count."""))
def agents_me(request: Request, db: Connection = Db):
    from ...services.presence import user_agents

    return ok(user_agents(db, int(user_of(request)["id"])))


@router.put("/tickets/{key}/assignee", summary="Assign a ticket to a member", response_model=s.AssigneeOut,
            openapi_extra=json_body(s.AssigneeIn),
            description=describe(OWNER, "An assigned ticket goes to its assignee's `trun work` first, and to no one else. null unassigns."))
async def ticket_assignee(key: str, request: Request, db: Connection = Db):
    """{user_id: int|null}. Owner+. The assignee must be an approved member of the ticket's project."""
    from ...services.jobs import set_assignee
    from .tickets import _ticket_for

    _ticket_for(db, request, key, write=True)
    body, _ = await read_body(request)
    user_id = body.get("user_id")
    if user_id is not None and (isinstance(user_id, bool) or not isinstance(user_id, int)):
        raise ValueError("user_id must be a number or null.")
    result = set_assignee(db, user_of(request), key, user_id)
    who = result["assignee"]["login"] if result["assignee"] else ""
    return ok({**result, "notice": ("Assigned " + key + " to " + who + ".") if who else ("Unassigned " + key + ".")})
