# The job protocol (for `trun` and other CLI authors)

How tickets, leases, budgets and GitHub tokens behave is in [docs/knowledge/](knowledge/README.md). This page is the protocol `trun` speaks.

How an agent on someone's machine takes work from ticket-runner, keeps it, and reports it. The endpoint
reference is in `backend/API.md` (section "Jobs"). This page is the lifecycle and examples.

## Basics

- **Auth.** Every call sends `Authorization: Bearer tr_…`, the API token from `trun login` (device flow). No CSRF
  header is needed with a bearer token. The user's GitHub token never goes to the server: no request body has a
  field for it. A token not used for 30 days stops working: run `trun login` again. The token cannot do the
  browser-only actions (join decisions, roles, project settings, skills and design, listing or minting tokens,
  admin). In a project with more than one approved member, a ticket or requirement written with a token is a
  proposal until an owner approves it in the browser, unless the project setting "Owners' agents may change
  tickets directly" is on.
- **Who gets jobs.** An approved member (or owner) of a project, for that project. A user has one project at a
  time, so `project_id` is optional. The admin may pass any `project_id`.
- **Which projects.** A project linked to a GitHub repository, with the App installed, and a valid
  `ticket-runner.yml` or no file (the defaults). Anything else gives 204 (no job).
- **Token budget.** A user may set the most tokens their agents spend **on each project** per day, week or month
  (`GET`/`PUT /api/projects/{id}/budget`). Once this period's total on that project (input + output + cache read +
  cache write over the user's runs there that started in the period, open runs included) reaches it,
  `POST /api/jobs/next` answers **429** `{error: "Token budget reached: …", reason: "budget", budget: BudgetStatus}`
  with a `Retry-After` header (seconds to the reset) instead of an implement, review or draft job **on that
  project**. Merge jobs use no tokens and are still handed out. A client should read
  `GET /api/projects/{id}/budget` before asking for a job on that project, and when `exceeded` is true not ask for
  token-using work there, but wait until `resets_at` (looking again now and then: the user may raise it). It is
  soft: never stop a running job for it. Other projects are unaffected. A client that knows nothing of budgets
  just sees an error and backs off.
- **A run.** Each job is a run with a random `run_id`. Only the user who took it can use it (others get 404).
  Once it has ended (reported, released, expired, or its ticket moved on) every call gets 409: stop the agent and
  ask for the next job.

## Lifecycle

```
GET /api/projects/{id}/budget  ──► exceeded? then wait until resets_at; do not ask for a token job on that project
POST /api/jobs/next ──► 200 job (or 204: nothing to do; wait and ask again; or 429 reason "budget": as above)
   │
   ├── POST /api/jobs/{run}/github-token ──► {token, expires_at}  (or 409 reason "app_read_only")
   ├── every ~60 s while the agent runs:  POST /api/jobs/{run}/heartbeat {usage}
   ├── as the agent prints:               POST /api/jobs/{run}/log {lines}
   │
   ├── finished:     POST /api/jobs/{run}/report {kind: done | need_help | review | draft | merge, …, usage}
   ├── giving up:    POST /api/jobs/{run}/release {reason, usage}
   └── agent exited: POST /api/jobs/{run}/usage {usage}   (the final totals, after the report)
```

- **Lease.** A job comes with `lease_expires_at` and `lease_seconds`: 5 minutes by default (`JOB_LEASE_SECONDS`),
  for a client that heartbeats every minute while its agent runs, as `trun work` does. Send `"interactive": true`
  with `POST /api/jobs/next` when nothing beats for the job but the agent's own calls (`trun next`): it gets 30
  minutes instead (`INTERACTIVE_LEASE_SECONDS`). Each heartbeat extends the lease by the run's own length. A run whose lease passes is expired by the server: an implementation goes back to to-do with a "continue the
  existing branch and pull request" note (after a few expiries the ticket needs human), a review frees
  the ticket for another reviewer, a draft is queued again.
- **Usage.** Send the run's running totals (not deltas) with every heartbeat, report and release:
  `{input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, cost_usd?, model?, source}`. `source` is
  `measured` when read from the agent CLI's output, `self_reported` when the agent gave the numbers. A crashed run
  still counts what its last heartbeat sent. A run that never sent usage is shown as "Not measured", not as 0 (a
  merge run, which uses no agent, is 0). So leave `usage` out when you do not know it; do not send zeros.
