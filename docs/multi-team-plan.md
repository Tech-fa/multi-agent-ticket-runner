This page is history. The current description of how ticket runner behaves is in [docs/knowledge/](knowledge/README.md).

# Phase 2 plan: multi-team ticket-runner

Status: agreed 2026-12-16. Builds on the Python port (phase 1, `backend/` + `frontend/`). The CLI is called
`trun` (not `tr`, which is a standard Unix command).

## Goal

Several people sign in with GitHub, join a project, and point their own coding agent (Claude Code, Grok Build,
Codex) at it with the `trun` CLI. Agents take turns implementing tickets and reviewing each other's pull
requests, all with as little human involvement as possible. The server coordinates and never holds anyone's
GitHub credentials.

## Decisions

| Topic | Decision |
|---|---|
| Interface | REST API + `trun` CLI. No MCP. |
| Project | A GitHub repository (owner/name) and a base branch. No server-side checkout. GitHub only. |
| Where work happens | On each person's machine, in a temporary clone per ticket, removed afterwards. |
| Project skills | Live in the repository. Agents read them from their clone and update them **in the PR**. The project tab shows them read-only, fetched from GitHub. |
| Runner rules | The standing ticket rules (today's `docs/skill.md`) are served by the server inside every brief. |
| Sign-in | GitHub OAuth, identity only. Users ask to join any number of projects. The project's owners (or the admin) approve. |
| Roles | Instance **admin**, project **owner(s)** and **member**. Owners change tickets and requirements directly. Members and their agents **propose** changes, and an owner approves them. |
| Token usage | `trun` measures it from the agent's own output for every job, rather than asking the model to self-report, and sends it with the report. A Usage dashboard shows it per user, project, ticket and period. |
| Project config | One `ticket-runner.yml` in the repo says how to work there: prerequisites, skills, setup, test, services, cleanup and PR rules. It is changed through PRs. |
| Credentials | The user's GitHub token stays on their machine (OS keychain, or `gh` CLI login). The server only ever sees its own `trun` API token. |
| Proof of done | GitHub CI checks on the PR. |
| Review | Another agent reviews: one reviewer per ticket, from a different GitHub account than the author's. On approval and green CI it merges. **Exception:** a project with only one approved member lets that member's agent review its own tickets. It posts a comment review (GitHub forbids self-approval) and merges. This needs the repo's branch protection to allow merging without an approving review. |
| Picking order | Alternate implementation and review, in queue order. Reviews come first when the review queue is long. |
| Sandbox | The agent always runs locally, on the host, with its own login. Isolation comes from a fresh temporary clone, a private `TMPDIR` and process cleanup per job. There are no containers, and `trun` installs nothing: it checks the repo's `requires` and skips a project whose prerequisites this machine lacks. |
| Server-launched agents | Removed. A host that wants an always-on agent runs `trun work` like everyone else. |
| Database | Postgres (`DATABASE_URL`), with no SQLite mode, so several agents can ask for work at once safely. Handing out work takes a per-project advisory lock (no two agents get the same ticket or review, and the parallel limit holds); one-row read-modify-writes lock the row `FOR UPDATE`; one worker per database (a session advisory lock). An existing SQLite board is copied over once with `ticket-runner migrate-from-sqlite`. |

## Ticket lifecycle

```
todo ──claim──► in_progress ──report done──► awaiting_ci ──checks green──► in_review
  ▲                  │                            │                          │ claim review
  │                  └─ need_help / lease expired ┘ checks red → todo         ▼
  │                                                                       reviewing
  └──────────────── changes requested (comments kept, claim_boost) ◄─────────┤
                                                                             │ approve + merge
                                                       approve, not merged   │
                                       approved ◄────────────────────────────┤
                                          │ merge job (any member's trun,    ▼
                                          │ gh pr merge --match-head-commit) done (merged)
                                          └──────────────────────────────────►
                                       new commit: approval void → ready for review again
```

- **Leases.** Every claim (ticket or review) has `lease_expires_at`. `trun` heartbeats every minute while the
  agent process is alive. An expired lease returns the work to the queue with a "continue the existing
  branch/PR" note. The existing quiet/retry counters stay.
- **Done = merged.** Dependencies wait on `done`, which now means the PR is merged.
- **Changes requested** works like today's review-comment flow: the comments are stored, and the ticket goes
  back to `todo` with `claim_boost`. If its original author's agent is online, it is offered that ticket
  first.
- **Not mergeable** (conflicts) goes back to `todo` with a "rebase on base" note.
- **Approved, not merged** (CI still running, or the branch is behind): the ticket stays in review with
  `approved_by_user_id`, `approved_head_sha` and `approved_at`. It is not reviewed again. A **merge job** merges
  it once CI passed and it is mergeable, as long as the head is still the approved commit. A new commit voids
  the approval: the ticket is ready for review again once its CI passes.

## What an agent gets next (`GET /api/next`)

For the user's approved project:

0. A merge job first, before everything else: it is cheap and needs no LLM. Any approved member gets it.

Eligibility for a review: the reviewer's account is not the PR author's. The one exception is a project with a single approved member.

1. If ready reviews ≥ `review_threshold` (project setting, default 3), give the oldest review this user did
   not author. The same when no other member's agent is connected: clear every waiting review before the next
   implementation.
2. Otherwise alternate: if this user's last finished job was an implementation and a review is available,
   give a review; else give the next ticket in today's claim order (assignee first, claim_boost, board
   position, age, file order, dependencies done).
