# GitHub

The server reads GitHub through its own GitHub App. It never opens, reviews, comments on or merges a pull request. People's agents do that, or `trun` on a merge job. The App's private key never leaves the server. [`github_app.py`](../../backend/ticket_runner/services/github_app.py)

Without `GITHUB_APP_ID` and a private key, the App is not configured: a project cannot be linked to a repository, and reports cannot be checked. [`github_app.py` `app_settings`](../../backend/ticket_runner/services/github_app.py)

## What the App reads

Using an installation token for that repository, the server reads:

- whether the App is installed, and the installation's permissions; [`github_app.py` `find_installation`](../../backend/ticket_runner/services/github_app.py)
- repository metadata (default branch, private, archived); [`github_app.py` `repo_info`](../../backend/ticket_runner/services/github_app.py)
- file contents and the git tree, to load `ticket-runner.yml` (or the defaults when there is no file), the skill files it names, the knowledge pages (`knowledge:`; unset uses `docs/knowledge/` when that folder is on the base branch; `false` turns them off), the design page, and CODEOWNERS; [`github_app.py` `file_contents`, `tree`](../../backend/ticket_runner/services/github_app.py), [`project_config.py` `refresh_project_config`](../../backend/ticket_runner/services/project_config.py), [`knowledge.py`](../../backend/ticket_runner/services/knowledge.py)
- a person's permission on the repository (admin, write, read or none); [`github_app.py` `user_permission`](../../backend/ticket_runner/services/github_app.py)
- a pull request, its files, reviews, review comments and issue comments; [`github_app.py`](../../backend/ticket_runner/services/github_app.py)
- review decision and requested reviewers (GraphQL); [`github_app.py` `pull_request_review_decision`](../../backend/ticket_runner/services/github_app.py)
- check runs and commit statuses of a commit. [`github_app.py` `check_runs`, `combined_status`](../../backend/ticket_runner/services/github_app.py), [`github_sync.py` `refresh_checks`](../../backend/ticket_runner/services/github_sync.py)

The App is expected to have Metadata read, Contents read, Pull requests read, Checks read, and Commit statuses read. Contents and Pull requests read-and-write are needed to mint a job token that can push. [`docs/github-app.md`](../github-app.md)

## What the App writes

The server itself writes nothing on GitHub.

When the installation grants Contents write and Pull requests write, the server mints a short-lived installation token for a job. That token is limited to that one repository, with contents write, pull requests write, checks read, statuses read, metadata read. GitHub gives it about one hour. The token is never stored and never written to the ticket history. [`github_app.py` `JOB_TOKEN_PERMISSIONS`, `job_installation_token`](../../backend/ticket_runner/services/github_app.py), [`jobs.py` `github_token`](../../backend/ticket_runner/services/jobs.py)

The job's `gh` and `git` then use that token to clone, push, open a pull request, comment a review and merge. Pushes, pull requests, reviews and merges made with it show the App's bot account (`<slug>[bot]`) on GitHub. [`jobs.py`](../../backend/ticket_runner/services/jobs.py), [`cli/trun_cli/gh.py`](../../cli/trun_cli/gh.py)

The App is not given Workflows permission. A push that changes a file in `.github/workflows/` is refused by GitHub. Changing the App's permissions does not help: job tokens never request that permission. A person reviews the file and pushes it with their own GitHub login.

## Who the commits are by

The App's token does not decide the author of a commit. `trun` does, on the person's machine, before it asks for a job. [`cli/trun_cli/identity.py`](../../cli/trun_cli/identity.py)

1. The name and email saved with `trun git-identity --name "…" --email "…"` are used for every project.
2. Without them, `trun` uses what git gives in a job's folder under `~/.trun/work`, `includeIf` rules included. A name or email git would guess from the machine does not count.
3. With neither, `trun work` and `trun next` take no implement, review or draft job. They run the merge jobs that wait, because a merge makes no local commit. Then they stop with an error that shows the command. [`main.py` `work`, `next_job`](../../cli/trun_cli/main.py)

`trun` gives the identity to the agent and to its own git commands as `GIT_AUTHOR_*` and `GIT_COMMITTER_*`. It never changes the person's git settings. For `trun next`, the person's own session must run the `export` lines `trun` prints. The brief tells the agent that the author is set and must not be changed. [`rules.md`](../../backend/ticket_runner/briefs/rules.md)

When a job reports done, `trun` prints a warning on that machine that names the job's commits by another author. The report is still sent and the commits stay as they are. [`identity.py` `other_authors_warning`](../../cli/trun_cli/identity.py)

The email becomes public in the commits of a public repository. `trun` does not send it to the ticket server, and replaces it with `[redacted]` in uploaded logs and reports. [`client.py` `add_secret`](../../cli/trun_cli/client.py)

## Which token a job uses

Only an open implement, review or merge run of the caller can ask for a GitHub token. A draft job gets none. At most one new token per run every 5 minutes. [`jobs.py` `github_token`](../../backend/ticket_runner/services/jobs.py)

1. `trun` asks `POST /api/jobs/{run}/github-token`.
2. If the App may write, the server returns `{token, expires_at}`. `trun` writes the token to a gh config folder in the job's workspace, sets `GH_CONFIG_DIR` to that folder, and does not set `GH_TOKEN`. It renews the token before it ends. [`cli/trun_cli/gh.py`](../../cli/trun_cli/gh.py), [`docs/agents-protocol.md`](../agents-protocol.md)
3. If the App may only read, the server answers 409 `app_read_only`. `trun` falls back to the person's own GitHub login (`gh auth token` as `GH_TOKEN`). The person's token stays on their machine and is never sent to the server. [`jobs.py` `github_token`](../../backend/ticket_runner/services/jobs.py), [`cli/trun_cli/gh.py`](../../cli/trun_cli/gh.py)

When the App may write, jobs do not need the person's own write access. When the App may only read, a person who cannot push gets no job in that project. [`jobs.py` `_projects_without_push`](../../backend/ticket_runner/services/jobs.py)

A merge job also asks for a token: `trun` runs `gh pr merge` itself, with no agent. [`jobs.py`](../../backend/ticket_runner/services/jobs.py)

The server checks every report by reading GitHub through the App. It does not take the agent's word for a merge, an approval, or a pull request URL. [`jobs.py` `report_done`, `report_review`, `report_merge`](../../backend/ticket_runner/services/jobs.py)

## Linking a repository

A project can only be linked to a repository where the App is installed. After the link, the server reads `ticket-runner.yml` at the head of the base branch, or stores the defaults when there is no file. The GitHub panel then says *Using ticket runner's defaults* and marks which settings come from the file. Webhooks and the worker's poll keep that copy up to date. [`github_sync.py`](../../backend/ticket_runner/services/github_sync.py), [`project_config.py`](../../backend/ticket_runner/services/project_config.py)

The same read of the base branch decides whether to add the first ticket that writes `AGENTS.md` and `docs/knowledge/` (see [tickets.md](tickets.md)). The Knowledge tab and the GitHub panel show *Agents have no description of this project* when those files are missing.

Setup of the App itself: [docs/github-app.md](../github-app.md).
