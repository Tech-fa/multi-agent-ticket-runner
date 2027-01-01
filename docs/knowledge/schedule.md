# What runs by itself

## The worker

`ticket-runner worker` is one long-running process. Only one worker runs per database: it takes a Postgres session lock, and a second worker exits. [`worker.py`](../../backend/ticket_runner/worker.py)

On start it turns off every project that has no GitHub repository, and stops leftover legacy agents. A GitHub project keeps running: its agents are on people's machines. [`runner.py` `worker_takeover`](../../backend/ticket_runner/services/runner.py)

It writes a heartbeat file so compose can see it is alive. [`worker.py`](../../backend/ticket_runner/worker.py), [`deploy/docker-compose.yml`](../../deploy/docker-compose.yml)

SIGTERM or SIGINT ends it after the current step, stops leftover legacy agents, and removes its pid file. If the database connection is lost, it exits with 1 so a supervisor can start it again. [`worker.py`](../../backend/ticket_runner/worker.py)

### Every `RUNNER_INTERVAL_SECONDS` (default 60), and once at start

1. Settle stopping legacy projects. If any legacy project is started or still finishing, run one pass: drafts, the agent watch, cleanup, review and claiming. That pass only runs projects without a GitHub repository. [`worker.py` `tick_run`](../../backend/ticket_runner/worker.py)
2. Poll GitHub through the App (skipped when the App is not configured): refresh a project's config when it was last checked more than 10 minutes ago, retry a knowledge-file check that could not read GitHub earlier, and refresh a tracked pull request when it was last read more than 5 minutes ago, at most 50 pull requests. This is the fallback for missed webhooks. When an approval webhook arrives and GitHub still reports the pull request as waiting for a required review, that pull request is read again on the next tick (within a minute), instead of waiting out the 5 minutes. [`github_sync.py` `poll_github`, `_mark_approval_reread`](../../backend/ticket_runner/services/github_sync.py), [`knowledge.py` `retry_pending_checks`](../../backend/ticket_runner/services/knowledge.py)
3. Jobs step, whether or not a project is started: expire leases, free stale reviews, apply the no-CI timeout, re-check tickets waiting for a GitHub approval, mark a `need_help` ticket done when every one of its pull requests is already merged, and compare a waiting ticket's stored pull request state so a new commit, a resolved conflict, or CI that now passes can suggest moving it to to-do. If the stored conflict or CI result was still unknown, the first known value is kept and is not a suggestion. [`jobs.py` `tick`](../../backend/ticket_runner/services/jobs.py), [`need_help.py` `check_help_ready`](../../backend/ticket_runner/services/need_help.py)
4. Count tickets that need human (`need_help`) per project. When a project goes above 5, email its owners, at most once until the count is 5 or lower again, and at most once in 24 hours. [`email.py` `tick_blocked_alerts`](../../backend/ticket_runner/services/email.py)

### Every `UNSTICK_INTERVAL_SECONDS` (default 300), and once at start

Unstick duties for the legacy runner: the agent watch, the cleanup sweep, and releasing runner blocks. [`worker.py` `tick_unstick`](../../backend/ticket_runner/worker.py)

## Webhooks

GitHub posts to `/api/github/webhook`. The `X-Hub-Signature-256` HMAC with `GITHUB_WEBHOOK_SECRET` proves GitHub sent it. Each delivery id is handled once; ids older than 7 days are forgotten. Without the secret the route answers 503. [`github.py` router](../../backend/ticket_runner/api/routers/github.py), [`github_sync.py`](../../backend/ticket_runner/services/github_sync.py)

| Event | What the server does |
| --- | --- |
| `installation` created, unsuspend, new permissions accepted | store the installation on matching projects |
| `installation` deleted or suspend | clear the installation on those projects |
| `installation_repositories` | add or remove the installation on the named repositories |
| `push` to a project's base branch | mark the config stale; the worker's next GitHub poll reads `ticket-runner.yml`, the skills and the knowledge pages again |
| `pull_request`, `pull_request_review` | update the stored pull request, then apply CI and review rules; a `need_help` ticket whose pull requests are all merged becomes `done`; a waiting ticket whose head commit or conflict changed may show a suggestion. An approving review that still leaves the pull request waiting is read again on the next worker tick |
| `check_run`, `check_suite`, `status` | refresh checks, then apply CI and review rules; CI that now passes on a waiting ticket may show a suggestion |
| `issue_comment`, `pull_request_review_comment` | store the comment, then apply CI and review rules; a comment alone is not a suggestion |

