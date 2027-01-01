# Settings

A real environment variable wins over `.env` in the app root. Empty is treated as unset, and the default applies. [`config.py` `load_env`, `env_value`](../../backend/ticket_runner/config.py)

Secret values are never listed here.

## Server environment

### Sign-in and the public address

| Variable | Default | Effect |
| --- | --- | --- |
| `GITHUB_CLIENT_ID` | empty | OAuth app id. Sign-in with GitHub is off until both id and secret are set. [`users.py`](../../backend/ticket_runner/services/users.py) |
| `GITHUB_CLIENT_SECRET` | empty | OAuth app secret. |
| `PUBLIC_URL` | empty | Address people open, no trailing slash. OAuth callback, device-login page, links in email. [`users.py` `public_url`](../../backend/ticket_runner/services/users.py) |
| `ADMIN_GITHUB_LOGINS` | empty | Comma-separated GitHub logins that are instance admins. [`users.py`](../../backend/ticket_runner/services/users.py) |
| `ALLOWED_GITHUB_LOGINS` | empty | Who may sign in. Empty: anyone with GitHub. Admins always may. [`users.py`](../../backend/ticket_runner/services/users.py) |
| `APP_USERNAME` | empty | Break-glass login, only when both username and password are set. Local admin, no GitHub account. [`users.py`](../../backend/ticket_runner/services/users.py) |
| `APP_PASSWORD` | empty | Break-glass password. |
| `SECRET_KEY` | generated | Signs session cookies. Unset: the app writes `<DATA_DIR>/secret.key` once. [`session.py`](../../backend/ticket_runner/api/session.py) |
| `TRUSTED_PROXIES` | empty | Reverse proxies (IPs or CIDRs). Used for the client address on device-login rate limits. Unset: `X-Forwarded-For` is ignored. [`deps.py`](../../backend/ticket_runner/api/deps.py) |
| `FORWARDED_ALLOW_IPS` | empty | Proxies uvicorn trusts for `X-Forwarded-*`. Unset: `TRUSTED_PROXIES`, else `127.0.0.1`. [`cli.py` `serve`](../../backend/ticket_runner/cli.py) |

### GitHub App

| Variable | Default | Effect |
| --- | --- | --- |
| `GITHUB_APP_ID` | empty | App id. The App is configured only when this and a private key are set. [`github_app.py`](../../backend/ticket_runner/services/github_app.py) |
| `GITHUB_APP_SLUG` | empty | URL name, for the install link and the bot login `<slug>[bot]`. |
| `GITHUB_APP_PRIVATE_KEY` | empty | PEM text; `\n` is accepted for newlines. |
| `GITHUB_APP_PRIVATE_KEY_PATH` | empty | File holding the PEM, used when `GITHUB_APP_PRIVATE_KEY` is empty. |
| `GITHUB_WEBHOOK_SECRET` | empty | Webhook HMAC secret. Empty: the webhook route answers 503. [`github.py` router](../../backend/ticket_runner/api/routers/github.py) |
| `GITHUB_API_URL` | `https://api.github.com` | GitHub Enterprise API root. [`github_app.py`](../../backend/ticket_runner/services/github_app.py) |

### Database and files

| Variable | Default | Effect |
| --- | --- | --- |
| `DATABASE_URL` | empty | Postgres URL. Required. [`db.py`](../../backend/ticket_runner/db.py) |
| `DATABASE_POOL_SIZE` | `10` | Web process connection pool. At least 1. [`db.py`](../../backend/ticket_runner/db.py) |
| `DATA_DIR` | `<app root>/data` | Attachments, logs, `secret.key`, worker beat. [`config.py` `data_dir`](../../backend/ticket_runner/config.py) |
| `TICKET_RUNNER_ROOT` | folder holding `docs/` | App root. Also used as `/app` when looking for the trun wheel. [`config.py`](../../backend/ticket_runner/config.py), [`cliversion.py`](../../backend/ticket_runner/cliversion.py) |
| `TRUN_WHEEL_DIR` | `<TICKET_RUNNER_ROOT>/cli-dist` | Folder of `trun-*-py3-none-any.whl` the server serves. [`cliversion.py`](../../backend/ticket_runner/cliversion.py) |
| `SQLITE_PATH` | empty | PHP SQLite file, only for `ticket-runner migrate-from-sqlite`. [`cli.py`](../../backend/ticket_runner/cli.py) |
| `PROJECT_STORAGE` | under `DATA_DIR` | Per-project files. [`projects.py`](../../backend/ticket_runner/services/projects.py) |
| `DRAFTS_DIR` | under data | Draft working files. [`drafts.py`](../../backend/ticket_runner/services/drafts.py) |
| `TICKET_TMP_ROOT` | under data | Temporary files for ticket work. [`resources.py`](../../backend/ticket_runner/services/resources.py) |