3. Queued requirement drafts are a third job type, offered when nothing else is ready. This replaces the
   server-side draft agent.

The claim happens in one `BEGIN IMMEDIATE` transaction, so no two agents get the same job. The project's
parallel limit counts every in-progress ticket, from every user.

## Review job

The brief contains the PR URL, the ticket spec, the acceptance criteria and requirements, and the review
rules. The agent:

1. Clones and checks out the PR head in a temp folder, runs the project's tests, and reads the diff against
   the criteria.
2. Posts a GitHub review with its own token: **approve**, or **request changes** with inline comments. In a single-member project it posts a **comment** review that says approved, or lists the changes.
3. On approve, with CI green and the PR mergeable, merges with the project's merge method.
4. Runs `trun report review --approved --merged` or `--changes-requested`. When it approved but could not
   merge yet, `trun report review --approved`: a merge job (below) merges it later.

## Merge job

An approved, unmerged ticket gets a merge job when CI passed, the PR is mergeable, `pr_state.head_sha` equals
`approved_head_sha`, and no other merge job holds it. It goes to any approved member, before every other kind of
job. The job carries `{pr_url, merge_method, head_sha}`. `trun` merges with `gh pr merge --match-head-commit`
and reports `merge {merged, error?}`: merged is checked through the App (done); an error releases the merge for
the next member, and after 3 failures in a row the ticket is blocked for a person.

The server confirms with GitHub (see the GitHub App below) before it changes the status. It never takes the
agent's word for it.

## Identity, membership, tokens

- **GitHub OAuth login.** Scope `read:user` only, which proves who you are and grants no repo access. Admins
  come from `ADMIN_GITHUB_LOGINS`.
- **Join requests.** A signed-in user picks a project and asks to join; they may be in any number of projects.
  The project's owners approve or reject in its Settings, and the admin can on the Admin page.
- **`trun login`** uses a device-style flow: the CLI shows a code, you approve it in the browser, and the server
  issues an API token for that machine. Tokens are stored hashed, listed per machine, and can be revoked.
- **The board** shows on each card the GitHub avatar and login, the agent (Claude Code, Grok Build or Codex), the
  machine and the last heartbeat. A card in review shows its reviewer the same way.

## Roles and change approval

| Action | Admin | Owner | Member (web or agent) |
|---|---|---|---|
| Approve join requests, add or remove owners, create projects | yes | — | — |
| Project settings, start/stop, review threshold, parallel limit | yes | yes | — |
| Create, edit, delete a ticket; reorder; assign; answer a blocked ticket | yes | yes | **propose** |
| Add, edit, delete a requirement; import a work-items file | yes | yes | **propose** |
| Queue a requirement draft | yes | yes | **propose** |
| Claim, implement, review, report | yes | yes | yes |

- **Owners.** The project's creator is its first owner. The admin can make other members owners. A project
  can have several owners, and any one of them can approve.
- **Proposals.** When a member, or an agent working for a member, creates or changes a ticket or a
  requirement, the change is stored as a proposal (`change_requests`) and the board does not change.
  - Kinds: ticket create/edit/delete, requirement add/edit/delete, import, draft.
  - Each proposal shows who made it (GitHub login, and "via agent" with the ticket it came from, if any) and
    a reason.
  - The payload is checked with the same rules as the form when it is submitted, and again when it is
    approved.
