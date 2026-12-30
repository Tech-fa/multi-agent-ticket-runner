# Ticket runner JSON API

How the board behaves (tickets, permissions, jobs) is in [docs/knowledge/](../docs/knowledge/README.md). This file is the JSON API.

**Start here:**

- **`/api/docs`** on your server: every endpoint with its request and response schema, the auth and role it
  needs, and a *Try it out* that takes a Bearer token (*Authorize*). The raw document is `/api/openapi.json`. Both
  are public: the app is open source, the document only describes the routes, and every route still checks
  the caller.
- **[docs/getting-started.md](../docs/getting-started.md)**: one project from zero (sign in, token, GitHub App,
  create the project, ticket-runner.yml, design, requirements, drafts, members, `trun work`, budgets, export),
  each step with the web app, `trun` and curl.
- **[docs/design.md](../docs/design.md)**: the design theme endpoints (`/api/design-themes`, `/api/projects/{id}/design`).
- This file: the details behind each route.

Served by `ticket_runner.api.app:app` (`.venv/bin/uvicorn ticket_runner.api.app:app --port 8000`). When
`frontend/dist/index.html` exists, the built SPA is served at `/`. A path that is not a file gets `index.html`,
so client routes work. Everything under `/api/` is JSON. It replaces the PHP pages (`public/*.php`).

## Conventions

- **Session:** the cookie `os_ticket_runner` is HttpOnly and SameSite=Lax. It is Secure on HTTPS or with
  `X-Forwarded-Proto: https`. It is signed with `SECRET_KEY`, or with `data/secret.key` (created once, mode
  0600). A session expires 14 days after login.
- **CSRF:** call `GET /api/session` first. Every cookie POST/PUT/PATCH/DELETE must send the header
  `X-CSRF-Token: <csrf>`. The token changes on login and on logout. Use the `csrf` in the response.
- **API tokens (the `trun` CLI):** `Authorization: Bearer tr_…` authenticates `/api` routes as the token's
  user, except the browser-only actions (403 `Do this in the browser.`). A bearer request needs no CSRF header,
  and it neither reads nor sets the session cookie. An unknown, revoked, or 30-day idle token gets 401, even
  when a cookie is also sent.
