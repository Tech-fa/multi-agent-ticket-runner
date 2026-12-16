# Ticket runner JSON API

Replaces the PHP pages (`public/*.php`). Served by `ticket_runner.api.app:app`
(`.venv/bin/uvicorn ticket_runner.api.app:app --port 8000`). When `frontend/dist/index.html` exists, the
built SPA is served at `/`. A path that is not a file gets `index.html`, so client routes work. Everything
under `/api/` is JSON. OpenAPI: `/api/docs`.

## Conventions

- **Session:** the cookie `os_ticket_runner` is HttpOnly and SameSite=Lax. It is Secure on HTTPS or with
  `X-Forwarded-Proto: https`. It is signed with `SECRET_KEY`, or with `data/secret.key` (created once, mode
  0600). A session expires 14 days after login.
- **CSRF:** call `GET /api/session` first. Every cookie POST/PUT/PATCH/DELETE must send the header
  `X-CSRF-Token: <csrf>`. The token changes on login and on logout. Use the `csrf` in the response.
- **API tokens (the `tr` CLI):** `Authorization: Bearer tr_…` authenticates any `/api` route as the token's
  user. A bearer request needs no CSRF header, and it neither reads nor sets the session cookie. An unknown or
  revoked token gets 401, even when a cookie is also sent.