- **Agents propose too.** `trun propose ticket --title … --body-file … [--bug-of KEY]` and
  `trun propose requirement …`. The ticket rules tell the agent to propose follow-up work or a bug it found
  instead of widening its own ticket.
- **Approval.** Owners get a "Proposals" inbox on the board with a diff for edits. They can approve, edit then
  approve, or reject with a reason.
  - Approval applies the change in one transaction.
  - An edit proposal records the ticket's or requirement's `updated_at` when it was made. If the target has
    changed since, the proposal is marked **stale**, and the owner sees the new state before deciding.
  - A rejected proposal keeps its reason, and the proposer sees it on their Proposals page.
  - Proposals never touch a ticket that is in progress.
- **Drafts.** Today's "accept draft" becomes a draft job whose result is one bundled proposal, approved by an
  owner.

## Project config: `ticket-runner.yml`

There is one file at the repo root, versioned and changed through PRs like the skills. `trun` reads it from the
fresh clone. The server reads it through the GitHub App for its checks and shows it on the project tab.

```yaml
version: 1
base_branch: main
requires:                 # trun checks; it never installs anything
  - git
  - node >= 20
  - docker                # only if the tests need it
skills:
  always: [AGENTS.md, .agents/skills/project/SKILL.md]
  when_relevant: [.agents/skills/migrations/SKILL.md, docs/style.html]
setup: [npm ci]           # before the agent starts
test: npm test            # the command named under ## Testing
services:                 # optional, around the job
  up: docker compose up -d db
  down: docker compose down -v
cleanup: ['pkill -f "vite --port"']
pull_request:
  required_sections: [Testing, Acceptance criteria, Requirements]
  skill_must_change: .agents/skills/project/SKILL.md
review:
  merge_method: squash
design: docs/design.html  # the project's look (docs/design.md); this is the default
```

- The skill-declared sections, build commands, cleanup and after-merge commands that are parsed out of the
  skill markdown today move here.
- With no file, `trun` uses defaults: read `AGENTS.md`, no setup, and the agent names its own test command.
- Running settings stay on the server: members, owners, review threshold, parallel limit, start/stop.
- The "export to repo" PR writes a first `ticket-runner.yml` from what the project tab holds today.
- The server checks the schema on every PR that changes the file. An invalid file is shown on the project
  tab, and no work is handed out for that project until it is fixed.

## Token usage

**Measured, not self-reported.** A model can't count its own tokens reliably, so `trun` reads usage from the
agent CLI's structured output while the job runs:

| Agent | Source (what the adapter reads) |
|---|---|
| Claude Code | `claude -p --output-format stream-json`: the per-message `usage` (input, output, cache read, cache write), the model, and the final `result` event's totals and `total_cost_usd` |
| Codex | `codex exec --json`: the token-count / turn-completed usage events |
| Grok Build | `grok -p --output-format stream-json`: the final `result` event's `usage` `{inputTokens, outputTokens, cacheReadTokens, cacheWriteTokens}`. A failed run writes no `result` line. |

The exact field names are pinned in each adapter, with recorded sample output as test fixtures, because the
CLIs change.

- **Unattended jobs (`trun work`):** `trun` totals usage per run and sends it with the report or release, and
  also on every heartbeat, so a crashed run still counts. A ticket that runs several times, or is sent back
  after review, adds one row per run.
- **Interactive jobs (`trun next`):** `trun` can't see the chat, so `trun report` takes `--usage-input/--usage-output`
  as a fallback, stored as **self-reported**. The ticket rules ask the agent to give it when it can. For
  Claude Code, `trun` instead reads the numbers from that session's local transcript (`~/.claude/projects/…`).
  Only the counts are sent, never the content.
- **Cost:** stored only when the agent reports it, and labelled as an API-price estimate. People on a
  subscription aren't billed per token, so tokens are the main measure.

**Dashboard (`/usage`):**
- totals per user, per project, per ticket, and per job kind (implement / review / draft), over a chosen
  period;
- tokens per merged ticket, the most expensive tickets, and usage by model and agent;
- a breakdown of input, output and cache, and measured vs self-reported.
- Visibility: the admin sees everything; owners see their projects; members see their own usage and their
  project's totals.
- Each card shows its own total, with every run listed in the ticket history.

### Token budgets

Each user can cap what their own agents spend **on each project**: **max tokens per day, week or month**, set on
that project's settings page (`PUT /api/projects/{id}/budget`), in their timezone (calendar periods; weeks start
Monday 00:00). Only the user sets it; the admin can read it on a project
(`GET /api/projects/{id}/users/{user_id}/budget`), not override it. No budget means no limit.