- **Errors:** always `{"error": "message for the person"}`.
  - 400: validation, with the service message, e.g. "Tick the box to delete the ticket.".
  - 401: signed out ("Sign in first."), a wrong login ("Invalid login."), or a bad API token.
  - 403: a bad or missing CSRF token ("The form expired. Try again."); an admin-only route ("Only the admin
    can do this."); a member who tries an owner-only write ("Only a project owner can do this.").
  - 409: approving a stale proposal without `force` (see Proposals).
  - 404: missing, or a project (or its tickets and files) that the user is not in.
  - 429: too many device logins from one address.
  - 500: a runtime failure, with its message (e.g. "The runner did not start.").
  - 503: the endpoint needs a service module that is not ported yet.
- **Notices:** a successful change often returns `notice`, the text the PHP page flashed.
- **Bodies:** JSON, unless an endpoint says multipart. `confirm` is a query parameter: `?confirm=yes`
  (or `1`/`true`).
- Every route needs a login except `/api/session*`, `/api/auth/*`, `GET /api/profile/email/confirm`, `POST /api/device/start`,
  `POST /api/device/token`, `POST /api/github/webhook` (signature-checked instead),
  `GET /api/public/projects`, `GET /api/public/projects/{id}/board`, `GET /api/share/{code}` and `GET /api/share/{code}/tickets/{key}`.

## Roles

- **admin**: the GitHub logins in `ADMIN_GITHUB_LOGINS` (checked at every sign-in), and the break-glass
  password user. Sees and changes every project. The only one who creates or deletes projects, decides join
  requests and sets roles.
- **owner** of a project: an approved member with role owner. The creator of a project is its first owner.
  Changes the project and its tickets, requirements, drafts, imports, documents and style page.
- **member** of a project: an approved member. Reads the board, map, requirements, chat and files. A ticket or
  requirement change (create, edit, delete, answer a Needs human ticket, requirement add/edit/delete, import, queue
  a draft) becomes a **proposal** for the owners: same URL, 202 `{proposal, notice: "Sent to the project owners
  for approval."}`, and nothing on the board changes. Every other write gets 403.
- Anyone else gets **404** for the project, its tickets and its files, as if they did not exist.
- A **hidden** project answers 404 to anyone outside it on `POST /api/projects/{id}/join` and `/leave` too (a request
  sent before it was hidden can still be cancelled), and is not in the directory.
- A signed-in user with no project sees only `/api/projects/directory` (names) and can ask to join one
  project at a time.

Project-scoped responses carry the caller's `role` (`admin`|`owner`|`member`), `can_edit` (owner or admin) and
`can_propose` (member): on `Project`, on the board, on `GET /api/tickets/{key}` and on the requirements page.

| Who | Routes |
|---|---|
| anyone | `GET /api/session`, `POST /api/session/login\|logout`, `GET /api/auth/github/*`, `POST /api/device/start\|token`, `POST /api/github/webhook` (HMAC), `GET /api/public/projects`, `GET /api/public/projects/{id}/board`, `GET /api/share/{code}`, `GET /api/share/{code}/tickets/{key}` |
| signed in | `GET /api/projects` (only visible ones), `GET /api/projects/directory`, `POST /api/projects/{id}/join\|leave`, `GET /api/invitations`, `POST /api/invitations/{id}/accept\|decline` (browser only), `/api/tokens*`, `GET /api/device`, `POST /api/device/approve`, `GET /api/jobs/mine`, the caller's own runs under `/api/jobs/{run_id}/*` |
| member+ (jobs) | `POST /api/jobs/next` for their approved project (the admin: any project) |
| member+ | `GET` board, ticket-form, ticket, ticket history, chat, map, requirements, project detail, style, style-page, members, file download, github, skills, knowledge, proposals (members: their own); propose ticket create/edit/delete/requeue, requirement writes, import, drafts queue; `GET export/requirements`, `export/backlog`; withdraw their own proposal; `GET /api/me/proposals` |
| owner+ | `PUT /api/projects/{id}` and parallel/auto-approve/cypress-directory, start/stop, documents, style writes, `POST github/refresh`, `GET export`, ticket create/edit/delete/move/requeue/stop/assignee directly, file upload/delete, import, requirement writes, drafts queue/accept/discard/retry, approve/reject proposals, public board and share-link switches, `GET\|POST /api/projects/{id}/invitations`, `DELETE /api/projects/{id}/invitations/{invitation_id}` (inviting and cancelling: browser only) |
| admin | `POST /api/projects`, `DELETE /api/projects/{id}`, `/api/admin/requests*`, `PUT\|DELETE /api/projects/{id}/members/{user_id}` |

## Session and sign-in

`User` = `{id, login, name, avatar_url, role: "admin"|"user"}`.
`Membership` = `{id, project_id, project_name, role: "owner"|"member", status: "pending"|"approved"|"rejected", note,
decision_note, requested_at, decided_at}` (memberships the user left are not listed).

| Method | Path | Body | Response |
|---|---|---|---|
| GET | `/api/session` | | `{signed_in, csrf, configured, github_enabled, password_enabled, user: User\|null, memberships: Membership[]}`. When signed in, also `email_enabled`, `notify_email`, `github_email`, `notify_email_pending`, `has_notify_address` (the caller's own addresses only) |
| POST | `/api/profile/email` | `{email}` | Browser only. Empty clears the notification email. A new address is pending until `GET /api/profile/email/confirm?token=` |
| GET | `/api/profile/email/confirm?token=` | | No login. 303 to `/profile`. The link is valid for 24 hours |
| POST | `/api/session/login` | `{username, password}` | Break-glass login, only when `APP_USERNAME` and `APP_PASSWORD` are both set (else 404). Signs in as a local admin (no GitHub id). Same as GET. 401 `Invalid login.` |
| POST | `/api/session/logout` | | same as GET, signed out with a new csrf |
| GET | `/api/auth/github/start?next=/path` | | 303 to GitHub (`scope=read:user`, a random `state` kept in the session). 404 when `GITHUB_CLIENT_ID`/`GITHUB_CLIENT_SECRET` are not set |
| GET | `/api/auth/github/callback?code=&state=` | | Checks the state, exchanges the code, reads `/user`, creates or updates the user (by GitHub id), signs in, 303 to `next` (a same-site path only, else `/`). Any failure: 303 to `/login?error=<message>` |

The callback URL is `PUBLIC_URL + /api/auth/github/callback` (or the request's own address when `PUBLIC_URL` is
not set). The GitHub token is used once to read `/user` and is not kept.

## Join requests and members

| Method | Path | Body | Response |
|---|---|---|---|
| GET | `/api/projects/directory` | | `{projects: [{id, name}]}`: every project, names only. A hidden one only for its members and the admin |
| POST | `/api/projects/{id}/join` | `{note?}` | 201 `{membership, notice}`. 400 while the user has a pending or approved membership anywhere ("One project at a time: …"), or for the admin. 404 for a hidden project |
| POST | `/api/projects/{id}/leave` | | `{notice}`. Leaves the project, or cancels a pending request |
| GET | `/api/projects/{id}/members` | | `{project_id, members: [{user: {id, login, name, avatar_url}, role, since}]}`, owners first. Members+. The Settings page shows it read-only to owners; the admin changes roles on the Admin page |
| PUT | `/api/projects/{id}/members/{user_id}` | `{role: "owner"\|"member"}` | `{members, notice}`. Admin |
| DELETE | `/api/projects/{id}/members/{user_id}` | | `{members, notice}`. Admin |
| GET | `/api/admin/requests` | | `{requests: [Membership + {user}]}`, the pending ones, oldest first. Admin |
| POST | `/api/admin/requests/{id}/approve` | `{note?}` | `{id, notice}`. Admin |
| POST | `/api/admin/requests/{id}/reject` | `{note?}` | `{id, notice}`. Admin. The note is shown to the person |
| GET | `/api/projects/{id}/invitations` | | `{invitations: [{id, login, avatar_url, invited_by, created_at, may_sign_in}]}`, the open ones, oldest first. Owner+. `may_sign_in: false`: the sign-in allowlist keeps the person out |
| POST | `/api/projects/{id}/invitations` | `{login}` | 201 `{invitation, notice}`. Owner+, browser only. A GitHub username; the invitation is tied to that account's GitHub id. 400 when GitHub has no such user, or they are in the project, asked to join, are invited already, or are an admin |
| DELETE | `/api/projects/{id}/invitations/{invitation_id}` | | `{id, notice}`. Owner+, browser only. 404 when it is not open |
| GET | `/api/invitations` | | `{invitations: [{id, project_name, invited_by}]}`: the caller's own open invitations |
| POST | `/api/invitations/{id}/accept` | | `{project_id, notice}`. Browser only. The caller becomes a member. 404 unless it is their own open invitation |
| POST | `/api/invitations/{id}/decline` | | `{id, notice}`. Browser only. 404 as above |

## API tokens and device login (`trun login`)

`ApiToken` = `{id, machine, prefix, created_at, last_used_at, revoked_at}`. A token is `tr_` + 40 URL-safe
characters. Only its SHA-256 and its first 8 characters (`prefix`) are stored. `last_used_at` is updated at
most once a minute.

| Method | Path | Body | Response |
|---|---|---|---|
| GET | `/api/tokens` | | `{tokens: ApiToken[]}`, the user's working tokens |
| POST | `/api/tokens` | `{machine}` | 201 `{token, api_token: ApiToken, notice}`. The token is in this response only |
| DELETE | `/api/tokens/{id}` | | `{id, notice}`. Revokes it: the next request with it gets 401 |
| POST | `/api/device/start` | `{machine}` | No login. At most 10 per address per 10 minutes (429). The address is the socket's peer; when the peer is in `TRUSTED_PROXIES` (comma list of IPs/CIDRs), it is the right-most `X-Forwarded-For` entry that is not a trusted proxy. With `TRUSTED_PROXIES` unset, `X-Forwarded-For` is ignored. `{device_code, user_code: "ABCD-EFGH", verification_url: PUBLIC_URL + "/device", interval: 5, expires_in: 600}` |
| GET | `/api/device?user_code=` | | `{user_code, machine, expires_at, approved}`. 400 when the code is wrong, expired or used |
| POST | `/api/device/approve` | `{user_code}` | `{machine, notice}`. The signed-in user approves the code |
| POST | `/api/device/token` | `{device_code}` | No login; the CLI polls every `interval` seconds. `{status: "pending"}`, then once `{status: "ok", token, token_id, user: User}` (a new API token named after the machine), then `{status: "expired"}`. An expired or unknown code is `expired` |

User codes use `ABCDEFGHJKMNPQRSTUVWXYZ23456789` (no 0/O, 1/I/L), are case-insensitive, and the dash is optional.
The device code is stored hashed.

## Projects (project.php, side nav, runner controls)

`Project` = `{id, name, github_repo: "owner/name"|"", installed: bool, base_branch, key_prefix, parallel: int,
review_threshold: int, auto_approve: bool, needs_design: bool, hidden: bool, runner: "on"|"stopping"|"off", hue: 0-7, initials, created_at, updated_at,
role, can_edit, can_propose, directory, checkout_skill, cypress_directory}`. In `GET /api/projects` each project
also has `pending_proposals` (a count for owners and the admin, null for a member).

**Creating a project** (admin only; the creator becomes its first owner):

```
POST /api/projects
{name, github_repo?, base_branch? = "main", key_prefix? = "T", parallel? = 1, review_threshold? = 3, auto_approve? = false, needs_design? = true}
```

- `name`: 1 to 80 characters. `key_prefix`: a letter, then letters and digits (tickets are `SH-1`, `SH-2`).
- `github_repo`: `owner/name` (a github.com URL or `.git` suffix is accepted). It is checked through the GitHub App
  before anything is created: not installed is 400 with `install_url`; the App not configured on this server is
  400 (leave `github_repo` out to create the project without a repository). See "GitHub repository" below.
- `parallel`: tickets in progress at once, 1 to 8. `review_threshold`: 1 to 50, agents review first once that
  many pull requests wait. `auto_approve`: legacy projects only (merge without a person).
- `needs_design`: `true` (default) for a project with a UI. It starts with a design theme (docs/design.md), and
  implement tickets wait for the design ticket. `false` for a project with no UI (an API, a library): no design is
  asked for and nothing waits. It can be changed later with `PUT /api/projects/{id}`; turning it off releases
  tickets waiting for the design.
- Every field is checked before the project is created: a 400 leaves nothing behind.
- `hidden` (only on `PUT /api/projects/{id}`; default `false`): only members, invited people and the admin can see that
  the project exists. Turning it on turns the public board off. A share link keeps working.
- **Legacy fields**, for projects the server's own agent runs from a local checkout: `directory` (an existing
  directory on the server), `checkout_skill` (a path inside it), `cypress_directory` (an existing directory outside
  it). Optional; GitHub projects leave them out (they are `""`).
- `trun project create --name Shop --repo acme/shop [--base main] [--prefix SH]` does the same.

| Method | Path | Body | Response |
|---|---|---|---|
| GET | `/api/projects` | | `{projects: Project[], current_id}`: the projects the user can see. current_id is the session's project, else the first, else null |
| POST | `/api/projects` | `{name, github_repo?, base_branch="main", key_prefix="T", parallel?, review_threshold?, auto_approve?}`; legacy: `directory`, `checkout_skill`, `cypress_directory` | 201 `{project, notice}`. Admin; the creator becomes an owner. See above |
| GET | `/api/projects/{id}` | | `{project, checkouts: [{field, label, path, problem, host}], documents: [{id, role, title, body, updated_at, agents_read, default, can_move}], style, style_page_url}`. Saved documents are listed; agents do not read them |
| PUT | `/api/projects/{id}` | any of the create fields. A field you leave out keeps its value. | `{project, notice}`. An unchanged `github_repo` is not checked again |
| DELETE | `/api/projects/{id}?confirm=yes` | | `{notice}`. Admin. 400 while it has tickets |
| PUT | `/api/projects/{id}/parallel` | `{parallel: 1-8}` | `{project}` |
| PUT | `/api/projects/{id}/auto-approve` | `{auto_approve: bool}` | `{project}` |
| PUT | `/api/projects/{id}/cypress-directory` | `{cypress_directory}` (`""` clears it) | `{project}` |
| POST | `/api/projects/{id}/start` | | `{project}`. Only turns the project on; the worker (`ticket-runner worker`) claims on its next tick. A GitHub project instead starts handing out jobs to its members' agents (see Jobs); a worker restart does not turn it off |
| POST | `/api/projects/{id}/stop` | | `{project}`. `runner` is `stopping` while a ticket is still in progress, else `off` |
| POST | `/api/projects/{id}/documents` | `{role: "skill"\|"knowledge", title, body}` | 400. Instructions and knowledge live in the repository |
| PUT | `/api/projects/{id}/documents/{doc_id}` | `{role, title, body}` | `{id, notice}` |
| DELETE | `/api/projects/{id}/documents/{doc_id}?confirm=yes` | | `{notice}` |
| GET | `/api/projects/{id}/style` | | `{style}` (raw HTML, `""` when none) |
| PUT | `/api/projects/{id}/style` | `{style}` or `{remove: true}`. An empty style removes it. | `{notice}` |
| DELETE | `/api/projects/{id}/style` | | `{notice}` |
| GET | `/api/projects/{id}/style-page` | | **text/html**: the raw page with a sandbox CSP. Frame it with `<iframe src=...>`. 404 text when there is none |

## GitHub repository, ticket-runner.yml and skills

A project is a GitHub repository (`github_repo`, `owner/name`), read through the server's GitHub App
(docs/github-app.md). The server only reads GitHub. `directory` and the other old fields still work for the
projects the server runs itself.

- **Linking.** `github_repo` on create or edit takes `owner/name` (a `https://github.com/owner/name(.git)` URL is
  accepted too; `""` unlinks it). The server checks that the App is installed on it
  (`GET /repos/{owner}/{name}/installation`):
  - not installed: 400
    `{error: "The GitHub App is not installed on acme/shop. Install it on GitHub, then check again.", install_url: "https://github.com/apps/<slug>/installations/new", github_repo}`,
    and nothing is saved;
  - the App is not configured on this server: 400 with a message;
  - installed: the installation id is stored, and ticket-runner.yml is read right away.
- **`review_threshold`**: 1–50, default 3.
- **`ticket-runner backfill-repos`** fills `github_repo` for existing projects from their checkout's origin. It
  reads only local git config.

| Method | Path | Body | Response |
|---|---|---|---|
| GET | `/api/projects/{id}/github` | | `GitHubView` (below). Members+ |
| GET | `/api/projects/{id}/skills/{path}` | | `{path, kind: "always"\|"when_relevant", size, sha, content, fetched_at}`, the cached text. 404 when it is not cached. Members+ |
| GET | `/api/projects/{id}/knowledge` | | `{folder, commit, fetched_at, github_repo, base_branch, warnings, pages: [{path, title, size, sha}]}`. Members+ |
| GET | `/api/projects/{id}/knowledge/{path}` | | `{path, title, size, sha, content, fetched_at, commit}`. 400 when the path is outside the knowledge folder. Members+ |
| POST | `/api/projects/{id}/github/refresh` | | `GitHubView + {notice}`. Reads ticket-runner.yml and the skills again. Owner+. 400 without a repo, 503 when the App is not configured |
| GET | `/api/projects/{id}/export` | | `{files: [{path, content}]}`. Owner+ |
| GET | `/api/projects/{id}/export?format=zip` | | the same files as `application/zip` (attachment) |

`GitHubView`:

```
{github_repo, app_configured: bool, installed: bool, install_url, default_branch, base_branch,
 config: {sha,            // blob sha of ticket-runner.yml at the base branch head; "" when the file is missing
          json: object|null,   // the normalised config (defaults filled in); null when invalid or not read yet
          error: "",       // e.g. "ticket-runner.yml line 3 (review.merge_method): must be 'merge', 'squash' or 'rebase'"
          warnings: [],    // e.g. "missing.md was not found on main."
          checked_at,
          from_file: [],   // top-level keys the file names; empty when there is no file
          defaults: bool}, // true when there is no file and no error
 skills: [{path, kind, size, sha}],
 design}   // the project's design state, as GET /api/projects/{id}/design (docs/design.md)
```

**ticket-runner.yml** (all optional; a missing file means the defaults):

```
version: 1                       # must be 1
base_branch: main
requires: [git, node >= 20]      # "tool" or "tool OP version"; OP is one of >= <= == != > <
skills: {always: [AGENTS.md], when_relevant: [docs/skills/]}   # default always: [AGENTS.md]; "dir/" = every .md under it
knowledge: docs/knowledge/       # folder or file of Markdown pages; unset: docs/knowledge/ when that folder is on the base branch; false turns it off
setup: [npm ci]                  # a string is a one-item list
test: npm test                   # default unset: the agent names its own
build: [npm run build]           # must pass before push (was "Required build command:" in a skill)
services: {up: ..., down: ...}
cleanup: [...]
after_merge: [...]               # was "After merge command:" in a skill
pull_request: {required_sections: [Screenshots], skill_must_change: .agents/skills/project/SKILL.md,
               required_checks: [test]}   # the CI checks that must pass; default: every check on the pull request
review: {merge_method: merge|squash|rebase,     # default merge
         user_test: |                       # how the reviewer uses the app by hand: start it, where to open it,
           npm run dev                      # what to sign in with. Goes into the review brief. Default: the
           Open http://localhost:5173}      # reviewer works it out from the README and AGENTS.md
```

- Unknown fields are refused.
- Errors give the line and the field.
- Skills are capped at 50 files of at most 512 KB each.
- Knowledge pages are capped at 50 `.md` files of at most 200 KB each. The Knowledge page lists anything left out.
- An invalid file clears `config.json` and keeps the skills from the last good read.

**Export** files (`trun export` commits them and never overwrites a file already in the clone):
- `AGENTS.md`, `CLAUDE.md` (`@AGENTS.md`), `docs/knowledge/README.md` and `docs/knowledge/overview.md` from `templates/knowledge/`;
- each saved skill document that is not the old default, as `docs/<title-slug>.md`, linked from `AGENTS.md`;
- each saved knowledge document that is not the old default, as `docs/knowledge/<title-slug>.md`;
- the style page as `docs/style.html`;
- `ticket-runner.yml` only when a saved setting differs from the defaults, and only those keys.

## GitHub webhook

`POST /api/github/webhook`. It needs no login.

- **Signature:** `X-Hub-Signature-256` must be the HMAC-SHA256 of the body with `GITHUB_WEBHOOK_SECRET`, compared in
  constant time. A bad or missing signature gets 401. When no secret is configured, the response is 503.
- **Deliveries:** each `X-GitHub-Delivery` is handled once. A repeat gets `{ok: true, duplicate: true}`. Delivery ids
  are kept for 7 days. A delivery that fails (500) is forgotten, so GitHub's redelivery is handled.
- **Events** (`X-GitHub-Event`). The response is `{ok: true, result}`.
  - `installation` (created, deleted, suspend, unsuspend) and `installation_repositories`: set or clear the
    projects' installation id.
  - `push` to a project's base branch: marks the config stale; the worker's next tick reads ticket-runner.yml and the skills again.
  - `pull_request`, `pull_request_review`, `pull_request_review_comment`, `issue_comment` (on a pull request),
    `check_run`, `check_suite` and `status` on a project repository: update the `pr_state` cache:
    `{repo, number, head_ref, head_sha, state, merged, mergeable, author_login, reviews: {by_user, approved,
    changes_requested}, checks: {total, pending, success, failure, names_failed, runs, urls}, comments: [{id, author,
    body, created_at, url, kind: review|inline|comment, state, bot}]}`.
    A new head sha starts with no checks. `check_suite` reads every check of the sha again through the App.
  - Every `pr_state` change runs the CI gate for the in-review tickets of that pull request (see Jobs). A `need_help` ticket of that pull request becomes `done` when every one of its pull requests is merged.
  - Anything else: `result: "ignored"`.

The worker polls as a fallback, without the App it skips this. It reads ticket-runner.yml again for every
project last checked more than 10 minutes ago. It refreshes `pr_state` (reviews, comments and checks) for the pull
requests of tickets that are not done, at most 50 per tick, each at most every 5 minutes. After an approving
`pull_request_review` webhook, if GitHub still reports the pull request as waiting for a required review, the
next tick reads that pull request again (`reread_soon`) instead of waiting out the 5 minutes.

## Board and tickets (index.php, chat.php)

`GET /api/projects/{id}/board?epic=E01` makes this the session's project and runs `reconcile_runner` (settles stopping projects). `runner_error` says
when a project is on but no worker is running.
It returns:

```
{project: Project, role, can_edit, can_propose, pending_proposals: int|null (owners), runner_error: "", directory_missing: bool,
 checkout_problems: [{field, label, problem, message}],
 epic_filter: "" | "E01",              // unknown epics are ignored
 epics: [{id, name, description, hue, done, total}],
 columns: [{status, label, count, tickets: Card[]}],   // todo, in_progress, ready_for_review, in_review, need_help, done (ready_for_review and in_review show tickets whose status is in_review; need_help is the Needs human column: human_approval, need_help, and in_review with owner_wait_note)
 total, requirements: {id: text}, glossary: {term: definition},
 needs_you: [{kind: "answer"|"approve"|"github_approve", key, pr_url?}]}
 // answer: Needs human tickets you can answer. approve: human-approval tickets, for owners.
 // github_approve: an in_review ticket with owner_wait_note, one row per pull request that still needs a
 // required review. pr_url is rebuilt from a pull request stored on the ticket and is always https://github.com/.
 // Shown to requested reviewers and code owners of the protected files who are members, except the pull
 // request author. When none of those people are members, the project's owners (and the admin) see it.
 // Public and shared boards do not include needs_you.
```

`Card`:

```
{key, id, project_id, status, summary, description, epic, epic_name, epic_description, epic_hue,
 phase, priority, estimate_days, estimate_label, max_minutes, bug_of, help_note,
 blocked_from: ""|"in_progress"|"in_review", blocked_from_label: string,   // need_help only: the column it blocked from
 help_steps: string, help_reply: string,   // need_help only: the latest steps, and the suggested requeue text
 help_ready: {kind, summary, at, sha, reply}|null,   // need_help only: a pull request change that may mean the cause is fixed
 evidence,
 pr_urls: [], prs: [{url|null, number|null, label, host}], pr_comments: [{author, body, url|null}],
 review_first: bool, depends_on: [keys], blockers: [{key, status}],   // blockers only on to-do cards
 spec: object|null, criteria: [{id, criterion, verification, threshold, covers: []}],
 requirements: [{id, text, proved_by: [ac ids]}], files: [File], has_chat: bool, editable: bool,
 created_at, updated_at,
 // the jobs API (GitHub projects; null / "" otherwise):
 claim: Person+Run|null,      // in progress: who is implementing it
 reviewer: Person+Run|null,   // in review: who is reviewing it
 author: Person|null,         // whose agent opened the pull request
 assignee: Person|null,       // an owner's assignment: that member's agent gets it first, nobody else's
 approved_by: Person|null,    // in review: approved, waiting for a merge job
 merging: bool,               // a merge job holds it
 ci_state: ""|"pending"|"passed"|"failed"|"none", review_rounds,
 usage_total: {input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, total_tokens, cost_usd, runs}|null,
 human_need: {kind, label, action, next, progress, pr_url, move_to_todo, can_act, who_can_act}|null,   // Needs human only
 // board only:
 position (1-based in its column), movable, can_move_up, can_move_down}
```

`Person` = `{id, login, avatar_url}`. `Run` adds `{machine, agent, model, since, last_heartbeat, lease_expires_at}`.

`File` = `{id, filename, mime, size, is_image, url: "/api/files/{id}", created_at}`

**Ticket form.** `TicketInput` has the same fields as the PHP form:
`{summary, description, epic, phase, priority, estimate, max_minutes, bug_of, depends_on: [keys], goal,
short_name, why, provides, terms, scope_in, scope_out, deliverables, tools, entities, decisions, looks, checks,
dod, requirements, criteria: [{id, criterion, verification, threshold, covers}], metrics: [{name, target, how}]}`.
- Multi-line fields are newline-separated text.
- `requirements` is one id per line.
- `covers` is a comma-separated text.
- The PHP posted names (`ac_id: []`, `metric_name: []`, ...) are also accepted.

| Method | Path | Body | Response |
|---|---|---|---|
| GET | `/api/projects/{id}/board?epic=&tickets=` | | see above. `tickets=0` keeps column counts and project details, and leaves each column's `tickets` empty so the page can load cards separately |
| GET | `/api/projects/{id}/tickets?column=&epic=&q=&offset=&limit=&label=` | | `{column, label, count, tickets: Card[], offset, limit, has_more, q, epic_filter}`. `column` is required (`todo`, `in_progress`, `ready_for_review`, `in_review`, `need_help`, `done`). Older names `human_approval` and `waiting_for_owner` still list that subset of Needs human. `label` filters Needs human: `approve_work`, `approve_github`, `fix_problem`. Tickets the caller can act on come first. `q` matches key, summary or description, case-insensitive. `limit` defaults to 20, max 50. `offset` defaults to 0 |
| GET | `/api/projects/{id}/ticket-form?epic=&bug_of=KEY` | | `{input: TicketInput, details_open, options}`. `bug_of` pre-fills "Report a bug" |
| POST | `/api/projects/{id}/tickets` | `TicketInput` (JSON), or multipart with field `data` = TicketInput JSON plus `files` | 201 `{key, notice}`. If the files fail, you get 400 `{error, key}` and the ticket stays |
| GET | `/api/tickets/{key}` | | `{ticket: Card, editable, role, can_edit, can_propose, input: TicketInput\|null, details_open, needed_by: [{id, title}], options\|null}`. `input` is null while the ticket is in progress. `input` is the ticket's form JSON: `trun propose edit` merges a partial change over it and sends it back with `PUT` |
| PUT | `/api/tickets/{key}` | `TicketInput` (JSON or multipart like create) | `{key, notice}` |
| DELETE | `/api/tickets/{key}?confirm=yes` | | `{notice, affected: [keys that lost the dependency]}` |
| POST | `/api/tickets/{key}/move` | `{direction: "up"\|"down"\|"place", position?: 1-based}` | `{key}` |
| POST | `/api/tickets/{key}/requeue` | `{answer?}` (need_help only) | `{key}`. Moves the ticket to to-do. When `help_ready` is set, the board fills `answer` with `help_ready.reply`; the caller may edit it. The server never requeues by itself. |
| POST | `/api/tickets/{key}/human-approve` | `{}` | `{key, status, notice}`. Owner, browser only. Moves `human_approval` to `in_review`. |
| POST | `/api/tickets/{key}/human-changes` | `{text}` | `{key, status, notice}`. Owner, browser only, same as Approve. Needs a text. Moves `human_approval` to `todo` with that text. The branch and pull request stay. |
| POST | `/api/tickets/{key}/stop` | | `{key}`. Stops the agent and returns the ticket to to-do. 400 when it is not running |
| GET | `/api/tickets/{key}/history` | | `{key, events: Event[]}`, oldest first. Members+ |
| PUT | `/api/tickets/{key}/assignee` | `{user_id: int\|null}` | `{key, assignee: Person\|null, notice}`. Owner+. 400 when the user is not an approved member of the project |
| GET | `/api/tickets/{key}/chat` | | `{ticket: {key, summary, status, project_id}, entries: [{role: agent\|you\|tool\|note, text}]}` |

For a member, create, edit, delete and requeue return 202 `{proposal, notice}` instead (see Proposals).

## Public boards and share links

Both are off by default. Existing projects stay private. These reads need no login, never run `reconcile_runner`,
and never change the session's current project. They are built from a short list of allowed fields: they do not
reuse the signed-in board or `ticket_out()`. A private project's public address, and a wrong, replaced or
turned-off share link, all answer 404 `{"error": "This board is not available."}`. The HTML pages for those
addresses also answer 404 with *This board is not available*. The same address is limited
per client (429). Responses carry `X-Robots-Tag: noindex`. Share-link responses also send `Referrer-Policy: no-referrer`.
Share codes are at least 128 bits and are not written to logs.

`GET /api/public/projects` lists every project whose board is public:

```
{projects: [{id, name, hue, initials}]}
```

Private projects are left out. The side bar uses this list so anyone who can open a public board can also find it there.

`GET /api/public/projects/{id}/board` (only when the owner turned the public board on):

```
{name, columns: [{name, count, tickets: [{key, title, priority, label, action, next, progress, pr_url}]}]}
```

`GET /api/share/{code}` signed out: `{name, columns: [{name, count, tickets: [{key, title, priority, label, action, next, progress, pr_url}]}]}`.
Signed in: `{redirect: "/projects/{id}/board"}`.

`GET /api/share/{code}/tickets/{key}` signed out:

```
{key, title, details, status, priority, epic, dependencies: [keys], goal,
 scope: {in: [], out: []}, acceptance_criteria: [{id, criterion, verification, threshold}],
 label, action, next, progress, pr_url}
```

A ticket in Needs human has `status: "Needs human"`, the label, what to do, what happens next, and how far it is. Action buttons are not on the public or shared board. A `need_help` ticket still hides its note. Signed in: `{redirect}` to the same ticket on the real board.

| Method | Path | Body | Response |
|---|---|---|---|
| GET | `/api/projects/{id}/sharing` | | `{public_board, public_url, share_url}`. Owner+. Empty URLs when off |
| PUT | `/api/projects/{id}/public-board` | `{enabled}` | same. Owner+. Takes effect on the next request. 400 when turned on while the project is hidden |
| POST | `/api/projects/{id}/share-link` | | same. Owner+. 400 when a link is already on |
| POST | `/api/projects/{id}/share-link/replace` | | same. Owner+. The old code stops working |
| DELETE | `/api/projects/{id}/share-link` | | same. Owner+. The link stops working on the next request |

`Event` = `{id, project_id, ticket_key, kind, label, detail: object, user: {id, login, avatar_url}|null, created_at}`.
Kinds: `proposal_created|proposal_approved|proposal_rejected|proposal_withdrawn`, and the changes themselves,
made by an owner directly or by an approved proposal (`detail.proposal` then names it): `ticket_created`,
`ticket_edited`, `ticket_deleted`, `ticket_requeued`, `ticket_assigned`, `requirement_added|edited|deleted`, `import`,
`draft_queued`. The jobs API adds `job_claimed`, `job_released`, `job_expired`, `job_done`, `job_need_help`,
`job_draft`, `job_merged`, `merge_failed`, `merge_not_ready`, `review_approved|changes_requested|merged`, and the CI gate's own (no user): `ci_passed`, `ci_failed`,
`ci_none`, `merged`, `pr_closed`, `changes_requested`, `not_mergeable`, `approval_void`.
Events with no ticket (requirements, imports, drafts) have `ticket_key: ""`.

`options` = `{epics: [{id, name, description}], dependency_groups: [{group, label, tickets: [{key, summary,
status}]}], missing_dependencies: [], priorities: [], requirements: {id: text}, max_minutes_default}`

## Files

| Method | Path | Body | Response |
|---|---|---|---|
| POST | `/api/tickets/{key}/files` | multipart, one or more `files` | 201 `{files: File[]}`. At most 10 per ticket, 8 MB each |
| DELETE | `/api/files/{id}` | | `{id}` |
| GET | `/api/files/{id}` | | the bytes. Images are inline with their mime type. Any other file is `application/octet-stream` with `Content-Disposition: attachment`. Members of the ticket's project |

## Import

| Method | Path | Body | Response |
|---|---|---|---|
| POST | `/api/projects/{id}/import?check=1` | multipart, `work_items` = the JSON file (≤ 4 MB) | `{checked: true, work_items, epics, requirements_only, requirements: {added, updated, unchanged, removed} (counts), result, notice: "OK: ... Nothing imported."}`. The import runs and is rolled back, so `result` is exactly what it would do |
| POST | `/api/projects/{id}/import` | same | `{checked: false, result: {created, updated, unchanged, skipped, missing, epics, requirements: {added, updated, unchanged, removed}, requirements_only?}, notice}` |
| GET | `/api/projects/{id}/export/requirements` | | Members. The requirement catalogue as a requirements-only work items file, `Content-Disposition: attachment; filename="<project-slug>-requirements-YYYYMMDD.json"` |
| GET | `/api/projects/{id}/export/backlog` | | Members. The whole backlog as a work items file, `filename="<project-slug>-backlog-YYYYMMDD.json"` |

For a member, a real import (not `check=1`) returns 202 `{proposal, notice}`; the form may carry `reason` and
`from_ticket` fields.

`created`, `updated`, `unchanged` and `missing` are lists of keys. `skipped` is an object `{key: status}` (the item was left alone because the ticket is in that status).
`result.requirements` lists requirement ids: `added` (new), `updated` (the file defines the id and it differed, or it
was added on the board: the file wins), `unchanged`, and `removed` (ids from an earlier file that a full import no
longer has; board requirements are never removed).

A **requirements-only file** has a `requirements` object and no `work_items` (missing or `[]`). Importing it merges
its requirements into the catalogue (added or replaced by id, nothing removed) and changes nothing else: no
tickets, epics or other backlog fields. The result has `requirements_only: true`. Members propose it like any import.

**Export files** are work items documents that this import accepts as they are:

- requirements: `{project, version, exported_from, requirements: {id: {text, kind, priority, source, origin}}, work_items: []}`.
  `origin` is `board` or `file`; import ignores it (imported requirements count as from a file).
- backlog: also `overview`, `conventions`, `global_definition_of_done`, `glossary`, `tech_stack` (when set), `epics`,
  and `work_items`: one per ticket with a work item key (`WI-NNN`) and spec, in board file order (sort order, then
  key), with the ticket's current title, description, epic, phase, priority, estimate and dependencies over its
  stored spec. Statuses are not exported. `excluded: [{key, title, reason, needed_by?}]` lists the tickets left out
  (board and draft tickets such as `S-12`, items without acceptance criteria, items that would fail the import
  checks); dependencies on them are dropped and named in `needed_by`.
- `exported_from: {instance (PUBLIC_URL or ""), project, exported_at}` and `excluded` are ignored by import.

## Requirements and drafts (requirements.php)

| Method | Path | Body | Response |
|---|---|---|---|
| GET | `/api/projects/{id}/requirements?state=&kind=` | | see below |
| POST | `/api/projects/{id}/requirements` | `{kind, priority?, area?, id?, text, source?}` | 201 `{id, notice}`. An empty id gets the next free one |
| PUT | `/api/projects/{id}/requirements/{rid}` | `{kind, priority, text, source}` | `{id, notice}` |
| DELETE | `/api/projects/{id}/requirements/{rid}` | | `{id, notice}` |
| POST | `/api/projects/{id}/drafts` | `{ids: [rid], note?}` | 201 `{id, notice}` |
| POST | `/api/projects/{id}/drafts/{draft}/accept` | | `{id, created: [keys], notice}` |
| POST | `/api/projects/{id}/drafts/{draft}/discard` | | `{id, notice}` |
| POST | `/api/projects/{id}/drafts/{draft}/retry` | | `{id, notice}` |

For a member, requirement add/edit/delete and draft queue return 202 `{proposal, notice}`. Draft
accept/discard/retry stay owner-only. `trun requirement add --project ID --kind K --text "…"` and
`trun requirement list --project ID` call these routes.

**Requirement fields** (services/reqcatalog.py):

| Field | Values | Error (400) when wrong |
|---|---|---|
| `kind` (required) | `functional`, `non-functional`, `business`, `constraint`, `interface`, `data`, `transition`. An edit may keep an older kind the catalogue already has | "Choose a requirement type." |
| `text` (required) | 1 to 2000 characters; `\r\n` becomes `\n`, trimmed | "A requirement needs a text of 1 to 2000 characters." |
| `priority` | `must`, `should`, `could`, or `""` | "Priority must be must, should or could." |
| `source` | up to 200 characters (whitespace runs become one space) | "The source must be 200 characters or fewer." |
| `area` (add only) | up to 10 letters or digits, uppercased | "The area is up to 10 letters or digits, like RSK." |
| `id` (add only) | uppercased; empty = the next free one | "Requirement X needs an id like FR-REG-04." / "X is already a requirement." |

- **Id format:** a letter, up to 9 more letters or digits, then 1 to 3 parts of 1 to 10 letters or digits, each
  after a `-`: `FR-04`, `FR-REG-04`, `NFR-SEC-01` (regex `[A-Z][A-Z0-9]{0,9}(-[A-Z0-9]{1,10}){1,3}`).
- **Generated ids:** the kind's prefix, the area if given, then the next number, two digits at least:
  functional `FR`, non-functional `NFR`, business `BR`, constraint `CON`, interface `IFR`, data `DR`,
  transition `TR`. `FR-03` after `FR-02`; `FR-RSK-01` with area `RSK`.
- The id never changes on edit. Delete is refused while a ticket lists the requirement ("X is delivered by …")
  or an open draft works on it. Edit and delete of an unknown id: "That requirement does not exist."
- Requirements added here carry `origin: "board"`: a later full import keeps them. A draft takes 1 to 20
  requirement ids and a note of up to 4000 characters.

The GET response:

```
{project_id, kinds: {kind: label}, priorities: {p: label}, states: {state: label},
 counts: {none, todo, in_progress, in_review, done}, unproved, total,
 filter: {state, kind},      // state: none|todo|in_progress|in_review|done|unproved|""
 kinds_present: [kind],
 rows: [{id, requirement: {text, kind, priority, source, origin?}, in_catalogue, in_draft,
         tickets: [{key, status, criteria: []}], state, state_label, unproved, can_delete}],
 drafts: [{id, status, status_label, requirement_ids, note, error, created_at, created_keys,
           plan|null, can_accept, can_retry, can_discard}],
 runner_on, stopped_with_open_drafts, has_directory, role, can_edit, can_propose}
```

## Proposals

A member's change, or their agent's (bearer token), is stored as a proposal (`change_requests`) for an owner to
approve. Every write body above may carry `reason` (≤ 2000 characters) and `from_ticket` (a ticket key of the same
project the agent was working on). For `DELETE`, pass them as query parameters.

- **Checked twice.** On submit the change is run with the direct path's own code inside a transaction that is then
  rolled back, so an invalid proposal gets the same 400 message as an owner would. Approval runs the change again,
  for real, in one transaction with the decision: everything applies or nothing does.
- **Kinds:** `ticket_create`, `ticket_edit`, `ticket_delete`, `ticket_requeue`, `requirement_add`,
  `requirement_edit`, `requirement_delete`, `import`, `draft_queue`.
- **Payloads:** `TicketInput` for ticket create/edit; `{answer}` for requeue; `{kind, priority, area?, id?, text,
  source}` for requirements; `{ids, note}` for drafts; the work items document for import (shown as
  `{summary: {project, work_items, epics, requirements}}`); `{}` for deletes.
- **In progress.** Proposing an edit, delete or requeue of an in-progress ticket is refused, and so is approving
  one while the ticket is in progress (400 "A ticket that is in progress cannot be changed by a proposal. …").
- **Stale.** An edit, delete or requeue records its target's `updated_at` (tickets) or a hash of the stored
  requirement. When the target changed (or is gone), the proposal is `stale`; approving it then gives 409
  `{error, stale: true, current}` unless the body has `force: true`.
- **Files.** A member's ticket create or edit may carry files (multipart, like the direct path, same limits:
  8 MB each, 10 per ticket). They wait in `DATA_DIR/proposals/<id>/`, move into the ticket's attachments on
  approval, and are deleted on reject or withdraw.