- **Errors:** always `{"error": "message for the person"}`.
  - 400: validation, with the service message, e.g. "Tick the box to delete the ticket.".
  - 401: signed out ("Sign in first."), a wrong login ("Invalid login."), or a bad API token.
  - 403: a bad or missing CSRF token ("The form expired. Try again."); an admin-only route ("Only the admin
    can do this."); a member who tries a write ("Only a project owner can change this. Proposals come in a
    later step.").
  - 404: missing, or a project (or its tickets and files) that the user is not in.
  - 429: too many device logins from one address.
  - 500: a runtime failure, with its message (e.g. "The runner did not start.").
  - 503: the endpoint needs a service module that is not ported yet.
- **Notices:** a successful change often returns `notice`, the text the PHP page flashed.
- **Bodies:** JSON, unless an endpoint says multipart. `confirm` is a query parameter: `?confirm=yes`
  (or `1`/`true`).
- Every route needs a login except `/api/session*`, `/api/auth/*`, `POST /api/device/start`,
  `POST /api/device/token` and `POST /api/github/webhook` (signature-checked instead).

## Roles

- **admin**: the GitHub logins in `ADMIN_GITHUB_LOGINS` (checked at every sign-in), and the break-glass
  password user. Sees and changes every project. The only one who creates or deletes projects, decides join
  requests and sets roles.
- **owner** of a project: an approved member with role owner. The creator of a project is its first owner.
  Changes the project and its tickets, requirements, drafts, imports, documents and style page.
- **member** of a project: an approved member. Reads the board, map, requirements, chat and files. Every write
  gets 403. (Proposals come in a later step.)
- Anyone else gets **404** for the project, its tickets and its files, as if they did not exist.
- A signed-in user with no project sees only `/api/projects/directory` (names) and can ask to join one
  project at a time.

Project-scoped responses carry the caller's `role` (`admin`|`owner`|`member`) and `can_edit` (owner or admin):
on `Project`, on the board, on `GET /api/tickets/{key}` and on the requirements page.

| Who | Routes |
|---|---|
| anyone | `GET /api/session`, `POST /api/session/login\|logout`, `GET /api/auth/github/*`, `POST /api/device/start\|token`, `POST /api/github/webhook` (HMAC) |
| signed in | `GET /api/projects` (only visible ones), `GET /api/projects/directory`, `POST /api/projects/{id}/join\|leave`, `/api/tokens*`, `GET /api/device`, `POST /api/device/approve` |
| member+ | `GET` board, ticket-form, ticket, chat, map, requirements, project detail, style, style-page, members, file download, github, skills |
| owner+ | `PUT /api/projects/{id}` and parallel/auto-approve/cypress-directory, start/stop, documents, style writes, `POST github/refresh`, `GET export`, ticket create/edit/delete/move/requeue/stop, file upload/delete, import, requirement writes, drafts queue/accept/discard/retry |
| admin | `POST /api/projects`, `DELETE /api/projects/{id}`, `/api/admin/requests*`, `PUT\|DELETE /api/projects/{id}/members/{user_id}` |

## Session and sign-in

`User` = `{id, login, name, avatar_url, role: "admin"|"user"}`.
`Membership` = `{id, project_id, project_name, role: "owner"|"member", status: "pending"|"approved"|"rejected", note,
decision_note, requested_at, decided_at}` (memberships the user left are not listed).

| Method | Path | Body | Response |
|---|---|---|---|
| GET | `/api/session` | | `{signed_in, csrf, configured, github_enabled, password_enabled, user: User\|null, memberships: Membership[]}` |
| POST | `/api/session/login` | `{username, password}` | Break-glass login, only when `APP_USERNAME` and `APP_PASSWORD` are both set (else 404). Signs in as a local admin (no GitHub id). Same as GET. 401 `Invalid login.` |
| POST | `/api/session/logout` | | same as GET, signed out with a new csrf |
| GET | `/api/auth/github/start?next=/path` | | 303 to GitHub (`scope=read:user`, a random `state` kept in the session). 404 when `GITHUB_CLIENT_ID`/`GITHUB_CLIENT_SECRET` are not set |
| GET | `/api/auth/github/callback?code=&state=` | | Checks the state, exchanges the code, reads `/user`, creates or updates the user (by GitHub id), signs in, 303 to `next` (a same-site path only, else `/`). Any failure: 303 to `/login?error=<message>` |

The callback URL is `PUBLIC_URL + /api/auth/github/callback` (or the request's own address when `PUBLIC_URL` is
not set). The GitHub token is used once to read `/user` and is not kept.

## Join requests and members

| Method | Path | Body | Response |
|---|---|---|---|
| GET | `/api/projects/directory` | | `{projects: [{id, name}]}`: every project, names only |
| POST | `/api/projects/{id}/join` | `{note?}` | 201 `{membership, notice}`. 400 while the user has a pending or approved membership anywhere ("One project at a time: …"), or for the admin |
| POST | `/api/projects/{id}/leave` | | `{notice}`. Leaves the project, or cancels a pending request |
| GET | `/api/projects/{id}/members` | | `{project_id, members: [{user: {id, login, name, avatar_url}, role, since}]}`, owners first. Members+ |
| PUT | `/api/projects/{id}/members/{user_id}` | `{role: "owner"\|"member"}` | `{members, notice}`. Admin |
| DELETE | `/api/projects/{id}/members/{user_id}` | | `{members, notice}`. Admin |
| GET | `/api/admin/requests` | | `{requests: [Membership + {user}]}`, the pending ones, oldest first. Admin |
| POST | `/api/admin/requests/{id}/approve` | `{note?}` | `{id, notice}`. Admin |
| POST | `/api/admin/requests/{id}/reject` | `{note?}` | `{id, notice}`. Admin. The note is shown to the person |

## API tokens and device login (`tr login`)

`ApiToken` = `{id, machine, prefix, created_at, last_used_at, revoked_at}`. A token is `tr_` + 40 URL-safe
characters. Only its SHA-256 and its first 8 characters (`prefix`) are stored. `last_used_at` is updated at
most once a minute.

| Method | Path | Body | Response |
|---|---|---|---|
| GET | `/api/tokens` | | `{tokens: ApiToken[]}`, the user's working tokens |
| POST | `/api/tokens` | `{machine}` | 201 `{token, api_token: ApiToken, notice}`. The token is in this response only |
| DELETE | `/api/tokens/{id}` | | `{id, notice}`. Revokes it: the next request with it gets 401 |
| POST | `/api/device/start` | `{machine}` | No login. At most 10 per address per 10 minutes (429). `{device_code, user_code: "ABCD-EFGH", verification_url: PUBLIC_URL + "/device", interval: 5, expires_in: 600}` |
| GET | `/api/device?user_code=` | | `{user_code, machine, expires_at, approved}`. 400 when the code is wrong, expired or used |
| POST | `/api/device/approve` | `{user_code}` | `{machine, notice}`. The signed-in user approves the code |
| POST | `/api/device/token` | `{device_code}` | No login; the CLI polls every `interval` seconds. `{status: "pending"}`, then once `{status: "ok", token, token_id, user: User}` (a new API token named after the machine), then `{status: "expired"}`. An expired or unknown code is `expired` |

User codes use `ABCDEFGHJKMNPQRSTUVWXYZ23456789` (no 0/O, 1/I/L), are case-insensitive, and the dash is optional.
The device code is stored hashed.

## Projects (project.php, side nav, runner controls)

`Project` = `{id, name, directory, base_branch, checkout_skill, key_prefix, cypress_directory, auto_approve: bool,
parallel: int, github_repo: "owner/name"|"", installed: bool, review_threshold: int, runner: "on"|"stopping"|"off",
hue: 0-7, initials, created_at, updated_at, role, can_edit}`

| Method | Path | Body | Response |
|---|---|---|---|
| GET | `/api/projects` | | `{projects: Project[], current_id}`: the projects the user can see. current_id is the session's project, else the first, else null |
| POST | `/api/projects` | `{name, directory, base_branch="main", checkout_skill, key_prefix="T", cypress_directory, auto_approve?, parallel?, github_repo?, review_threshold?}` | 201 `{project, notice}`. Admin; the creator becomes an owner. See "GitHub repository" below |
| GET | `/api/projects/{id}` | | `{project, checkouts: [{field, label, path, problem, host}], documents: [{id, role, title, body, updated_at}], style, style_page_url}` |
| PUT | `/api/projects/{id}` | any of the create fields. A field you leave out keeps its value. | `{project, notice}`. An unchanged `github_repo` is not checked again |
| DELETE | `/api/projects/{id}?confirm=yes` | | `{notice}`. Admin. 400 while it has tickets |
| PUT | `/api/projects/{id}/parallel` | `{parallel: 1-8}` | `{project}` |
| PUT | `/api/projects/{id}/auto-approve` | `{auto_approve: bool}` | `{project}` |
| PUT | `/api/projects/{id}/cypress-directory` | `{cypress_directory}` (`""` clears it) | `{project}` |
| POST | `/api/projects/{id}/start` | | `{project}`. Only turns the project on; the worker (`ticket-runner worker`) claims on its next tick |
| POST | `/api/projects/{id}/stop` | | `{project}`. `runner` is `stopping` while a ticket is still in progress, else `off` |
| POST | `/api/projects/{id}/documents` | `{role: "skill"\|"knowledge", title, body}` | 201 `{id, notice}` |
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
    `{error: "The GitHub App is not installed on acme/shop. Install it: <url>", install_url: "https://github.com/apps/<slug>/installations/new", github_repo}`,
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
          checked_at},
 skills: [{path, kind, size, sha}]}