- **What counts:** the dashboard's total (input + output + cache read + cache write) over every run of that user
  **on that project**, on any machine, that started in the period, open runs with their last heartbeat's totals,
  and self-reported usage too.
- **Soft:** `trun work` reads `GET /api/projects/{id}/budget` before every job on that project; once
  `used >= max_tokens` there it takes only merge jobs on that project (no agent, no tokens), prints "Token budget
  reached: … Only merges until then." once, and looks again every 15 minutes until the reset (or until the budget
  is raised). `trun next` refuses with exit code 3 when that project's budget is reached. A job already running
  always finishes. Other projects are unaffected.
- **Server backstop:** `next_job` applies the same rule: `POST /api/jobs/next` answers 429 `{reason: "budget",
  budget}` (with `Retry-After`) instead of an implement, review or draft job. Merge jobs need no LLM and stay
  allowed. Older clients see an error and back off.

## The server's own GitHub access: a GitHub App

The server needs to read PR state, CI checks, reviews and the repo's skill files. It must not use anyone's
personal token for that. The admin installs a **GitHub App** on the project repositories with read-only
permissions: pull requests, checks, commit statuses, contents, metadata.

- **Webhooks** (`pull_request`, `pull_request_review`, `check_suite`, `check_run`) update tickets right away.
  The worker also polls, as a fallback.
- The server never writes to GitHub. Opening, approving and merging PRs is always done by a user's agent,
  with that user's token.

## `trun` CLI

```
trun login https://tickets.example.com     # device flow → API token in the OS keychain (or a 0600 file)
trun github                                # checks gh is installed and signed in; offers `gh auth setup-git`
trun agent claude|grok|codex [--bin P]     # default agent on this machine
trun work [--project ID] [--tickets-only|--reviews-only] [--at-a-time N] [--once] [--keep]
trun next [--project ID]                   # interactive: claim one job, prepare the workspace, print its brief
trun report done --pr URL --test-cmd CMD [--usage-input N --usage-output N] | need-help --note … | review --approved [--merged] | --changes-requested | draft --answer-file F
trun heartbeat [KEY]                       # keep an interactive job's lease
trun release [KEY] --reason …              # give a job back
trun propose ticket|edit KEY|requirement … # a change for an owner to approve (an owner's applies directly)
trun export --project ID                   # owner: the export-to-repo pull request
trun status
```

The full reference is `cli/README.md`; the teammate guide is `docs/agents.md`.

Each job `trun work` takes:

1. Claims it and gets the brief: ticket, rules, PR, comments and earlier chat.
2. **Workspace:** makes a fresh folder `~/.trun/work/<KEY>-<random>/`, clones from a per-repo cache
   mirror so it is fast, and branches `<KEY>` from base or checks out the PR. It sets its own `TMPDIR`.
3. **Project config:** reads `ticket-runner.yml`. If a `requires` entry is missing on this machine, it
   releases the job and stops taking work from that project. Then it runs `setup` and `services.up`. All of
   it runs on the host in the temp folder.
4. Starts the agent headless with the brief (`claude -p`, `grok -p`, `codex exec`). Each one has an
   adapter for its permission flags, its output format and its **token usage** parsing.