`Proposal`:

```
{id, project_id, project_name, kind, kind_label, target_key ("" for creates, import, drafts), payload,
 files: [{filename, size}], base_updated_at,
 proposer: {id, login, avatar_url}, via: "web"|"agent", from_ticket, reason,
 status: "pending"|"approved"|"rejected"|"withdrawn",
 decided_by: {id, login, avatar_url}|null, decided_at, decision_note,
 result: object|null,        // e.g. {key: "A-7", files: 2, edited: true}, {id: "FR-03"}, {draft_id}, {import: {...}}
 created_at, updated_at,
 stale: bool,                 // pending only
 current: object|null,        // pending edits/deletes/requeues: the target now ({key, status, updated_at, help_note, input} or the requirement)
 diff: [{field, label, old, new}],   // pending edits: fields that differ between the target now and the proposal
 fields: [{field, label, value}],    // creates, requeue and drafts: the filled-in fields
 editable: bool}              // pending, and an owner can edit then approve it
```

| Method | Path | Body | Response |
|---|---|---|---|
| GET | `/api/projects/{id}/proposals?status=` | | `{project_id, role, can_decide, pending: int\|null, proposals: Proposal[]}`, newest first. Owners see all, members only their own |
| GET | `/api/me/proposals?status=` | | `{proposals: Proposal[]}`: the caller's own, across projects |
| GET | `/api/proposals/{id}` | | `{proposal, can_decide}`. The proposer, or an owner of its project; anyone else 404 |
| POST | `/api/proposals/{id}/approve` | `{payload?, note?, force?}` | `{proposal, notice}`. Owner+ (a member 403). `payload` replaces the proposal's (edit then approve) and is checked the same way. 400 with the service message when it no longer applies; 409 when stale |
| POST | `/api/proposals/{id}/reject` | `{note?}` | `{proposal, notice}`. Owner+ |
| POST | `/api/proposals/{id}/withdraw` | | `{proposal, notice}`. The proposer only (others 403), while pending |