[`github_sync.py` `handle_event`](../../backend/ticket_runner/services/github_sync.py)

A push does not refresh the config inside the webhook: GitHub waits only 10 seconds. [`github_sync.py` `_on_push`](../../backend/ticket_runner/services/github_sync.py)

## Leases

Every job has a lease. `trun work` heartbeats every 60 seconds. Default lease: `JOB_LEASE_SECONDS` 300 (values under 120 are treated as 300). A job taken with `trun next` (`interactive: true`) gets `INTERACTIVE_LEASE_SECONDS` 1800 (values under 300 are treated as 1800), because only the agent's own `trun` calls keep it alive. [`jobs.py` `lease_seconds`, `interactive_lease_seconds`](../../backend/ticket_runner/services/jobs.py)

Each heartbeat extends the lease by the run's own length. [`jobs.py` `heartbeat`](../../backend/ticket_runner/services/jobs.py)

Expired leases are put back on the worker's jobs step and at the start of every `next_job`:

- implement: back to to-do, or Needs human after too many expiries (see [tickets.md](tickets.md));
- review: the reviewer is cleared;
- merge: the merge is free for the next member;
- draft: queued again.

[`jobs.py` `expire_leases`](../../backend/ticket_runner/services/jobs.py)

A review whose last heartbeat is older than `AGENT_QUIET_SECONDS` (default 300) is also freed. [`jobs.py` `review_stale_tick`](../../backend/ticket_runner/services/jobs.py)

## Weekly budget (and day, month)

Each user may set a token budget per project: a maximum, a period of day, week or month, and a timezone. Default period is week, default timezone UTC. Weeks start on Monday 00:00 in that timezone. [`budgets.py`](../../backend/ticket_runner/services/budgets.py)

The budget is soft. A job already running finishes. `trun work` reads the budget before asking for a job. When this period's total on that project (input + output + cache read + cache write) has reached the limit, implement, review and draft jobs are refused (HTTP 429). Merge jobs use no tokens and are still handed out. Other projects are unaffected. [`budgets.py`](../../backend/ticket_runner/services/budgets.py), [`jobs.py` `next_job`](../../backend/ticket_runner/services/jobs.py)

Only the user sets their own budget, in the browser, on Settings → Budget. Save stores the limit for that project. The form shows the saved limit in short form (`2M`) only when that is exact, and otherwise in full (`1,234,567`), so changing only the period or timezone keeps the limit. The admin can read anyone's status and cannot change it. [`budgets.py` router](../../backend/ticket_runner/api/routers/budgets.py), [`Budget.tsx`](../../frontend/src/components/Budget.tsx)

On start the server makes sure the budget table is keyed by user and project, including a database that still had one budget row per user, so Save can write the limit. [`db.py` `_migrate_user_budgets_per_project`](../../backend/ticket_runner/db.py)

## The agent's own usage limit

This is not the weekly token budget. When Claude Code, Codex or Grok Build reports that the account cannot continue, `trun work` gives that job back once, keeps the work on the ticket branch (or in the kept workspace when there is no branch to push), and takes no job that uses that agent until the reset. The next run of that job continues from the kept workspace. Merge jobs still run. Every `trun work` on the machine that uses the same agent shares the pause (`limits.json` under `TRUN_HOME`). After a known reset it starts again with a small random delay. An unknown reset waits 15 minutes, then longer, up to 1 hour. `when_limited` in `config.toml` is `wait` unless a person names another agent. While paused, trun keeps asking for merges (and pinging) so the board shows the machine as waiting for its usage limit, until the reset time. [`cli/trun_cli/limits.py`](../../cli/trun_cli/limits.py), [`main.py` `work`](../../cli/trun_cli/main.py), [`presence.py`](../../backend/ticket_runner/services/presence.py)

## Server updates

The server does not update itself. An operator pulls a new image (`TICKET_RUNNER_VERSION`, default `latest`) and restarts compose. A merge to `main` builds and pushes the image. [`deploy/docker-compose.yml`](../../deploy/docker-compose.yml), [`.github/workflows/image.yml`](../../.github/workflows/image.yml)