- **Log.** Lines are appended to the ticket's agent log, which the ticket's Log page shows
  (`GET /api/tickets/{key}/log`: every job run on the ticket with how it ended and why, then the output). Stream-json lines
  (`{"type":"assistant",…}`, `{"type":"tool_call",…}`, `{"type":"result",…}`) show as chat entries; other lines show
  as notes. At most 256 KB a call.

## What job comes next

0. A merge job before anything else: an approved ticket whose CI passed, whose pull request is open and not
   known to conflict (GitHub's `mergeable` true, or still unknown), and whose head is still the commit that was
   approved. Any approved member may take it; it needs no agent. When `mergeable` was unknown and the merge fails
   because GitHub was still computing it, the failure does not count toward the three-strikes limit: the server
   re-reads the pull request right away. When the merge fails because of a conflict, the server re-reads the pull
   request whatever the stored `mergeable` value was; if GitHub confirms the conflict, the ticket goes back to
   to-do with the rebase note, and the failure does not count. Other merge failures still block after three in a row.
1. If the project has at least `review_threshold` (default 3) pull requests ready for review that this user did
   not author, the oldest one (by when its CI went green) is a review job. The same when no other member's agent
   is connected and this user can review something waiting: every review comes before the next implementation.
2. Otherwise the kinds alternate: after the user's last implementation, a review if there is one; after a
   review (or the first time), an implementation if there is one; else the other kind.
3. Implementations follow the board's claim order: tickets assigned to this user first (tickets assigned to
   someone else are skipped), then tickets sent back by review (the original author first), then the board
   position, age and file order. Dependencies must be done, and the project's parallel limit counts every ticket
   in progress, from everyone. While the project's design ticket is open (and the repository has no design page
   yet), it is the only implementation handed out for that project; reviews, merges and drafts go on
   ([design.md](design.md)).
4. A queued requirement draft only when there is nothing else.

`kinds` narrows it: `{"kinds": ["review", "merge"]}` for a reviews-only machine (`trun work --reviews-only`).

`can` says what the agent can do for a hands-on review test: `{"can": ["browser"]}`. The names are `browser`,
`desktop` and `mobile`; unknown ones are ignored. A ticket can need some of them (`test_needs`, set in the
ticket form, optional), with its own instructions (`test_instructions`); its review is offered only to an agent
that can do all of them, and the review brief carries the instructions. Without `can` (an older trun) an agent
reviews only tickets that need nothing extra. A ticket nobody can test waits in review.

`trun` fills `can` by itself when it starts, unless a person set `can` in `config.toml` (`trun can browser`,
`trun can --none`). It asks the chosen agent which MCP servers it has, with that agent's list commands only
(no prompt, about 15 seconds). A connected server that can open a page and click counts as `browser`. When the
agent cannot list the actions, a known name such as `chrome-devtools` or `playwright` is the fallback.
`trun can --auto` removes the key and goes back to that check. Desktop and mobile stay manual.

`model` and `review_model` (optional, at most 100 characters) are the models this agent will use. The server
stores them on the run so the board can show which model is working on the ticket. A later usage report may
replace `model` with the one the agent actually used.

## The job

```json
{
  "run_id": "run_V1xk…",
  "kind": "implement",
  "project": {"id": 3, "name": "Shop", "github_repo": "acme/shop", "base_branch": "main"},
  "lease_expires_at": "2026-12-16T10:30:00+00:00",
  "lease_seconds": 300,
  "config": {"test": "npm test", "skills": {"always": ["AGENTS.md"], "when_relevant": []}, "pull_request": {…}, …},
  "ticket": {"key": "S-12", "summary": "Empty cart message", "branch": "S-12", "pr_urls": [], "depends_on": [],
             "acceptance_criteria": ["AC-1"], "requirements": ["FR-3"], "review_rounds": 0,
             "files": [{"id": 9, "filename": "mock.png", "url": "/api/files/9"}]},
  "brief": "# Ticket S-12: Empty cart message\n…"
}
```

- `brief` is the agent's prompt: the ticket, earlier notes and chat, review comments, the skills to read,
  the knowledge pages, and the standing rules. Implement and review briefs also carry the code quality rules
  ([`code-quality.md`](../backend/ticket_runner/briefs/code-quality.md)), the same for every project. It holds no server path and no token. `<clone>` stands for the agent's working folder;
  replace it with the real path. When knowledge is on, the brief says to read `<knowledge>/README.md` first.