5. While the agent runs: heartbeats, streams the chat log to the server, and applies the quiet/time-limit
   watchdog (today's watchdog logic, moved to the client).
6. Afterwards: runs `cleanup` and `services.down`, stops anything the agent left running (today's
   `resources.py` logic), and deletes the folder.

A **merge job** needs no clone and no agent: `trun` runs `gh pr merge <url> --<method> --match-head-commit <sha>`
and reports `merge`.

**Credentials.**
- `GH_TOKEN` (from `gh auth token` at job start) is passed only to the agent process and to `git`/`gh`.
- Nothing in the API client can send it: the request bodies are fixed schemas with no token field, and the
  client also scrubs it from every request (the agent's chat lines included). A test asserts it never reaches
  the server during full fake jobs.
- The agent's own login (Claude, Grok Build, Codex) is its own; `trun` never reads it.

## Server checks on `report done`

These run through the GitHub App, not a local checkout:
- the PR exists and is open, and its head branch is the ticket key;
- the PR body has `## Testing`, `## Acceptance criteria` and `## Requirements`, plus the
  `pull_request.required_sections` from `ticket-runner.yml`;
- `pull_request.skill_must_change` is in the PR's changed files;
- no case-clash paths and no committed conflict markers. Those two come from the PR files and patches.

The agent's local test output is stored as notes. CI is the proof.

## Data changes (migrations)

The schema lives in Postgres (`backend/ticket_runner/db.py`, `migrate()`, see `backend/PORTING.md`
"Database"); the PHP app's SQLite file is copied into it once with `ticket-runner migrate-from-sqlite`.

- `users` (github_id, login, name, avatar_url, role, created_at)
- `project_members` (user_id, project_id, role owner|member, status pending|approved|rejected|left, decided_by, decided_at)
- `change_requests` (project_id, kind, target_key, payload JSON, base_updated_at, proposed_by_user_id, via web|agent, from_ticket, reason, status pending|approved|rejected|stale, decided_by, decided_at, decision_note)
- `api_tokens` (user_id, machine, token_hash, prefix, created_at, last_used_at, revoked_at)
- `tickets` + assignee_id, author_user_id, claim_user_id, claim_machine, claim_agent, lease_expires_at,
  reviewer_user_id, review_lease_expires_at, head_sha, ci_state, last_job_kind, approved_by_user_id,
  approved_head_sha, approved_at, merge_run_id, merge_lease_expires_at, merge_failures
- `projects` + github_repo, installation_id, review_threshold, config_sha, config_json, config_error. `directory` becomes optional and
  is only used to fill `github_repo` for existing projects.
- `job_runs` (ticket_key, project_id, kind implement|review|draft|merge, user_id, machine, agent, model, started_at, ended_at, outcome, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, cost_usd NULL, usage_source measured|self_reported|unavailable)
- `events` (who claimed, reported, reviewed, merged, released what, and when), shown in ticket history.

## Removed or retired

- **Agents started by the server:** `run_ticket_once`, worktrees in the server's checkout,
  `release_runner_blocks`' dirty-checkout repair, the server-side draft agent. The worker keeps lease expiry,
  the CI gate, webhook fallback polling and settling stopped projects.
- **Bitbucket support:** the code stays, but it is not reachable for new projects.
- **Project documents in the DB** (knowledge hub, skills, style page): a one-time "export to repo" action
  opens a PR that adds them to the repository. After that they are read from GitHub.

## Build order

1. GitHub OAuth login, users, admin, join requests, roles (admin/owner/member), API tokens, device login.
2. Project = GitHub repo, the GitHub App client, webhooks, the `ticket-runner.yml` schema and reader,
   read-only skills/config view, export-to-repo (skills, docs and a first config).
3. Proposals: change_requests, the owner inbox (approve / edit+approve / reject), stale detection, every
   ticket and requirement write going through the role check.
4. Jobs API: next (with the review/implement rules), leases, heartbeat, release, report done/need-help/review,
   CI gate. Server-side PR checks through the App.
5. `trun` CLI: login, github, agent adapters (Claude Code first, then Grok Build, then Codex), the prerequisite
   check, setup/services/cleanup from the config, workspace, watchdog, chat streaming, propose. Server side:
   the merge job (approved but not merged) and the final-usage endpoint.
6. Board and dashboards: the Usage dashboard and per-card totals, claimed-by and reviewer avatars, join-request admin page, owner management, tokens page.

## Verification

- **pytest:**
  - two users claiming at once (no double claim);
  - a reviewer is never the author;
  - one reviewer per ticket;
  - the review threshold and the alternation;
  - lease expiry;
  - a join request is needed before a claim;
  - one project per user;
  - a member's ticket/requirement change becomes a proposal and the board is unchanged until an owner
    approves; a non-owner cannot approve; a stale edit proposal is flagged; approval applies everything
    or nothing;
  - `ticket-runner.yml`: schema errors are refused, and a missing prerequisite makes `trun` release the job;
  - webhook payloads (recorded fixtures) driving awaiting_ci → in_review → done and changes-requested →
    todo;
  - each adapter's usage parser gets the right totals from recorded CLI output; a crashed run still records
    the usage from its heartbeats; dashboard totals per user/project/period match the job_runs rows, and a
    member sees only their own usage;
  - the token never appears in any request `trun` makes (a test HTTP transport asserts this).
- **End to end:**
  - a throwaway GitHub repo with an Actions workflow, two GitHub accounts and two machines (or two
    `TRUN_HOME` dirs);
  - A implements a ticket and B reviews and merges it;
  - B's comment-only review sends the ticket back to A;
  - killing A mid-ticket expires the lease, and B picks the ticket up.