```

**ticket-runner.yml** (all optional; a missing file means the defaults):

```
version: 1                       # must be 1
base_branch: main
requires: [git, node >= 20]      # "tool" or "tool OP version"; OP is one of >= <= == != > <
skills: {always: [AGENTS.md], when_relevant: [docs/skills/]}   # default always: [AGENTS.md]; "dir/" = every .md under it
setup: [npm ci]                  # a string is a one-item list
test: npm test                   # default unset: the agent names its own
build: [npm run build]           # must pass before push (was "Required build command:" in a skill)
services: {up: ..., down: ...}
cleanup: [...]
after_merge: [...]               # was "After merge command:" in a skill
pull_request: {required_sections: [Screenshots], skill_must_change: .agents/skills/project/SKILL.md}
review: {merge_method: merge|squash|rebase}   # default merge
```

- Unknown fields are refused.
- Errors give the line and the field.
- Skills are capped at 50 files of at most 512 KB each.
- An invalid file clears `config.json` and keeps the skills from the last good read.

**Export** files:
- `ticket-runner.yml`, generated from the project's settings and the declarations in its skill documents;
- each skill document as `.agents/skills/<title-slug>/SKILL.md`, except the runner's own ticket rules;
- each knowledge document as `docs/<title-slug>.md`;
- the style page as `docs/style.html`.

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
  - `pull_request`, `pull_request_review`, `check_run`, `check_suite` and `status` on a project repository: update
    the `pr_state` cache:
    `{repo, number, head_ref, head_sha, state, merged, mergeable, author_login, reviews: {by_user, approved,
    changes_requested}, checks: {total, pending, success, failure, names_failed, runs}}`.
    A new head sha starts with no checks. `check_suite` reads every check of the sha again through the App.
  - Anything else: `result: "ignored"`.

The worker polls as a fallback, without the App it skips this. It reads ticket-runner.yml again for every
project last checked more than 10 minutes ago. It refreshes `pr_state` for the pull requests of tickets that are
not done, at most 50 per tick, each at most every 5 minutes.

## Board and tickets (index.php, chat.php)

`GET /api/projects/{id}/board?epic=E01` makes this the session's project and runs `reconcile_runner` (settles stopping projects). `runner_error` says
when a project is on but no worker is running.
It returns:

```
{project: Project, role, can_edit, runner_error: "", directory_missing: bool,
 checkout_problems: [{field, label, problem, message}],
 epic_filter: "" | "E01",              // unknown epics are ignored
 epics: [{id, name, description, hue, done, total}],
 columns: [{status, label, count, tickets: Card[]}],   // todo, in_progress, in_review, need_help, done, in that order and in board order
 total, requirements: {id: text}, glossary: {term: definition}}