The image carries the `trun` wheel built from the same commit. Every API response says that version in `X-Trun-Version`. [`cliversion.py`](../../backend/ticket_runner/cliversion.py)

## trun updates

When the server refuses an older `trun` with HTTP 426, `trun` downloads the wheel from that same server (`/api/cli/trun-<version>-py3-none-any.whl`), installs it, and starts the same command again. It installs only a signed, unyanked GitHub release of the repository in `trusted_builds` (`~/.trun/config.toml`, default `Tech-fa/multi-agent-ticket-runner`): the SHA-256 must match `SHA256SUMS`, the release must not have a `YANKED` file, and `attestation.sigstore.json` must prove the wheel was built by `.github/workflows/cli-release.yml` of that repository on `main`. A version with no such release is refused. The server cannot set `trusted_builds`; a person sets it with `trun trust <owner>/<repo>`. [`cli/trun_cli/selfupdate.py`](../../cli/trun_cli/selfupdate.py)

Updating is a choice per server (`auto_update` in `~/.trun/config.toml`: `ask`, `on` or `off`, default `ask`). `TRUN_NO_AUTO_UPDATE` means off. `trun` does not update while a job of this `trun` is running, or from a command an agent runs inside a job, or from a source checkout. Every attempt is appended to `~/.trun/updates.log`. [`selfupdate.py`](../../cli/trun_cli/selfupdate.py)

When the server needs a newer trun and another session on this machine still has a job, `trun work` stays open and names every open job, then updates once no job is running. It checks this machine every few seconds and does not ask the server again while it waits. Ctrl-C stops at once. Only one session installs; the others start again on the new version. A job taken with `trun next` is named, with how to finish or release it. Other commands, and commands an agent runs inside a job, do not wait: they name the job and exit. Runs in `runs.json` whose process is gone do not count as open. [`selfupdate.py` `wait_while_jobs_open`, `open_jobs`](../../cli/trun_cli/selfupdate.py), [`main.py` `main`](../../cli/trun_cli/main.py)

A job thread never lets "update first" escape. The job still reports if the report was ready, then cleanup always finishes: workspace, containers labelled `trun.workspace` for that folder, and the `runs.json` entry. When trun cannot tell whether a reviewed pull request is the person's own, it does not keep the workspace. Each cleanup step is independent; a failure is one log line. [`jobrun.py` `JobRunner`, `cleanup`](../../cli/trun_cli/jobrun.py)

At start, `trun work` removes leftovers of runs whose process is gone and whose lease has ended: the workspace (only inside trun's work folder), those labelled containers, and the entry. It compares the process start time as well as the pid. A live session, `--keep`, or a workspace with uncommitted or unpushed work is left alone. A kept pool folder whose `trun` died is removed only after that check, and never while its `runs.json` entry is still there. [`jobrun.py` `clear_dead_runs`](../../cli/trun_cli/jobrun.py), [`warm.py` `remove_abandoned`](../../cli/trun_cli/warm.py)

A job already running can still heartbeat, upload logs and usage, release, report, renew its GitHub token and download ticket files on the old version. A new job (`POST /api/jobs/next`) is refused until `trun` has updated. [`cliversion.py`](../../backend/ticket_runner/cliversion.py)

## Other clocks

- A trun API token unused for 30 days stops working. [`tokens.py` `IDLE_SECONDS`](../../backend/ticket_runner/services/tokens.py)
- A browser session expires 14 days after login. [`session.py` `MAX_AGE_SECONDS`](../../backend/ticket_runner/api/session.py)
- An agent is "connected" if it was seen in the last 7 minutes. A paused usage-limit wait still pings at least every 5 minutes. [`presence.py` `CONNECTED_SECONDS`](../../backend/ticket_runner/services/presence.py)
- A job may ask for a new GitHub token at most once every 5 minutes. [`jobs.py` `GITHUB_TOKEN_MIN_SECONDS`](../../backend/ticket_runner/services/jobs.py)
- GitHub App installation tokens used by the server are cached until shortly before they expire (GitHub gives one hour). [`github_app.py`](../../backend/ticket_runner/services/github_app.py)