### Jobs, leases, CI, tries

| Variable | Default | Effect |
| --- | --- | --- |
| `JOB_LEASE_SECONDS` | `300` | Lease for `trun work`. Below 120: treated as 300. [`jobs.py`](../../backend/ticket_runner/services/jobs.py) |
| `INTERACTIVE_LEASE_SECONDS` | `1800` | Lease for `trun next`. Below 300: treated as 1800. [`jobs.py`](../../backend/ticket_runner/services/jobs.py) |
| `CI_NONE_MINUTES` | `30` | Minutes with no CI checks before a ticket needs human. Below 1: treated as 30. [`jobs.py`](../../backend/ticket_runner/services/jobs.py) |
| `AGENT_HELP_ATTEMPTS` | `3` | Agents that may report need-help on a ticket before it needs human. A report marked `needs_person` skips the remaining tries. Below 1: treated as 3. [`runner.py`](../../backend/ticket_runner/services/runner.py) |
| `AGENT_QUIET_SECONDS` | `300` | Seconds without a heartbeat or log before a review is freed, or a legacy agent is treated as silent. Below 60: treated as 300. [`runner.py`](../../backend/ticket_runner/services/runner.py) |
| `AGENT_QUIET_RETRIES` | `3` | Silent returns or lease expiries before the ticket needs human. Below 0: treated as 3. [`runner.py`](../../backend/ticket_runner/services/runner.py) |
| `WATCHDOG_MAX_MINUTES` | `45` | Default run limit for a ticket with no `max_minutes` of its own. [`tickets.py`](../../backend/ticket_runner/services/tickets.py) |
| `RUNNER_INTERVAL_SECONDS` | `60` | Worker tick. Below 1: treated as 60. [`runner.py`](../../backend/ticket_runner/services/runner.py) |
| `UNSTICK_INTERVAL_SECONDS` | `300` | Unstick tick. Below 1: treated as 300. [`runner.py`](../../backend/ticket_runner/services/runner.py) |

### Email

| Variable | Default | Effect |
| --- | --- | --- |
| `RESEND_API_KEY` | empty | Resend API key. Empty: no email is sent. [`email.py`](../../backend/ticket_runner/services/email.py) |
| `EMAIL_FROM` | `Ticket Runner <onboarding@resend.dev>` | From address. [`email.py`](../../backend/ticket_runner/services/email.py) |

### Legacy server-run agent

Used only for a project with no GitHub repository, and to adopt an existing board.

