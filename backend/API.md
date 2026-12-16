# Ticket runner JSON API

Replaces the PHP pages (`public/*.php`). Served by `ticket_runner.api.app:app`
(`.venv/bin/uvicorn ticket_runner.api.app:app --port 8000`). When `frontend/dist/index.html` exists, the
built SPA is served at `/`. A path that is not a file gets `index.html`, so client routes work. Everything
under `/api/` is JSON. OpenAPI: `/api/docs`.

## Conventions

- **Session:** the cookie `os_ticket_runner` is HttpOnly and SameSite=Lax. It is Secure on HTTPS or with
  `X-Forwarded-Proto: https`. It is signed with `SECRET_KEY`, or with `data/secret.key` (created once, mode
  0600). A session expires 14 days after login.
- **CSRF:** call `GET /api/session` first. Every POST/PUT/PATCH/DELETE must send the header
  `X-CSRF-Token: <csrf>`. The token changes on login and on logout. Use the `csrf` in the response.
- **Errors:** always `{"error": "message for the person"}`.
  - 400: validation, with the service message, e.g. "Tick the box to delete the ticket.".
  - 401: signed out ("Sign in first.") or a wrong login ("Invalid login.").
  - 403: a bad or missing CSRF token ("The form expired. Try again.").
  - 404: missing.
  - 500: a runtime failure, with its message (e.g. "The runner did not start.").
  - 503: the endpoint needs a service module that is not ported yet.
- **Notices:** a successful change often returns `notice`, the text the PHP page flashed.
- **Bodies:** JSON, unless an endpoint says multipart. `confirm` is a query parameter: `?confirm=yes`
  (or `1`/`true`).
- Every route except `/api/session*` needs a login.

## Session

| Method | Path | Body | Response |
|---|---|---|---|
| GET | `/api/session` | | `{signed_in, csrf, configured, username?}` |
| POST | `/api/session/login` | `{username, password}` | same as GET. 401 `Invalid login.` |
| POST | `/api/session/logout` | | same as GET, signed out with a new csrf |

## Projects (project.php, side nav, runner controls)

`Project` = `{id, name, directory, base_branch, checkout_skill, key_prefix, cypress_directory, auto_approve: bool,
parallel: int, runner: "on"|"stopping"|"off", hue: 0-7, initials, created_at, updated_at}`

| Method | Path | Body | Response |
|---|---|---|---|
| GET | `/api/projects` | | `{projects: Project[], current_id}`. current_id is the session's project, else the first, else null |
| POST | `/api/projects` | `{name, directory, base_branch="main", checkout_skill, key_prefix="T", cypress_directory, auto_approve?, parallel?}` | 201 `{project, notice}` |
| GET | `/api/projects/{id}` | | `{project, checkouts: [{field, label, path, problem, host}], documents: [{id, role, title, body, updated_at}], style, style_page_url}` |
| PUT | `/api/projects/{id}` | any of the create fields. A field you leave out keeps its value. | `{project, notice}` |
| DELETE | `/api/projects/{id}?confirm=yes` | | `{notice}`. 400 while it has tickets |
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

## Board and tickets (index.php, chat.php)

`GET /api/projects/{id}/board?epic=E01` makes this the session's project and runs `reconcile_runner` (settles stopping projects). `runner_error` says
when a project is on but no worker is running.
It returns:

```
{project: Project, runner_error: "", directory_missing: bool,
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
| GET | `/api/tickets/{key}` | | `{ticket: Card, editable, input: TicketInput\|null, details_open, needed_by: [{id, title}], options\|null}`. `input` is null while the ticket is in progress |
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
| GET | `/api/files/{id}` | | the bytes. Images are inline with their mime type. Any other file is `application/octet-stream` with `Content-Disposition: attachment`. Login only |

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
 runner_on, stopped_with_open_drafts, has_directory}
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
default-src 'self'; img-src 'self' data:; style-src 'self'; form-action 'self'; base-uri 'none'; object-src 'none'; frame-ancestors 'none'
```

The SPA must have no inline script or style. `/api/*` responses also send `Cache-Control: no-store`.

The style page has its own headers:
- the sandbox CSP;
- `frame-ancestors 'self'` and `X-Frame-Options: SAMEORIGIN`, so the project page can frame it;
- `Referrer-Policy: no-referrer`.