## Jobs (agents on people's machines)

For projects with a `github_repo`, the server never starts an agent. Members' `trun` take jobs here; the full
protocol, with examples, is in `docs/agents-protocol.md`. Projects without a `github_repo` keep the server-run
agent (the worker's `run_once`) exactly as before.

A project hands out jobs only when it has a `github_repo`, the App installed, no `config_error`, and `runner` is
`on`. The ticket statuses stay the same five; in review, `ci_state` says `pending` (awaiting CI) or `passed`
(ready for review), `reviewer` is set while someone reviews it, and `approved_by` is set once a reviewer approved
it but did not merge it (a **merge job** then merges it; `merging` while one runs).

Job kinds: `implement`, `review`, `draft` and `merge`. A merge job is offered **first**, before everything else (it
needs no agent): to any approved member, for an approved ticket whose CI passed, whose pull request is open and
not known to conflict (GitHub's `mergeable` true, or null while GitHub is still computing it), whose head is still
the approved commit, and that no other merge job holds. `--match-head-commit` keeps a merge with an unknown
`mergeable` safe: GitHub refuses it when it conflicts or the head moved. `trun` runs
`gh pr merge <pr_url> --<merge_method> --match-head-commit <head_sha>` itself and reports `merge`. A new commit after
the approval voids it: the ticket is ready for review again once its CI passes.

`Usage` = `{input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, cost_usd?, model?, source:
"measured"|"self_reported"}`: the run's running totals so far (not deltas). Every body below may carry `usage`.

| Method | Path | Body | Response |
|---|---|---|---|
| POST | `/api/jobs/next` | `{machine, agent, kinds?: ["implement","review","draft","merge"], project_id?, model?, review_model?, usage_limit_until?}` | 200 `Job`, or 204 when there is nothing to do. 403 when the caller is not an approved member (the admin may name any project). 429 `{error, reason: "budget", budget: BudgetStatus}` with `Retry-After` (seconds to the reset) when the caller's token budget is reached and there is no merge job (merges use no tokens); not when only merges were asked for. `model` / `review_model` are stored on the run and shown on the ticket while it is worked on; later usage may replace `model` with the one the agent reported. `usage_limit_until` is the local reset time of this agent's own usage limit; the board then shows the machine as waiting until then |
| POST | `/api/jobs/{run_id}/github-token` | | `{token, expires_at}`. A GitHub App installation token for this job's repository only, gone within the hour. 409 `{error, reason: "app_read_only"}` when the installation may only read. 429 when a token was already issued for this run in the last 5 minutes. The token is never stored and never written to the ticket history |
| POST | `/api/jobs/{run_id}/heartbeat` | `{usage?}` | `{run_id, lease_expires_at}`. Extends the lease by `JOB_LEASE_SECONDS` (300) |
| POST | `/api/jobs/{run_id}/log` | `{lines: [string]}` | `{run_id, bytes}`. Appended to the ticket's agent log (the chat view). At most 256 KB a call. Also within 10 minutes after the run ended (the agent's last words come after its report) |
| POST | `/api/jobs/{run_id}/usage` | `{usage}` | `{run_id, usage}`. The run's final totals, open or ended within the hour: `trun` sends them when the agent exits, after its report. Each count only grows |
| POST | `/api/jobs/{run_id}/release` | `{reason, usage?, usage_limit?}` | `{run_id, notice}`. Implement: back to to-do, branch and pull request kept. Review: the reviewer is cleared. Draft: queued again. `usage_limit: true`: the ticket note is the short reason, and attempt counts do not change |
| POST | `/api/jobs/{run_id}/report` | `{kind: "done", pr_urls: [url], test_cmd, test_output?}` | `{run_id, key, status: "in_review", ci_state, notice}`. 400 with every problem; the ticket stays in progress |
| POST | `/api/jobs/{run_id}/report` | `{kind: "need_help", note, steps?, reply?, needs_person?}` | `{run_id, notice}`. The note is kept. After `AGENT_HELP_ATTEMPTS` (or at once when `needs_person` is true) the ticket is `need_help`. `steps` and `reply` are stored when given. A report with only `note` is still accepted. A draft fails |
| POST | `/api/jobs/{run_id}/report` | `{kind: "review", outcome: "approved"\|"changes_requested"\|"commented_approve", merged?, note?}` | `{run_id, key, status, notice}`. Verified on GitHub first: 400 when it does not match. Approved but not merged: the ticket stays in review, approved at the pull request's head commit, and is not reviewed again; a merge job merges it |
| POST | `/api/jobs/{run_id}/report` | `{kind: "draft", answer: object\|string}` | `{run_id, draft_id, status: "ready"\|"failed", error, notice}` |
| POST | `/api/jobs/{run_id}/report` | `{kind: "merge", merged: bool, error?}` | `{run_id, key, status, notice}`. `merged: true` is checked on GitHub (every pull request of the ticket merged): done, else 400. `merged: false` releases the merge for the next member, with the error kept; after 3 failures in a row the ticket needs human (`need_help`) with the error and the steps. Exception: when `mergeable` was unknown at claim time and the error says GitHub was still computing mergeability, the failure does not count (run outcome `merge_not_ready`) and the server reads the pull requests through the App right away. When the error says there is a conflict, the server re-reads the pull requests whatever the stored `mergeable` value was; if GitHub confirms the conflict, the ticket goes back to to-do (rebase) and the failure does not count. Otherwise the next merge job tries again. A branch-policy refusal always counts |
| GET | `/api/jobs/mine` | | `{runs: [{run_id, kind, project_id, ticket_key, draft_id, machine, agent, started_at, last_heartbeat, lease_expires_at, ended_at, outcome, usage}]}`: the caller's open runs |

A run belongs to whoever took it: anyone else gets 404. A run that ended (reported, released, expired, or its
ticket moved on) gets 409.

`Job`:

```
{run_id, kind: "implement"|"review"|"draft"|"merge", project: {id, name, github_repo, base_branch},
 lease_expires_at, lease_seconds, config: <the normalised ticket-runner.yml>,
 ticket?: {key, summary, description, status, branch, pr_urls, depends_on, acceptance_criteria, requirements,
           review_rounds, max_minutes: int|null, files: [{id, filename, url}]},
 draft?: {id, requirement_ids, note},
 review_mode?: "approve"|"comment",    // review jobs: "comment" in a single-member project
 merge_method?: "merge"|"squash"|"rebase",   // review and merge jobs
 pr_url?, head_sha?, pull_requests?: [{pr_url, head_sha}],   // merge jobs: what to merge, at which commit
 brief: "<markdown for the agent: the ticket, the skills, the rules, the commands>"}
```

**Server checks on `report done`** (through the App): each URL is an open pull request of the project's
repository whose head branch is the ticket key; the body has `## Testing` with the exact `test_cmd`, and
`## Acceptance criteria` / `## Requirements` when the ticket has them, plus `pull_request.required_sections`;
`pull_request.skill_must_change` is among the changed files; when knowledge is on, a file under that path changed or the body has a non-empty `## Knowledge` section; no paths that differ only by case; no conflict markers
in the added lines. The test output is stored as the ticket's evidence, labelled "Agent-reported test run (not
proof; CI is)".