| Variable | Default | Effect |
| --- | --- | --- |
| `REPO_PATH` | empty | Checkout for a ticket with no project. [`projects.py`](../../backend/ticket_runner/services/projects.py) |
| `BASE_BRANCH` | `main` | Base branch for that checkout. |
| `TICKET_PREFIX` | `T` | Ticket key prefix for that board. |
| `AGENT_BIN` | `agent` | Agent CLI the legacy runner starts. [`agent.py`](../../backend/ticket_runner/services/agent.py) |
| `GH_BIN` | `gh` | GitHub CLI for the legacy runner. [`github.py`](../../backend/ticket_runner/services/github.py) |
| `GH_TOKEN` | empty | Token the legacy runner's `gh` uses. [`github.py`](../../backend/ticket_runner/services/github.py) |
| `TEST_TIMEOUT_SECONDS` | `600` | How long a legacy test command may run. [`agent.py`](../../backend/ticket_runner/services/agent.py) |
| `WORK_ITEMS_PATH` | `<app root>/work-items.json` | Import file for the legacy import command. [`workitems.py`](../../backend/ticket_runner/services/workitems.py) |
| `PROJECT_SKILL_PATH` | empty | Legacy project skill path. Empty: the check is off. `none` also turns it off. A project that saved the old path still uses it. [`workitems.py`](../../backend/ticket_runner/services/workitems.py) |
| `TICKET_RUNNER_CLI` | venv `ticket-runner` | Command a legacy agent runs for report. [`config.py`](../../backend/ticket_runner/config.py) |
| `SKIP_PR_VERIFY` | empty | `1`: skip pull request checks on the legacy report command. [`report_cli.py`](../../backend/ticket_runner/report_cli.py) |
| `CURSOR_CHATS_DIR` | empty | Cursor chat folder for the legacy watchdog. [`watchdog.py`](../../backend/ticket_runner/services/watchdog.py) |
| `RUNNER_PID_PATH` | under `DATA_DIR` | Worker pid file. [`runner.py`](../../backend/ticket_runner/services/runner.py) |
| `RUNNER_BEAT_PATH` | under `DATA_DIR` | Worker heartbeat file. [`runner.py`](../../backend/ticket_runner/services/runner.py) |
| `UNSTICK_PID_PATH` | under `DATA_DIR` | Kept for cleanup; the worker does not write it. [`runner.py`](../../backend/ticket_runner/services/runner.py) |
| `TICKET_RUNNER_SERVER_PID` | `0` | Pid the cleanup must not stop. [`runner.py`](../../backend/ticket_runner/services/runner.py) |

### Docker compose (not read by the Python app)

| Variable | Default | Effect |
| --- | --- | --- |
| `POSTGRES_PASSWORD` | required | Password of the compose `db` service; also used in `DATABASE_URL`. [`deploy/docker-compose.yml`](../../deploy/docker-compose.yml) |
| `TICKET_RUNNER_VERSION` | `latest` | Image tag. [`deploy/docker-compose.yml`](../../deploy/docker-compose.yml) |
| `TICKET_RUNNER_PORT` | `8000` | Host port mapped to the web container. [`deploy/docker-compose.yml`](../../deploy/docker-compose.yml) |

### Image and CLI release builds

These are read by the image and release scripts, not by the running server.

| Variable | Default | Effect |
| --- | --- | --- |
| `SOURCE_DATE_EPOCH` | commit time | Stamps the trun wheel so two builds of the same commit match. [`cli/setup.py`](../../cli/setup.py) |
| `CLI_RELEASE_DOWNLOAD_BASE` | GitHub release URL | Where the image build downloads the published wheel. [`scripts/release_version.py`](../../scripts/release_version.py) |
| `GITHUB_REPOSITORY` | `Tech-fa/multi-agent-ticket-runner` | Repository of that release. |
| `GITHUB_TOKEN` or `GH_TOKEN` | empty | Token the release script uses to talk to GitHub. |
| `STAGE_PUBLISHED_CLI_WHEEL` | empty | Stage the published wheel into the image. |
| `CLI_RELEASE_WAIT_SECONDS` | `1200` | How long the image build waits for the CLI release. |
| `CLI_RELEASE_POLL_SECONDS` | `15` | How often it looks again. |
| `REQUIRE_PUBLISHED_CLI_WHEEL` | empty | `1`/`true`/`yes`: refuse to finish the image without the published wheel. [`scripts/install_cli_wheel.py`](../../scripts/install_cli_wheel.py) |
| `GITHUB_WORKFLOW` | set by GitHub Actions | `Image`: the image workflow is running. [`scripts/release_version.py`](../../scripts/release_version.py) |

### Tests

| Variable | Default | Effect |
| --- | --- | --- |
| `TEST_DATABASE_URL` | empty | Postgres the tests may create databases on. Unset: tests start a throwaway `postgres:16` container. [`backend/tests/_pg_fixtures.py`](../../backend/tests/_pg_fixtures.py) |

## trun on a teammate's machine