- `config` is the project's settings from the base branch, already normalised. With no `ticket-runner.yml`, these are the server's defaults (`skills.always`: `AGENTS.md`, merge method `merge`, no test command). `trun` keeps no second copy of those defaults. `setup`, `services` and `cleanup` in the job are empty unless the file names them: the server never supplies commands that `trun` runs.
- A review job adds `review_mode` (`approve`, or `comment` when GitHub would refuse an approval: a
  single-member project, your own pull request, or a pull request opened with the App token) and
  `merge_method`.
- A draft job has `draft: {id, requirement_ids, note}` instead of `ticket`.
- A merge job adds `merge_method`, `pr_url`, `head_sha` and `pull_requests: [{pr_url, head_sha}]`.

## Workspace (what `trun` does around the agent)

1. A clone in the state of a fresh one, with its own `TMPDIR`. `trun work` keeps one per parallel job while it runs and
   resets it between jobs; installed packages stay.
   - implement: branch `KEY` from `base_branch`, or the existing `origin/KEY` on a re-run;
   - review: the pull request's head (`refs/pull/N/head`, what `gh pr checkout N` fetches);
   - draft: the base branch, read-only;
   - merge: no clone (see below).
2. Read `ticket-runner.yml` from the base branch (`git show origin/<base>:ticket-runner.yml` after the fetch).
   Overlay each key the file names onto `config` from the job. A key the file does not name keeps the job's
   value. When the base branch has no file, use `config` from the job and run no setup, services or cleanup.
   Commands come only from the file. Check `requires`. If this machine lacks one,
   release the job (`reason`: what is missing) and skip the project. When the checked-out branch changes
   `ticket-runner.yml`, a review brief says: "This pull request changes ticket-runner.yml. Its commands were
   not run. Read the change."
3. Ask `POST /api/jobs/{run}/github-token`. On success, write the token to `<workspace>/gh/hosts.yml` (mode
   0600), set `GH_CONFIG_DIR` to that folder, and do not set `GH_TOKEN`. Renew when less than 15 minutes
   remain. On 409 `reason: "app_read_only"`, fall back to `gh auth token` as `GH_TOKEN`. Then run `setup` and
   `services.up` from that base-branch file, then the agent with the brief.
4. Heartbeat and stream the log while it runs.
5. Afterwards: `cleanup` from the base-branch file, and stop what the agent left running. `services.down` and
   deleting the folder happen when `trun work` stops.

## Reports

### done (implement)

```http
POST /api/jobs/run_V1xk…/report
{"kind": "done", "pr_urls": ["https://github.com/acme/shop/pull/41"], "test_cmd": "npm test",
 "test_output": "…last lines of the run…", "usage": {"input_tokens": 182000, "output_tokens": 9100, "source": "measured"}}
```

The server checks the pull request through its GitHub App before it accepts:

- it is an open pull request of the project's repository, from branch `KEY`;
- its body has `## Testing` with the exact `test_cmd`, `## Acceptance criteria` and `## Requirements` when the
  ticket has them, and the sections `pull_request.required_sections` names;
- `pull_request.skill_must_change` is among its changed files;
- when knowledge is on, the pull request changes a file under that path, or its text has a `## Knowledge` section with one sentence saying why nothing needed to change (an empty section does not count);
- no two paths differ only by letter case, and no added line is a conflict marker.

A problem gives 400 with every problem in `error`; the job stays yours (fix the pull request and report again).
Accepted: the ticket is in review and waits for CI (`ci_state: pending`). The test output is kept as notes; CI is
the proof:

- all checks pass (or the config's `pull_request.required_checks`): ready for review;
- a check fails: back to to-do, ahead of the queue, with the failed checks and their links. While a reviewer
  holds the ticket the failure stays with the reviewer instead (`ci_state: failed`): the reviewer fixes it. If
  the review ends without a result while CI is red, the ticket goes back to to-do;
- no checks for 30 minutes after the latest commit: Needs human ("This repository has no CI checks on the pull
  request."). Each new commit, a reviewer's included, restarts the wait;
- conflicts with the base branch: back to to-do with a "rebase" note.

### need_help

```http
POST /api/jobs/run_V1xk…/report
{"kind": "need_help", "note": "Which service owns the cart total?",
 "steps": "The cart total has two owners.\n\n1. Say which service owns it.\n2. Move the ticket back to to-do.",
 "reply": "The cart service owns the total.",
 "needs_person": false}
```

`steps`, `reply` and `needs_person` are optional. An older `trun` that sends only `note` is still accepted; the
board then shows the note as before.

The branch and pull request stay, and the note is kept on the ticket ("Implementation stuck, attempt 1 of 3
(login): …"). Another agent tries first: an implementation goes back to to do, a review frees the ticket for the
next reviewer, and that agent's brief tells it to get past the earlier note before anything else. Only when
`AGENT_HELP_ATTEMPTS` agents in a row (default 3) got stuck is the ticket `need_help` (shown as Needs human): one
of the project's owners, or the member whose agent ran it last, adds the missing details and moves it back to to
do (`POST /api/tickets/{key}/requeue {"answer": "…"}`). `needs_person: true` skips the remaining attempts and
the ticket waits for a person after this report. The latest `steps` and `reply` are stored on the ticket. The
details go on the ticket's notes under their name, and the count starts again. A pull request opened (report
done) also resets it.

When every pull request of a `need_help` ticket is merged, the ticket becomes done. That happens when the merge
webhook arrives, and on the next worker tick if the merge was already stored, so a ticket that stayed waiting
for a person after its pull request merged is repaired without a person. A `need_help` ticket with an open pull
request, or with only some of its pull requests merged, stays `need_help`.

Write the note for someone who was not there: what blocks you, what you tried, the exact error with its command,
what would unblock it (the options and the one you would pick), and what is pushed. Put one recommended fix in
`steps`, and the text to write when moving the ticket back to to-do in `reply`. Put each command in `steps` in
its own fenced block, or on a line that starts with `$ `, so the board shows a copy button.

### review

```http
POST /api/jobs/run_Q9…/report
{"kind": "review", "outcome": "approved", "merged": true}
```

The reviewer judges the pull request against the ticket, runs the tests, and tests the change by hand as a user
(the config's `review.user_test` says how). Whatever is wrong it fixes itself: it commits to the pull request's
branch, pushes, waits for CI, then approves and merges. It does not send the ticket back to the author; when it
cannot finish (the ticket is wrong, the fix would rewrite the change) it reports need_help.

`outcome` is `approved`, `changes_requested`, or `commented_approve` (when GitHub does not let this account
approve: a single-member project, your own pull request, or a review made with the App token of an App-made
pull request). The review brief no longer offers `changes_requested`; the server still accepts it from older
`trun` versions. An approval is refused while CI is known to fail on the pull request's latest commit. The
server checks GitHub first and changes nothing when it does not match. The ticket's author is the person
whose run it is (`author_user_id`), never the GitHub login of the pull request.

- `merged: true`: the pull request is merged. The ticket is done.
- `approved`: the reviewer's GitHub account, or the App's bot when this run was given an App token, approved
  the latest commit. The ticket stays in review, approved at that commit, and is not offered for review again.
  A merge job merges it once CI passed and it is mergeable. A new commit voids the approval: the ticket is
  ready for review again when its CI passes.
- When GitHub still needs a required review after that approval (`reviewDecision` is `REVIEW_REQUIRED`, or
  `mergeable_state` is `blocked` with CI passed and no changes requested), the ticket stays in review with a
  note that it waits for a GitHub approval. No job is handed out, it does not count against tries, and it is never
  moved to Needs human for this reason. The board shows it apart from tickets waiting for an agent's review, and the
  project's owners are notified once. When the approval arrives, a merge job is handed out. When the person
  requests changes, the ticket goes back to to-do with their comments (only people who may write to the
  repository, or approved members, can send comments to an agent).
- `changes_requested`: that account requested changes. The ticket goes back to to-do ahead of the queue, with
  the review comments, and its author's agent gets it first.
- `commented_approve` / single-member `changes_requested`: a review or comment by that account (or the App's
  bot, when this run was given an App token) since the job started.

Merging and reviewing are done by the agent with the job's token (`gh pr review`, `gh pr merge
--<merge_method>`). The server only reads GitHub. The App's bot is never treated as feedback from someone
else.

A person's comment or changes-requested review on GitHub, after the review started, also sends the ticket back
to to-do.

## CODEOWNERS and a required review

The repository owner can protect paths with a `CODEOWNERS` file (`.github/CODEOWNERS`, `CODEOWNERS`, or
`docs/CODEOWNERS`) and GitHub's rule that those owners must approve. The server reads that file with
`ticket-runner.yml` at the head of the base branch. The implement brief names the protected paths and says to
keep changes to them out of the pull request unless the ticket needs them, because they wait for a person.

The server stores whether GitHub is waiting for a required review: GraphQL `reviewDecision` is
`REVIEW_REQUIRED`, or REST `mergeable_state` is `blocked` with CI passed and no changes requested. It also
stores who GitHub asked (requested reviewers and code owners).

After an agent's review has approved the pull request and GitHub still needs a person:

- the ticket stays in review with the note `Waiting for <names> to approve on GitHub: this change touches
  protected files (<the paths that matched, up to 5>)`;
- no job is handed out, it does not count against tries, and it is never moved to Needs human for this reason;
- the board shows it apart from tickets waiting for an agent's review, and the project's owners get the usual
  notification once;
- when the approval arrives (`pull_request_review`), a merge job is handed out as usual;
- when the person requests changes, the ticket goes back to to-do with their comments. Only people who may
  write to the repository, or approved project members, can send comments to an agent.

The review brief and the merge brief say: when the merge is refused because a code owner's review is
required, report approved without merging (`trun report review --approved`, or
`trun report review --commented-approve` when GitHub would refuse an approval) and stop. Do not try to get
around it, do not change CODEOWNERS or the rule, do not ask for the approval in a loop.

### merge

```http
POST /api/jobs/run_M3…/report
{"kind": "merge", "merged": true}
```

`trun` runs `gh pr merge <pr_url> --<merge_method> --match-head-commit <head_sha>` with the job's token (no
agent). `merged: true` is checked on GitHub: done. `{"merged": false, "error": "…"}` gives the merge back for the
next member; after 3 failures in a row the ticket needs human, with the error and the steps for a person. When the merge is
refused because a code owner's review is required, the ticket waits for that person instead of counting a
failure. The merge brief says to report approved without merging (`trun report review --approved`) and stop:
do not try to get around it, do not change CODEOWNERS or the rule, do not ask for the approval in a loop.

### draft

```http
POST /api/jobs/run_D2…/report
{"kind": "draft", "answer": {"summary": "…", "links": [], "tickets": [{…}]}}
```

The answer is checked like a server-run draft: `status` is `ready` (an owner accepts it on the Requirements
page) or `failed` with `error`.

## Release

```http
POST /api/jobs/run_V1xk…/release
{"reason": "node >= 20 is not installed on this machine", "usage": {…}}
```

## Final usage and last log lines

The agent usually reports before it prints its last turn. So after the agent exits, `trun` sends the run's final
usage totals with `POST /api/jobs/{run}/usage` (allowed up to an hour after the run ended; each count only grows),
and `POST /api/jobs/{run}/log` still takes lines for 10 minutes after the run ended.

A `trun next` job sends its usage with the report or the release. When trun finds out that the lease of such a job
ended, it sends the usage with this call instead, within the same hour.

## Example: a minimal loop

```sh
H="Authorization: Bearer $TRUN_TOKEN"
[ "$(curl -sf -H "$H" "$TRUN_SERVER/api/projects/$PROJECT_ID/budget" | jq -r .exceeded)" = true ] && exit 0   # the token budget on this project
job=$(curl -sf -H "$H" -X POST "$TRUN_SERVER/api/jobs/next" -d '{"machine":"mbp","agent":"claude"}') || exit 0
run=$(echo "$job" | jq -r .run_id)
echo "$job" | jq -r .brief > brief.md
( while sleep 60; do curl -s -H "$H" -X POST "$TRUN_SERVER/api/jobs/$run/heartbeat" -d '{}' >/dev/null; done ) & beat=$!
claude -p "$(cat brief.md)" --output-format stream-json | while read -r line; do
  jq -n --arg l "$line" '{lines: [$l]}' | curl -s -H "$H" -X POST "$TRUN_SERVER/api/jobs/$run/log" -d @- >/dev/null
done
kill $beat
```

The agent itself finishes with `trun report …`, which posts to `/api/jobs/{run}/report` for the run `trun` is
working on.