**CI gate** (every `pr_state` change, and the worker for the no-CI timeout), for in-review tickets:
- merged: done; closed without merge: need_help;
- a `need_help` ticket whose pull requests are all merged also becomes done, on the webhook and on the worker's jobs tick if the merge was already stored; a `need_help` ticket with an open pull request, or with only some of its pull requests merged, stays `need_help`;
- a changes-requested review or a comment after the review started, by someone other than the author or the
  active reviewer: back to to-do, ahead of the queue, with the comments;
- a new commit after an approval: the approval is void (and a running merge job ends); ready for review again
  when the new commit's CI passes;
- conflicts (`mergeable` false): back to to-do with a "rebase on the base branch" note (any approval is dropped);
- any failed check (only `required_checks` when listed): back to to-do with the failed checks and their links;
- every check passed: `ci_state` passed (ready for review);
- no checks for `CI_NONE_MINUTES` (30): need_help "This repository has no CI checks on the pull request.".

The worker also expires leases every tick: an implementation goes back to to-do with a "continue" note (after
`AGENT_QUIET_RETRIES` returns it needs human), a review frees the ticket, a merge is free for the next member, a
draft is queued again. The same tick marks a `need_help` ticket done when every one of its pull requests is
already merged.

## Usage (token usage, the /usage page)