| Variable | Default | Effect |
| --- | --- | --- |
| `TRUN_HOME` | `~/.trun` | Config, credentials fallback, workspaces, update log. [`cli/trun_cli/config.py`](../../cli/trun_cli/config.py) |
| `TRUN_TOKEN` | empty | API token, instead of the keychain. [`config.py`](../../cli/trun_cli/config.py) |
| `TRUN_NO_KEYRING` | empty | Non-empty and not `0`: do not use the OS keychain. [`config.py`](../../cli/trun_cli/config.py) |
| `TRUN_NO_AUTO_UPDATE` | empty | Set: do not update trun from the server. [`selfupdate.py`](../../cli/trun_cli/selfupdate.py) |
| `TRUN_MACHINE` | hostname | Machine name sent with jobs. [`cli/trun_cli/main.py`](../../cli/trun_cli/main.py) |
| `TRUN_GIT_URL_TEMPLATE` | `https://github.com/{repo}.git` | Clone URL. Tests use a `file://` template. [`workspace.py`](../../cli/trun_cli/workspace.py) |
| `TRUN_RUN_ID`, `TRUN_WORKSPACE` | set by trun during a job | Marks a process as inside a job; blocks self-update. [`selfupdate.py`](../../cli/trun_cli/selfupdate.py) |
| `TRUN_JUST_UPDATED` | set by trun after an update | The version just installed. A second 426 for that same version is not retried in a loop. [`selfupdate.py`](../../cli/trun_cli/selfupdate.py) |
| `GH_CONFIG_DIR` | set by trun for an App token | Folder of the job's short-lived GitHub token. trun never copies a leftover from the person's environment. [`cli/trun_cli/gh.py`](../../cli/trun_cli/gh.py) |
| `GIT_AUTHOR_NAME`, `GIT_AUTHOR_EMAIL`, `GIT_COMMITTER_NAME`, `GIT_COMMITTER_EMAIL` | set by trun during a job | Who the job's commits are by. [`identity.py`](../../cli/trun_cli/identity.py) |
| `CLAUDE_CONFIG_DIR` | `~/.claude` | Where trun reads Claude transcripts. [`transcript.py`](../../cli/trun_cli/transcript.py) |
| `TMPPREFIX` | set by trun during a job | `tmp/zsh` in the job's own folder, where zsh writes here-documents. zsh does not use `TMPDIR`, and the sandbox blocks its default, `/tmp/zsh`. Replaces the person's own value. [`workspace.py`](../../cli/trun_cli/workspace.py) |
| `CLAUDE_CODE_TMPDIR` | set by trun during a Claude job | The job's own `tmp/` folder, where Claude's Bash tool keeps its files. Replaces the person's own value. Other agents do not get it. [`adapters.py`](../../cli/trun_cli/adapters.py) |

`trusted_builds` is not an environment variable. It lives in `~/.trun/config.toml` (default `Tech-fa/multi-agent-ticket-runner`) and is set only by `trun trust`. [`selfupdate.py`](../../cli/trun_cli/selfupdate.py)

`when_limited` is also in `~/.trun/config.toml`. Default `wait`: when this agent reaches its own usage limit, `trun work` pauses that agent until the reset. A person may set it to another agent installed on this machine (`claude`, `grok`, `codex`, or a custom agent); trun then uses that agent until the reset and records the agent that ran each job. If that other agent is itself paused, trun waits. It never switches unless this is set. [`cli/trun_cli/config.py`](../../cli/trun_cli/config.py), [`main.py` `work`](../../cli/trun_cli/main.py)

`[git_identity]` in `~/.trun/config.toml` holds the `name` and `email` on the commits of jobs, and is set by `trun git-identity`. Missing: git's own settings for `~/.trun/work`. See [github.md](github.md#who-the-commits-are-by). [`cli/trun_cli/identity.py`](../../cli/trun_cli/identity.py)

`HOME`, `PATH`, `DOCKER_HOST`, `PIPX_HOME`, `PIPX_BIN_DIR` and `PIPX_LOCAL_VENVS` are the machine's own; the sandbox uses them to know what a job must not write. [`sandbox.py`](../../cli/trun_cli/sandbox.py)

## `ticket-runner.yml`