```

`Card`:

```
{key, id, project_id, status, summary, description, epic, epic_name, epic_description, epic_hue,
 phase, priority, estimate_days, estimate_label, max_minutes, bug_of, help_note, evidence,
 pr_urls: [], prs: [{url|null, number|null, label, host}], pr_comments: [{author, body, url|null}],
 review_first: bool, depends_on: [keys], blockers: [{key, status}],   // blockers only on to-do cards
 spec: object|null, criteria: [{id, criterion, verification, threshold, covers: []}],
 requirements: [{id, text, proved_by: [ac ids]}], files: [File], has_chat: bool, editable: bool,
 created_at, updated_at,
 // board only:
 position (1-based in its column), movable, can_move_up, can_move_down}
```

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
| GET | `/api/projects/{id}/board?epic=` | | see above |
| GET | `/api/projects/{id}/ticket-form?epic=&bug_of=KEY` | | `{input: TicketInput, details_open, options}`. `bug_of` pre-fills "Report a bug" |
| POST | `/api/projects/{id}/tickets` | `TicketInput` (JSON), or multipart with field `data` = TicketInput JSON plus `files` | 201 `{key, notice}`. If the files fail, you get 400 `{error, key}` and the ticket stays |
| GET | `/api/tickets/{key}` | | `{ticket: Card, editable, role, can_edit, input: TicketInput\|null, details_open, needed_by: [{id, title}], options\|null}`. `input` is null while the ticket is in progress |
| PUT | `/api/tickets/{key}` | `TicketInput` (JSON or multipart like create) | `{key, notice}` |
| DELETE | `/api/tickets/{key}?confirm=yes` | | `{notice, affected: [keys that lost the dependency]}` |
| POST | `/api/tickets/{key}/move` | `{direction: "up"\|"down"\|"place", position?: 1-based}` | `{key}` |
| POST | `/api/tickets/{key}/requeue` | `{answer?}` (need_help only) | `{key}` |
| POST | `/api/tickets/{key}/stop` | | `{key}`. Stops the agent and returns the ticket to to-do. 400 when it is not running |
| GET | `/api/tickets/{key}/chat` | | `{ticket: {key, summary, status, project_id}, entries: [{role: agent\|you\|tool\|note, text}]}` |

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
| POST | `/api/projects/{id}/import?check=1` | multipart, `work_items` = the JSON file (≤ 4 MB) | `{checked: true, work_items, epics, notice: "OK: ... Nothing imported."}` |
| POST | `/api/projects/{id}/import` | same | `{checked: false, result: {created, updated, unchanged, skipped, missing, epics}, notice}` |

`created`, `updated`, `unchanged` and `missing` are lists of keys. `skipped` is an object `{key: status}` (the item was left alone because the ticket is in that status).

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
 runner_on, stopped_with_open_drafts, has_directory, role, can_edit}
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

Runtime data (database default, attachments, agent logs, worktrees, drafts, pid and beat files, `secret.key`) lives in `DATA_DIR`, default `<app root>/data`. `SQLITE_PATH` and `PROJECT_STORAGE` still override their own paths.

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