Every job run's usage, as stored by the jobs API. Visibility is decided by the server:
- the admin sees every run;
- an owner sees every run of the projects they own (and their own runs elsewhere);
- a member sees only their own runs, plus `project_totals`: one total per project they are a member of, everyone's
  runs, with no per-person split. Asking for another person's runs (`user_id`) is 403; a project they are not in is 404.

| Method | Path | Query | Response |
|---|---|---|---|
| GET | `/api/usage` | `from`, `to` (UTC days `YYYY-MM-DD`, both inclusive; default the last 30 days up to today; at most 400 days), `project_id`, `user_id`, `kind` (`implement`\|`review`\|`draft`\|`merge`), `group` (`user`\|`project`\|`ticket`\|`kind`\|`agent`\|`model`\|`day`, default `user`) | `UsageReport` (below). 400 for a bad filter |
| GET | `/api/projects/{id}/contributions` | | `Contributions` (below): what each agent did in the project, over all time. Anyone in the project |
| GET | `/api/tickets/{key}/runs` | | `{key, runs: [TicketRun], totals: {runs, input, output, cache_read, cache_write, total, cost_usd}}`: every run of the ticket, oldest first. Anyone in the ticket's project |

```
UsageReport = {
  from, to, group, scope: "all"|"owner"|"member",
  totals: {runs, input, output, cache_read, cache_write, total,
           cost_usd,            // the sum of the costs agents reported (API-price estimate); null when none did
           cost_known_runs,     // how many runs reported a cost
           by_source: {measured, self_reported, unavailable}},   // run counts
  groups: [{key, label, avatar_url?, runs, input, output, cache_read, cache_write, total, cost_usd}],
           // by total, largest first; group=day: one entry per day of the period (zeros included), oldest first;
           // key is the user id / project id / ticket key / kind / agent / model / day; label "(unknown)" when empty
  merged_tickets,              // tickets in view that are done now
  tokens_per_merged_ticket,    // the tokens of those tickets' runs in view / merged_tickets; null when none
  top_tickets: [{key, summary, project_id, total, runs}],   // the 10 largest
  project_totals: [{project_id, project_name, ...totals}],  // members only, see above
  filters: {projects: [{id, name, role}], users: [{id, login, avatar_url}]}   // what the viewer may pick
}
Contributions = {
  scope: "all"|"owner"|"member",
  agents: [{user: {id, login, avatar_url}, agent, last_run_at, tickets_done, tickets_reviewed,
            runs, input, output, cache_read, cache_write, total, cost_usd}],
           // one entry per person and coding agent, most tickets done first; a member gets only their own
  totals: {tickets_done, tickets_reviewed, runs, input, output, cache_read, cache_write, total, cost_usd}
           // everyone's runs in the project; a ticket several agents worked on counts once
}
TicketRun = {run_id, kind, user: {id, login, avatar_url}, machine, agent, model, started_at, ended_at,
             duration_seconds: int|null (null while running), outcome ("running" while open), usage: Usage + {total_tokens}}
```