The file sits at the repository root and is changed through pull requests. Unknown keys are refused. A missing file means the defaults. An invalid file is shown on the project's GitHub panel and the project hands out no jobs. [`project_config.py`](../../backend/ticket_runner/services/project_config.py), [`jobs.py` `project_takes_jobs`](../../backend/ticket_runner/services/jobs.py)

This repository has no `ticket-runner.yml`. The defaults apply: read `AGENTS.md` and `docs/knowledge/README.md`, no setup, no test command (the agent takes it from `AGENTS.md`). Commands that `trun` runs have no server default.

| Key | Default | Effect |
| --- | --- | --- |
| `version` | `1` | Must be 1. |
| `base_branch` | unset | Stored and checked as a branch name. Jobs and `trun` use the project's own base branch from the project settings, not this key. [`project_config.py`](../../backend/ticket_runner/services/project_config.py), [`jobs.py` `_job_out`](../../backend/ticket_runner/services/jobs.py) |
| `requires` | `[]` | Tools `trun` checks (`git`, or `node >= 20`). A missing tool: the job is released and the project skipped. [`cli/trun_cli/projconf.py`](../../cli/trun_cli/projconf.py) |
| `skills.always` | `["AGENTS.md"]` | Files the agent always reads. A path ending in `/` is every `.md` file under it. Named in the brief. [`briefs.py` `skills_block`](../../backend/ticket_runner/services/briefs.py) |
| `skills.when_relevant` | `[]` | Files the agent reads when the work touches them. Named in the brief. |
| `knowledge` | unset | Folder or file of Markdown pages. Unset: `docs/knowledge/` when that folder is on the base branch, otherwise off. `false` turns it off. A path already saved in a file stays valid. Only `.md` files. At most 50 files of 200 KB each. [`project_config.py` `resolve_knowledge`](../../backend/ticket_runner/services/project_config.py), [`knowledge.py`](../../backend/ticket_runner/services/knowledge.py), [board.md](board.md) |
| `setup` | `[]` | Commands `trun` runs before the agent. [`cli/trun_cli/jobrun.py`](../../cli/trun_cli/jobrun.py) |
| `test` | unset | Test command named in the brief. Unset: the brief says to take the test command from `AGENTS.md`. [`briefs.py`](../../backend/ticket_runner/services/briefs.py) |
| `build` | `[]` | Build commands named in the brief. Empty: the brief says to take the build commands from `AGENTS.md`. `trun` reads the list and does not run it. [`briefs.py`](../../backend/ticket_runner/services/briefs.py), [`cli/trun_cli/projconf.py`](../../cli/trun_cli/projconf.py) |
| `services.up` | unset | Command to start services before the agent. [`jobrun.py`](../../cli/trun_cli/jobrun.py) |
| `services.down` | unset | Command to stop them when `trun work` stops. |
| `cleanup` | `[]` | Commands after the agent. [`jobrun.py`](../../cli/trun_cli/jobrun.py) |
| `after_merge` | `[]` | Stored on the project's config. `trun` does not read this key. The legacy server runner runs after-merge commands declared in project skill documents. [`project_config.py`](../../backend/ticket_runner/services/project_config.py), [`agent.py` `run_after_merge_commands`](../../backend/ticket_runner/services/agent.py) |
| `pull_request.required_sections` | `[]` | Extra `##` headings the pull request body must have. `## Testing` with the test command is always required. |
| `pull_request.skill_must_change` | unset | Path that must be among the changed files. |
| `pull_request.required_checks` | `[]` | CI check names that must pass. Empty: every check on the pull request. |
| `review.merge_method` | `merge` | `merge`, `squash` or `rebase`. |
| `review.user_test` | unset | How a reviewer uses the project by hand, up to 4000 characters. |
| `design` | `docs/design.html` | Design page path. |

[`project_config.py` `ProjectConfig`](../../backend/ticket_runner/services/project_config.py)

Skill files larger than 512 KB are skipped. At most 50 skill files are shown. The design page is skipped above 1 MB. Knowledge pages larger than 200 KB are skipped, and at most 50 are shown. [`project_config.py`](../../backend/ticket_runner/services/project_config.py), [`knowledge.py`](../../backend/ticket_runner/services/knowledge.py)