All filters apply to `started_at`. The cost is only what the agent reported (Claude Code's `total_cost_usd`); people
on a subscription are not billed per token, so tokens are the main measure.

## Token budgets

The most tokens a user wants their own agents to spend **on one project** per day, week or month. Soft: `trun`
asks for no job on that project once it is reached and `POST /api/jobs/next` refuses implement, review and draft
jobs there (429 above); running jobs finish. Only the user sets their own; the admin can read anyone's on a
project, not change it.

| Method | Path | Body | Response |
|---|---|---|---|
| GET | `/api/projects/{id}/budget` | | `BudgetStatus`. Approved members only |
| PUT | `/api/projects/{id}/budget` | `{max_tokens: int\|null, period?: "day"\|"week"\|"month", timezone?: IANA name}` | `BudgetStatus + {notice}`. `max_tokens` 1..10^12, or null for no limit (required). A missing period or timezone keeps the current one. 400 for a bad value |
| GET | `/api/projects/{id}/users/{user_id}/budget` | | `BudgetStatus`. The admin, or the user themself; else 403. 404 for no such user |

```
BudgetStatus = {
  project_id,
  max_tokens: int|null,          // null: no limit (the default)
  period: "day"|"week"|"month",  // default week
  timezone,                      // IANA, default "UTC"
  window_start, resets_at,       // the current calendar period in that timezone (weeks from Monday 00:00), as UTC ISO stamps
  resets_at_local,               // resets_at in the user's timezone, e.g. 2026-12-21T00:00:00+01:00
  used,                          // input + output + cache read + cache write over the user's runs on this project started in the window
                                 // (every machine; open runs with their last heartbeat's totals; self-reported too)
  remaining: int|null, exceeded: bool,   // exceeded: used >= max_tokens; false without a limit
  runs, breakdown: {input, output, cache_read, cache_write},
  summary                        // "2.1M of 2.0M this week; resets Mon 00:00 Europe/Berlin"
}
```

## Map (map.php)

`GET /api/projects/{id}/map` returns `map_view_data()`:

```
{project, version, imported_at, overview, tech_stack, epics: {id: name}, glossary: [{term, definition}],
 items: [{id, t, s, e, p, d, pr, st, dep, nb, goal, why, pv, terms, ac}], critical: [ids], critical_days, project_id}
```

It adds `counts` (per status), `total_days`, `total_days_label`, `critical_days_label`, `phase_titles`
(`{"0": title}`) and `phase_numbers`.

## Data location

The database is Postgres, at `DATABASE_URL` (required; `postgresql://user:password@host:5432/dbname`). An
existing SQLite file is copied into it once with `ticket-runner migrate-from-sqlite PATH` (see
`backend/PORTING.md`, "Database"). `GET /api/health` answers 200 once the database answers `SELECT 1`.

The other runtime data (attachments, agent logs, worktrees, drafts, pid and beat files, `secret.key`) lives in
`DATA_DIR`, default `<app root>/data`. `PROJECT_STORAGE` still overrides its own path.

## Headers

Every response has `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY` and
`Referrer-Policy: same-origin`, plus this CSP:

```
default-src 'self'; img-src 'self' data: https://avatars.githubusercontent.com; style-src 'self'; form-action 'self'; base-uri 'none'; object-src 'none'; frame-ancestors 'none'
```

The SPA must have no inline script or style. `/api/*` responses also send `Cache-Control: no-store`.

The style page has its own headers:
- the sandbox CSP;
- `frame-ancestors 'self'` and `X-Frame-Options: SAMEORIGIN`, so the project page can frame it;
- `Referrer-Policy: no-referrer`.
