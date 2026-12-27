This page is history. The current description of how ticket runner behaves is in [docs/knowledge/](knowledge/README.md).

# Spec: ticket-runner

A PHP app that keeps a ticket board, starts the Grok Build agent on one ticket at a time, and records a GitHub pull request plus the test output this app captured.

Tickets are created on the board. Nothing is read from Jira. Pull requests go to the host of each checkout's origin remote: GitHub or Bitbucket (see Git hosts below).

You are the only user. One shared login protects the page.

## Assumptions

1. The Grok Build CLI is already logged in for the user who runs the scripts, and `agent` is on that user's PATH. `git` is already authenticated for `REPO_PATH`. `gh` is installed. `GH_TOKEN` in `.env` is how `gh` opens and reads pull requests. The token needs permission to open and read pull requests on that repo.
2. Each project has its own checkout directory and base branch. The agent branches that checkout and opens one pull request into the project's base branch. `REPO_PATH` and `BASE_BRANCH` are used only when a ticket has no project, and to adopt an existing board the first time this app opens it.
3. Start on a project's board marks that project running and launches `bin/loop.php` when it is not already running. Stop with no ticket in progress marks that project stopped. Stop while a ticket is in progress marks the project stopping: that ticket finishes, and no further ticket from that project is claimed. The project becomes stopped when the ticket leaves in progress. The loop ends when no project is running or stopping. The loop claims, reviews, and starts drafts only for running projects. Each project runs one ticket at a time unless its board sets a higher number, from 1 to 8. A ticket still waits until every dependency is done. The web request does not sit inside the agent run.
4. PHP has PDO SQLite. On this Mac the binary is `/opt/homebrew/bin/php` and that directory is not on every shell's PATH.
5. The Jira queue, the Jira stats dashboard, and the Bitbucket client from the original app are out. The board's Start loop is the scheduler. `php bin/review.php` runs the same pull request check once, so an external cron can call it when the loop is off. This app does not install a crontab.

## Tech stack

- PHP, no Composer and no framework.
- SQLite through PDO.
- One server-rendered page. No Node build.
- Grok Build CLI (`agent`), invoked with `-p` so the runner does not sit inside an interactive session.
- GitHub CLI (`gh`) for pull requests.

## Commands

Local page:

```bash
php -S localhost:8080 -t public
```

The board's Start button runs the checker for the project on screen. One pass over every project, without leaving it running:

```bash
php bin/run.php
```

One pass over open pull requests, without claiming a ticket:

```bash
php bin/review.php
```

Import the backlog of work items (also available on the board as an upload):

```bash
php bin/import.php                         # WORK_ITEMS_PATH, default work-items.json
php bin/import.php --file other.json
php bin/import.php --check                 # validate only
```

Tests:

```bash
php tests/run.php
```

## Environment

The checker, the report script, the pull request helper, and the page load `.env` from the app root. A real environment variable wins over the file.

```bash
APP_USERNAME=
APP_PASSWORD=
REPO_PATH=/path/to/checkout
BASE_BRANCH=main
TICKET_PREFIX=T
SQLITE_PATH=
AGENT_BIN=agent
GH_BIN=gh
GH_TOKEN=
WATCHDOG_MAX_MINUTES=45
AGENT_QUIET_SECONDS=300
AGENT_QUIET_RETRIES=3
AGENT_HELP_ATTEMPTS=3
TEST_TIMEOUT_SECONDS=600
RUNNER_INTERVAL_SECONDS=60
WORK_ITEMS_PATH=
PROJECT_SKILL_PATH=.cursor/skills/project/SKILL.md
```

`PROJECT_SKILL_PATH` is relative to `REPO_PATH`. Set it to `none` to turn the project skill check off.

`TICKET_PREFIX` becomes the key prefix. The first ticket is `T-1`.

## Project structure

```text
ticket-runner/
  public/index.php       Login and the board. This directory is the document root.
  public/file.php        Download one attachment. Login required.
  public/map.php         The big picture of the imported backlog. Login required.
  public/map.js, map.css Explorer script and styles for the map page
  public/board.js        Open and close the add and import dialogs
  public/style.css
  src/chrome.php         Shared project navigation for the board, map, and project pages
  src/bootstrap.php      Load .env, session helpers, PDO
  src/tickets.php        Create, claim, report
  src/workitems.php      Work item import, dependencies, epics, prompt block, acceptance and skill checks
  src/map.php            Map page data: overview, live item statuses, reverse dependencies, critical path
  src/evidence.php       Run the test command and format the captured output
  src/github.php         GitHub remotes, pull request URLs, gh commands
  src/prverify.php       Reject a done report whose pull request is missing or closed
  src/review.php         In-review pull requests: approval, comments, priority
  src/agent.php          Build and detach the Grok Build agent process
  src/watchdog.php       Decide when an in-progress ticket is stuck
  src/resources.php      Find and stop what a ticket's agent left running
  src/runner.php         Start, stop, and one check of the background runner
  src/web.php            Session and form helpers
  bin/loop.php           Check every minute until Stop
  bin/run.php            One check, without leaving the checker running
  bin/review.php         One pull request check, without claiming a ticket
  bin/report.php         The agent calls this to set done or need_help
  bin/ghpr.php           Open, list, or update a GitHub pull request
  bin/watchdog.php       Mark a dead or overrun run need_help
  bin/resource.php       The agent registers a process it started
  bin/cleanup.php        Stop what agents left running after their tickets
  bin/import.php         Import or re-import a work items JSON file
  docs/skill.md          Standing instructions for every ticket
  docs/project-plan.md   The system plan the work items come from
  templates/project-skill/SKILL.md  Starting point of the project skill in REPO_PATH
  docs/spec.md
  data/                  SQLite and logs. Not web accessible.
  tests/run.php
  .env.example
```

The document root is `ticket-runner/public`. A root `.htaccess` denies web access to `src`, `bin`, `data`, `tests`, `docs`, `templates`, JSON files, and `.env` in case the document root is pointed at the app root by mistake.

## Data

Table `tickets`:

| column | role |
| --- | --- |
| id | integer primary key |
| ticket_key | unique text, `{prefix}-{n}` |
| summary | text |
| description | text |
| status | `todo`, `in_progress`, `in_review`, `done`, or `need_help` |
| help_note | text, empty unless `need_help` |
| pr_urls | text, one URL per line. Set when the agent reports done, and kept through review |
| evidence | text, the test output this app captured. Set when the agent reports done |
| pr_comments | JSON list of pull request comments. Kept so a later run can read them |
| claim_boost | integer, `0` unless review comments sent the ticket back. Those tickets are claimed first |
| review_epoch | when the current review period started. Comments after this are new |
| created_at | when the row was stored |
| updated_at | last local change |

`ticket_seq` holds the next number. Creating a ticket takes that number inside `BEGIN IMMEDIATE`.

Table `attachments`: the file bytes live in `data/attachments/` under a random name. The row stores the original filename, the mime type, and the size. A ticket can have 10 files, each up to 8MB. Download goes through `public/file.php` and requires the login. Files are not served from `public/`.

Work item columns on `tickets` (empty or null for a ticket made on the board): `work_item_id`, `epic`, `phase`, `priority`, `estimate_days`, `depends_on` (comma list of keys), `sort_order` (position in the file), `queue_order` (position set on the board, cleared when the status changes), `spec` (the whole work item as JSON). Older databases get these columns added on open.

Table `epics` (`epic_id`, `name`, `description`, `sort_order`) and table `work_item_meta` (`project`, `version`, `conventions`, `global_definition_of_done`, `imported_at`).

## Work items

A work items file is the backlog JSON (`project`, `overview`, `conventions`, `global_definition_of_done`, `epics`, `glossary`, `work_items`). Each work item may carry a `context` (short name, why, provides, builds on, needed by, glossary terms). `overview` holds the narrative the map page shows: summary, commitments, session flow, architecture layers, a masking example and phases. Each work item becomes a ticket whose key is its id, for example `WI-007`, so the branch is `WI-007`.

Import checks the whole file first and imports nothing when it finds a problem: ids like `WI-001` and unique, a title of 1 to 250 characters, a description up to 8000, a known epic, known dependencies, no dependency cycle, at least one acceptance criterion, and each criterion has an `AC-n` id, a criterion, a verification method and a threshold.

Import runs in one transaction. A new item becomes `todo`. An item that is `todo` or `need_help` gets the new content and keeps its status. An item that is `in_progress`, `in_review`, or `done` is left alone. Nothing is deleted; items no longer in the file are listed in the import summary.

Epics are for reference. A ticket links to its epic view (`?epic=E04`), which shows that epic and only its tickets, with done/total. Epics do not change the order or what runs.

Dependencies gate the claim: a `todo` ticket runs only when every key in its `depends_on` is `done`. A dependency that is `need_help` holds its dependents until it is resolved. A ticket without dependencies is never held.

Create:

- The board's add button opens a dialog and posts a title and optional details. Import opens a dialog the same way. Nothing is sent to Jira.
- The title is required, collapsed to single spaces, and limited to 250 characters. The details are limited to 8000 characters.
- The new row is `todo`.

Edit:

- Any ticket that is not `in_progress` can be edited. The form changes the title, details, epic, phase, priority, estimate, dependencies, and, when the ticket has them, the work-item fields: goal, why, what it provides, scope, deliverables, tools, entities, decisions, what done looks like, human checks, definition of done, acceptance criteria, and metrics. The same limits as create apply to the title and details.
- Dependencies must be other tickets. A cycle is refused. Existing dependencies keep their order; a newly added one goes at the end. The ticket runs only when every dependency is `done`.
- Files can be added and removed on those tickets. An `in_progress` ticket keeps the files it had when the agent started, and they are listed in the prompt.

Delete:

- A ticket that is not `in_progress` can be deleted. The form asks for a confirmation tick. Its files are removed, and other tickets stop depending on it.

Order:

- Up, Down, and a position reorder the tickets in one column. In To do, that order is who the runner claims after review feedback. Review feedback stays ahead of the other to-do tickets. A ticket that leaves its column loses that position. An epic view has to be left, back on the full board, before a column can be reordered.

Run:

- Each project has its own Start and Stop on its board. Start marks that project running. Stop marks it stopped when nothing of that project is in progress. When a ticket is in progress, Stop marks the project stopping: the board says Stopping, the current ticket finishes, and no further ticket from that project is claimed. Start during Stopping cancels that and marks the project running again. A green mark in the project list means running. An amber mark means stopping.
- One background `bin/loop.php` runs while at least one project is running or stopping. Starting another project leaves that process in place. When the last of those projects is fully stopped, the loop deletes its pid file and ends.
- Every `RUNNER_INTERVAL_SECONDS` (default 60), and once immediately at start, the process does one check of the running projects.
- The check first applies the stuck-agent rule. A dead agent becomes `need_help`, with the last lines of its log on the card. A live agent that has written nothing to its log for `AGENT_QUIET_SECONDS` (default 300, so 5 minutes) is stopped, and the ticket goes back to to-do with a note telling the next run to continue the existing branch and pull request. The loop then picks it up again. The earlier notes stay on the card. After `AGENT_QUIET_RETRIES` such returns (default 3), the next silent stop makes the ticket `need_help` instead. A ticket that reaches review starts the count again. An agent still running after its ticket's time limit is stopped and the ticket becomes `need_help`. The limit is the ticket's own `max_minutes` (the Time limit field on the ticket form, 1 to 1440, blank for the default) when set, otherwise `WATCHDOG_MAX_MINUTES` (default 45).
- A separate process, `bin/unstick.php`, repeats that check every 5 minutes from outside the ticket loop. If the loop has not reported in for 5 minutes, this process restarts it, which is what frees a checker stuck inside a start. It also reads blocked tickets. When the note is a failure of this runner, such as the agent exiting without a log or the start never returning, it sends that ticket back to to-do once, telling the next run to continue the existing branch and fix only that failure. When the note says the project directory is on that ticket's branch and has uncommitted changes, the check sorts those changes. A path belongs to the ticket when it names that ticket, was already changed on the ticket branch, or uses a word from the ticket summary as a folder or file name. Those paths are committed and the ticket continues. Any other path is stashed, and when nothing was committed the ticket starts over and is told not to restore the stash. This repair can run once more after an earlier checker return. A question for a person, or a pull request closed without merging, stays blocked.
- It then cleans up after tickets that have left In progress. Each agent starts with `TMPDIR` set to its own folder, `/tmp/tr-<uid>/<KEY>` (`TICKET_TMP_ROOT` replaces `/tmp/tr-<uid>`). Browsers launched by test tools keep their profile there. The agent registers anything else it starts that keeps running with `bin/resource.php --key KEY --pid PID --label TEXT`. A pid that started before the run is refused. The cleanup stops, with everything below it, each process whose command line names that folder, each process started during the run whose command line names the ticket's worktree, and each registered process that still has the start time it had when registered. It never stops the app's own processes (the loop, the stuck-ticket check, the web server, the process doing the cleanup) or anything below them. Nothing is matched by name, so a person's own browser or server is left alone. The folder is then deleted. A ticket that reported less than 2 minutes ago while its agent is still running waits for the next pass. The 5-minute check does the same cleanup. `php bin/cleanup.php` runs it by hand; `--key KEY --dry-run` lists what would be stopped.
- It then checks pull requests for `in_review` tickets on running projects, and for `todo` tickets on those projects that review comments already sent back. `php bin/review.php` does this step for every project. `php bin/run.php` does one full check of every project and does not change who is started.
- An approved or merged pull request becomes `done`. Comments already on the pull request are stored.
- Each project has its own auto-approve mode, off unless turned on from its board or its settings. When it is on, an `in_review` ticket is merged on the next check and becomes `done`. A merge that fails leaves the ticket in review and is tried again.
- A human comment, inline comment, or change request created after the ticket entered review is stored, and the ticket returns to `todo` with `claim_boost` set so it is claimed before older to-do tickets. Bot comments are ignored. An approval still wins when the pull request is approved and also has comments.
- A pull request closed without merging becomes `need_help`. The pull request URL and the comments stay on the card. A pull request GitHub cannot read is left as it is. With no `GH_TOKEN`, GitHub is not called and the check says the token is missing.
- The check then takes a SQLite immediate transaction and starts ready tickets until each running project is at its tickets-at-a-time number (1 unless the board sets a higher one, at most 8). Each ticket is checked out in its own git worktree, including the Cypress checkout when the project has one. A project already at that number waits until the next minute. A ticket in review does not hold the queue. A ticket whose dependencies are not all `done` is not claimed. When the ticket becomes `done`, its branch is merged into the base branch of the project directory and the worktree is removed.
- Otherwise it claims the first ready `todo` row whose project is running. Review feedback (`claim_boost` greater than 0) comes first, earliest feedback first. The rest follow the To do column: a position set on the board, then `created_at`, then `sort_order` (file order), then id. Dependencies must all be `done`. It starts the Grok Build agent in `REPO_PATH`. If the agent fails to start, that row becomes `need_help`.

Report, used by the agent:

```bash
php bin/report.php --key T-1 --status done --pr https://github.com/org/repo/pull/1 --test-cmd "php tests/run.php"
php bin/report.php --key T-1 --status need_help --note "Which service owns this setting?"
```

`report.php` updates a row only when its current status is `in_progress`. `--status` accepts only `done` or `need_help`.

The agent still reports `done`. That stores `in_review`, the pull request URLs, the captured evidence, and `review_epoch`. The row becomes `done` when the review check sees an approval or a merge. When the project auto-approves, `report.php` merges each pull request after the checks pass and stores `done` immediately. A merge that fails leaves the row `in_progress`.

`done` requires at least one GitHub pull request URL and `--test-cmd`. The script then:

1. Reads each pull request with `gh pr view`. The URL must be `https://github.com/OWNER/REPO/pull/N`. State `OPEN` or `MERGED` is accepted. `CLOSED` is not. A URL `gh` cannot read is not.
2. Requires the pull request body to contain a `## Testing` heading and the exact test command.
3. Runs that command in `REPO_PATH`, with a timeout of `TEST_TIMEOUT_SECONDS`. The stored evidence is the command, the exit code, the time, and the output this process captured. The agent's own summary is not stored.
4. Refuses `done` when the exit code is not 0. The row stays `in_progress`, so the agent can fix the failure and report again.
5. Rejects a no-op command such as `true`, `echo ...`, or `exit 0`.
6. For a work item, requires a `## Acceptance criteria` section in the pull request body that names every acceptance criterion id.
7. Requires the ticket branch to change the project skill (`PROJECT_SKILL_PATH`), checked with `git diff --name-only origin/BASE...HEAD` (or `BASE...HEAD`) in `REPO_PATH`. Steps 6 and 7 run before the tests.

`need_help` requires `--note`. It clears any pull request URLs and evidence.

A blocked card can be moved back to to-do. An optional answer is appended to the note so the next run sees it. A running card has Stop. That button opens a warning first. The agent is stopped and the ticket returns to to-do only after the warning is confirmed. The note says it was stopped from the board.

Each ticket's agent is started with `--output-format stream-json`, and that output is appended to `data/agents/{key}.log`. A line is written when the run starts and when Stop is used, so the conversation stays in that file. A ticket with a log has a Chat button that opens that conversation. When that ticket is picked up again, the prompt includes that conversation and tells the agent to continue it. The prompt the runner sent is left out, so a later pickup does not nest the same chat inside itself. A conversation longer than 16000 characters keeps the latest part and names the log file.

## Grok Build agent invocation

Working directory is `REPO_PATH`. Before the process starts, the runner writes `.cursor/rules/skills.mdc` into that checkout when the file is missing or out of date. The rule is `alwaysApply`, so the agent has it as soon as the workspace opens. It names the project skill (`.cursor/skills/project/SKILL.md`), the ticket skill (`docs/skill.md` in the ticket-runner root), and the workflow skills in `~/.cursor/skills/` and `~/.agents/skills/` (`using-agent-skills` first).

The runner starts `agent` with `--workspace` set to `REPO_PATH`, `--add-dir` set to the ticket-runner root (so the agent can read `docs/skill.md`, the attachment files, and call the scripts), `-p`, `--force`, `--trust`, `--approve-mcps`, and `--sandbox disabled`. `--approve-mcps` loads the MCP servers in `~/.cursor/mcp.json` and the checkout's `.cursor/mcp.json` without a prompt; the browser check needs the `chrome-devtools` server from there. Nothing is waiting to answer a trust or permission prompt.

The process is detached with `nohup` and its output is appended to `data/agent.log`. The script records the pid in `data/agent.pid`.

The prompt names the ticket key, summary, description, and any attachment paths. For a work item it adds the epic (as reference), phase, priority, estimate, dependencies, scope, deliverables, tools and entities, every acceptance criterion with its verification and threshold, metrics, the item and global definitions of done, and the backlog conventions. It names the project skill path, the template to create it from, and `docs/project-plan.md`. It tells the agent to follow `docs/skill.md` and `.cursor/rules/skills.mdc`, to open the pull request with `bin/ghpr.php`, and to finish by calling `report.php`. The prompt does not include the app password or a GitHub token.

## Skill

`docs/skill.md` is the standing instruction for every ticket. It covers:

- Branch name is the ticket key. Push that branch and open one pull request into `BASE_BRANCH` with `bin/ghpr.php`.
- On a re-run, reuse the branch and the open pull request instead of opening a second one.
- Run the project's real tests. Pass that same command to `report.php`. The board shows the output the script captured.
- Put the command in the pull request body under `## Testing`.
- When something needed to finish is unknown, stop and call `report.php` with `--status need_help` and the specific question.
- Do not claim or start another ticket.
- Read `.cursor/rules/skills.mdc` as soon as the workspace opens. It points at the project skill, this file, and the workflow skills in `~/.cursor/skills/` and `~/.agents/skills/`.
- Read the project skill first, create it from the template when missing, and update it with every ticket.
- For a work item, verify every acceptance criterion and list each one under `## Acceptance criteria` in the pull request.

## Page

`public/index.php` posts a login form, then shows five columns: To do, In progress, In review, Blocked / need help, Done. Done, in review, and blocked cards show newest activity first. An in-review card shows the pull request and any saved comments. A to-do card sent back by a comment is marked first in line.

A signed-in user can create a project, then create a ticket on that project's board, edit one that is not in progress (including dependencies and the work-item fields), delete one that is not in progress, reorder a column, add or remove files, send a blocked ticket back to to-do, and start or stop the checker.

Each project has a checkout directory, a base branch, a ticket prefix, and an optional checkout skill path. Its skills and knowledge hub are documents stored with the project. The agent reads those files before it changes code, and it works in that project's directory. The checker still runs one ticket at a time across every project.

A signed-in user can also upload a work items JSON file. Work item cards show the epic, phase, priority and estimate, what a to-do card is waiting on, and the acceptance criteria and definition of done in a collapsed section. The epic bar filters the board and shows done/total per epic.

`public/map.php` shows the whole backlog in one page: the overview from the file, the architecture with its trust boundary, progress per phase, the critical path, an explorer where selecting an item highlights what it builds on and what needs it (with live statuses), and the glossary. It is linked from the board header, and each item links back to its card. Everything is read from the database, and it follows the same CSP as the board (no inline script or style).

A done card shows the pull request link and the captured test output. The output is escaped and shown in a scrollable block.

The session cookie is `HttpOnly` and `SameSite=Lax`. It is `Secure` when the request is HTTPS. The login form has a session CSRF token. Output is escaped. The password check uses `hash_equals` against `APP_PASSWORD`.

## Code style

Plain PHP functions, no classes. PDO prepared statements for every value. Exit codes: `0` when a script did its job or had nothing to do, `1` for a bad configuration, a failed GitHub lookup, or a failed test run.

The claim uses `BEGIN IMMEDIATE` so two overlapping run scripts cannot both pass the empty check.

## Testing strategy

`php tests/run.php` uses an in-memory SQLite database. It does not call GitHub or start the Grok Build agent.

- Creating a ticket stores `todo` and numbers the keys.
- An empty title stores nothing.
- Edit changes the title and details, and refuses an `in_progress` ticket.
- A stored file can be removed. An `in_progress` ticket refuses a new file.
- Claim returns nothing when a row is `in_progress`.
- Claim marks the oldest ready `todo` row `in_progress`. A ticket sent back by a review comment is claimed first. `in_review` does not block the claim.
- `report` rejects a row that is not `in_progress`, a `done` without a passing capture, and a `need_help` without a note.
- A passing capture stores the pull request URL and the evidence and moves the ticket to `in_review`. `need_help` clears the pull request URL and the evidence.
- Pull request checks reject a non-GitHub URL, a missing pull request, and a closed one.
- The `## Testing` check requires the test command in the body.
- The capture helper runs a real local command and keeps a failing exit code.
- No-op test commands are rejected.
- `agent.php` is covered by the argument list it would execute, and by the skills rule it writes, without starting the agent.
- Work items: a valid file imports with keys, epics and dependencies; re-import is idempotent and leaves `in_progress`, `in_review`, and `done` rows alone; a bad file (unknown dependency, cycle, missing threshold, unknown epic) imports nothing.
- An old database gets the work item columns on open.
- Claim skips a work item whose dependencies are not `done` and takes it once they are. `in_review` is not `done`. File order is kept.
- The review check stores comments that already existed, sends a later human comment back to to-do at the front of the queue, marks an approved or merged pull request `done`, ignores bot comments, and leaves the row alone when GitHub cannot be read. A missing `GH_TOKEN` leaves the row alone and says the token is missing. `gh` receives that token, a blank token is not forwarded, and the agent shell does not.
- The prompt carries the acceptance criteria, definitions of done, epic and project skill path.
- The acceptance criteria section check and the project skill change check accept and reject the right cases.
- `bin/import.php` imports the real backlog file.

## Boundaries

- Always: keep `.env`, the SQLite file, and tokens out of `public/`. Escape HTML. Use prepared statements. The board's evidence is the output `report.php` captured, not text the agent wrote into the database by itself.
- Ask first: adding a Composer package, changing the status names, letting a work item run before its dependencies are done, auto-resetting a stuck `in_progress` row, starting the agent from the web request.
- Never: install a crontab from this app, put the app password or a GitHub token in the agent prompt, start a second coding agent while a row is `in_progress` (a draft agent runs read-only in plan mode and may run beside it, one at a time), apply a draft without a person accepting it, mark `done` when the test command exits non-zero. The agent reporting done stores `in_review`, unless that project auto-approves, in which case the pull request is merged and the ticket is `done`. Otherwise only an approved or merged pull request stores `done`.

## Success criteria

- The board requires the single login. The create form adds a `todo` card and does not contact Jira.
- Edit saves the title, details, and the other ticket fields. A ticket that is not in progress can be deleted or reordered. Files on the card download only while logged in.
- Start runs the checker. Stop ends it. While it is on, it checks every minute.
- `php bin/run.php` while a row is `in_progress` exits 0 and does not start the agent.
- `php bin/run.php` with only `todo` rows sets one row to `in_progress` and detaches one `agent -p` process whose working directory is `REPO_PATH`.
- `bin/report.php --status done --pr <github pull request url> --test-cmd "<command>"` runs that command. Exit 0 stores `in_review`, the URL, and the captured output. Any other exit leaves the row `in_progress`. An approved or merged pull request is what stores `done`.
- `bin/report.php --status need_help --note "..."` stores the note.
- A done card shows the pull request and the captured test output.

## Cypress tests (added)

A project can name a **Cypress tests directory**: a separate checkout, outside the project directory, set on the project page next to the directory and base branch. Empty means no Cypress step for that project.

- Data: `projects.cypress_directory`, added to an existing database by `migrate_projects`. Save resolves it with `realpath`, requires it to exist, and refuses a directory inside the project directory. An edit that does not send the field keeps the stored value.
- Agent: the directory is passed with `--add-dir`. The prompt tells the agent to write Cypress specs from the ticket's requirements (the work item's acceptance criteria when present) before changing application code, to check they fail on the current code, then to implement until they pass with every existing spec. The specs test the requirements, not the implementation. The specs are committed on the ticket branch in the Cypress checkout, with their own pull request.
- Report: when the project has a Cypress directory, `done` needs one of:
  - `--cypress-cmd "<command>" --cypress-pr <github pull request url>`: `report.php` runs the command itself in the Cypress directory, with the same timeout as `--test-cmd`. A non-zero exit leaves the ticket in progress. The captured output is added to the ticket's evidence under `Cypress (<dir>)`, and the Cypress pull request is stored with the others, so review waits for it too.
  - `--cypress-skip "<reason>"`: the ticket cannot be fully tested in a browser. The reason is added to the evidence.
- The Cypress arguments are checked before any test runs. A project without a Cypress directory refuses them.

## Requirements (added)

A work items file may link its items to the requirements of a specification:

- Top-level `requirements`: an object of requirement id (`FR-REG-04`, `NFR-SEC-01`, `TR-01`) to `{text, kind, priority, source}`. Stored in `work_item_meta` under `requirements`.
- On each item, `requirements`: the ids it delivers. Each id must be in the top-level list when there is one.
- On each acceptance criterion, `covers`: the ids of its item's requirements that the criterion proves. An id outside the item's list refuses the import.
- Files without these fields import as before.

The prompt lists each requirement with its text and marks each criterion `(proves ...)`. `report.php` refuses `done` unless the pull request body has a `## Requirements` section that names every requirement of the item. The card has a Requirements section that flags a requirement no criterion proves. The Requirements tab (`public/requirements.php`) lists every requirement with its tickets, the criteria that prove it, and a state: no ticket, not started, in progress, in review, or done (every ticket done). It filters by state, by kind, and by "no criterion proves it".

## Git hosts (added)

Each project can live on a different host. The host and the credentials come from the origin URL of each checkout (the project directory and, when set, the Cypress tests directory). Nothing host-specific goes in `.env`.

- Bitbucket: `https://x-token-auth:TOKEN@bitbucket.org/WORKSPACE/REPO.git` (access token, sent as Bearer) or `https://USER:APP_PASSWORD@bitbucket.org/...` (Basic). The REST API 2.0 is called directly (`src/bitbucket.php`). Without a token in the origin, Bitbucket pull requests cannot be opened or read.
- GitHub: `https://x-access-token:TOKEN@github.com/OWNER/REPO.git` or `https://TOKEN@github.com/...`. That token is handed to `gh` for the call. Without one, `GH_TOKEN` from the environment is used, as before.
- `bin/pr.php` (create, list, body) replaces `bin/ghpr.php`, which still works and runs `pr.php`.
- `report.php` reads each pull request with the checkout it belongs to: the project PR with the project directory, the Cypress PR with the Cypress directory. The review loop matches each URL to the checkout whose origin is that repository.
- Bitbucket review: a pull request is accepted when it is merged, or approved by at least one participant with nobody requesting changes. A participant requesting changes, or a human comment after review started, sends the ticket back like a GitHub review. Declined or superseded counts as closed. Comments from app users (bots) are ignored.
- Tokens are never shown: errors strip credentials from URLs, and the Bitbucket client refuses to send credentials to any host but api.bitbucket.org. The prompt tells the agent never to print the origin URL or copy a token.
- The board shows a banner, and the project page a line per checkout, when an origin has no token or is on another host.

## Style page (added)

A project can have one style page. It is optional. It is a single HTML document that shows how the project looks: colours, type, spacing, components and screen layouts.

- Edit it on the project page (Style page section). Saving it empty, or ticking Remove, deletes it.
- It is stored in the `project_styles` table, at most 2 MB, and written to `data/projects/<id>/style/style.html` whenever an agent starts.
- When a project has one, the task prompt names that file. The agent must read it before building or changing UI, match it, treat the components it shows as shared (reuse them from the shared folder, and add a missing one there rather than in a feature), take values from the theme tokens, and report need_help when the ticket needs UI it does not cover.
- `public/style-page.php?project=<id>` shows it to a signed-in user, in a sandbox (scripts run, but the page cannot reach the app), and the project page previews it in a frame.

## Adding a ticket (changed)

Add ticket opens the full ticket form, the same one used to edit a ticket, instead of a title-and-details box.

- Fields: title, epic, phase, priority, estimate, details, short name, goal, why, what it provides, dependencies, requirements, scope, deliverables, decisions, what done looks like, human checks, definition of done, acceptance criteria, metrics and files.
- **Requirements**: one id per line. When the project has a requirements list (from the work items file), a new id must be in it, and each id's text is shown under the box.
- **Acceptance criteria** have a "Proves requirements" column. Every id there must be one of the ticket's requirements.
- The form is checked as a whole, and the ticket is created in one transaction, so a refused form leaves nothing on the board and the runner never sees a half-filled ticket.
- Editing a ticket keeps what each criterion proves (it used to drop it on save).

## Export and import (added)

A project's requirements, or its whole backlog, can be taken to another ticket-runner (`backend/ticket_runner/services/backlog_export.py`).

- **Export requirements** (Requirements tab, `GET /api/projects/{id}/export/requirements`, `trun export-requirements --project ID`) downloads `<project-slug>-requirements-YYYYMMDD.json`: a work items file with every catalogue entry (text, kind, priority, source, origin) and `work_items: []`.
- **Export backlog** (`.../export/backlog`, `trun export-requirements --project ID --backlog`) downloads `<project-slug>-backlog-YYYYMMDD.json`: project, version, overview, conventions, global definition of done, glossary, tech stack, epics, the requirements, and one work item per ticket with a `WI-NNN` key and a work item spec. Each item is the stored spec with the ticket's current title, description, epic, phase, priority, estimate and dependencies; order is the file order, then key. Statuses are not exported: the backlog starts as to do on the other instance.
- Tickets whose key is not a work item id (board tickets such as `T-12`, draft tickets such as `S-4`) are left out and listed in `excluded` with the reason; a dependency on one is dropped and named there. They are not renamed to fresh `WI-NNN` ids, because a renamed copy imported back into an instance that still has the original would be a second ticket for the same work. Leaving them out keeps every re-import idempotent. An item that would fail the import checks (an epic or requirement that is gone, no acceptance criteria) is left out the same way, so an export always imports.
- `exported_from` (the instance's `PUBLIC_URL` or "", the project name, the time) and `excluded` are metadata that import ignores. Members can export.

**Import** uses the existing Import (the Board, or Import in More on the Requirements tab, `trun import-requirements --project ID FILE [--check]`). A file with `requirements` and no `work_items` (missing or empty) is a requirements-only file: its requirements are added, or replace the entry with the same id (the file wins, also over a board requirement), and nothing is removed; tickets, epics and the other backlog fields are untouched. A full file follows the Work items rules, and its requirements follow the catalogue rule below. The summary counts requirements added, updated, unchanged and (full file only) removed. Check shows those counts with nothing changed: the import runs and is rolled back. A member's import is a proposal an owner approves, as before.

## Requirement catalogue and agent drafts (added)

**Catalogue.** The Requirements tab adds, edits and deletes requirements (`src/reqcatalog.php`). A requirement has an id, a text (≤ 2000 characters), a type, an optional priority (must, should, could) and an optional source.
- Types: functional, non-functional, business, constraint, interface, data, transition. A type that came from an imported file is kept.
- An empty id gets the next free one from the type's prefix (FR, NFR, BR, CON, IFR, DR, TR) and an optional area: `FR-RSK-01`, then `FR-RSK-02`; `NFR-01` with no area. A typed id is upper-cased and must match the work items id pattern and be unused.
- The id never changes. A requirement cannot be deleted while a ticket lists it or an open draft holds it.
- Requirements added on the board are stored with `origin: "board"`. A work items import writes the file's requirements and keeps board requirements whose id the file does not define. The file wins for an id it defines.

**Drafts** (`src/drafts.php`, table `drafts`). Tick requirements, add an optional note, and press "Draft tickets for the ticked requirements". The page only queues the request (`queued`). The runner does the rest on each check (`draft_once`, called first by `run_once`; its errors never stop the ticket flow):
- It starts the oldest queued draft when no draft is running. It writes `data/drafts/<id>/context.md` with the requirements, the note, every ticket of the project (key, status, epic, title, requirements, criteria and what they prove), the epics, the conventions, the project documents and the answer format. It then runs `agent --workspace <checkout> --add-dir <draft folder> --add-dir <project documents> -p --mode plan --output-format json --trust <prompt>`. That is read-only plan mode, without `--force` and without `--sandbox disabled`. Output goes to `output.json` and stderr to `error.log`. The row stores the pid.
- When the pid is no longer the agent, it reads the answer (the CLI envelope's `result`, then the last fenced JSON block or the outermost braces) and checks it. The draft becomes `ready`, or `failed` with the reason. A draft that runs longer than `WATCHDOG_MAX_MINUTES` is stopped and fails.
- One draft agent runs at a time, beside a ticket agent if there is one.

The answer has `summary`, `links` (`{ticket, requirements, criteria, reason}`) and `tickets` (work item shape: title, description, epic, phase, priority, estimate_days, depends_on, goal, context, scope, deliverables, decisions, done_looks_like, human_checks, requirements, acceptance_criteria). It is checked with the ticket form's own rules:
- Every ticked requirement is in a link or a new ticket, and some criterion proves it.
- Linked tickets are in the project and not `in_progress`.
- A link's criterion with a new id needs criterion, verification and threshold; an existing id only gains `covers`.
- Dependencies and epics exist. There are at most 20 links and tickets.

A ready draft shows its summary, links and proposed tickets.
- **Accept** checks the answer again against the board as it is now, then in one transaction updates every linked ticket and adds every new ticket as `todo` with the project prefix (`S-12`). If any check fails, nothing changes.
- **Discard** closes a queued, ready or failed draft. **Retry** queues a failed one again.
- Drafts only run while the runner is on; the page says so when it is off.

## Browser check (added)

The Grok Build CLI has no browser of its own. It drives Chrome through the `chrome-devtools` MCP server (package `chrome-devtools-mcp`), set up once per machine in `~/.cursor/mcp.json`:

```json
"chrome-devtools": { "command": "npx", "args": ["-y", "chrome-devtools-mcp@latest", "--headless", "--isolated"] }
```

`--isolated` keeps the Chrome profile in a temp folder. Under the run's `TMPDIR`, the runner cleans it up with the rest of the run.

- Agent: the prompt and the Browser check section of `docs/skill.md` tell the agent to open every screen and flow the ticket touches whenever the ticket changes what a browser shows or runs. It reads the console and network log, fixes every error, and checks again until a pass is clean. It lists what it checked under `## Browser check` in the pull request body. When the MCP tools are missing it reports `need_help`.
- Project skill: the template has a Commands row for how to start the app, its URL and a test login, so each ticket starts from the same place.
- `report.php` does not check the browser pass yet. The pull request section is what the reviewer reads.

## Required build commands (added)

A project skill can contain lines such as ``Required build command: `cd web_backend && npm run build` ``. The prompt lists them and tells the agent to run them and fix every error before it pushes. After the test command passes, `report.php` runs each one in the ticket checkout with the same timeout, and refuses done when one fails. The build output is added to the ticket's evidence under "Build check". While a test or build command runs, `report.php` touches the agent log every 30 seconds, so the quiet checker does not stop the agent.

## Quiet checker and the Grok Build chat (added)

The checker reads the last `session_id` in `data/agents/{key}.log` and finds that chat under `~/.cursor/chats/*/{session_id}/` (or `CURSOR_CHATS_DIR`). Neither changes while a long command such as a test suite runs, so the checker also samples the CPU time of the agent and every process under it (`ps -o time`) on each check and keeps the sample in `data/agents/{key}.cpu`. A rise of 5 CPU seconds or more since the last check counts as activity. An agent counts as quiet only when the log, the chat folder and the CPU have all been still for `AGENT_QUIET_SECONDS` (default 300). A ticket sent back for being quiet keeps its place in the queue.

## Bug tickets (added)

A ticket can name the ticket it is a bug in (`bug_of`, the "Bug in ticket" field on the ticket form, a ticket in the same project). Each ticket's page has a "Report a bug in this ticket" link that opens a new ticket with the field set and the title started. When a bug ticket runs, its prompt adds that ticket's description and spec, its pull requests (with `gh pr view` and `gh pr diff`), the commits on the base branch that mention its key, the path and size of its agent log with how to search it, the last three things its agent said, its last note and the end of its test evidence. The agent is told to fix the cause and to name the original ticket and what in it caused the bug in the pull request body.

## Migration check and After merge commands (added)

`templates/migrations/check-migrations-typeorm-mysql.sh` proves TypeORM migrations on MySQL. It runs from the backend folder and reads the connection from `MIGRATION_CHECK_ENV`. It first refuses when the long-lived reference database (`MIGRATION_CHECK_SOURCE_DB`) has a migration applied whose class is not on `MIGRATION_CHECK_BASE` (default `origin/main`), since an agent that tested on it must undo its own migration first. Then it copies the reference database to a throwaway one with the same character set and collation and runs the pending migrations on the copy. Migrations always start from the reference database; there is no empty-database run and nothing is reverted. Throwaway databases are dropped on exit. `--apply DB` runs the pending migrations on DB itself.

A project skill line ``After merge command: `...` `` runs after the ticket's pull request is merged (auto-approve in report.php, or approval in review.php), in the ticket's checkout, before the worktree is removed. A failure does not undo the merge; it is added to the ticket's note. Fourss uses both: the check is a Required build command against `coding_db`, and the After merge command applies the merged migrations to `coding_db`, so `coding_db` always matches `main`.

## Swagger documentation check template (added)

`templates/nestjs/check-swagger-docs.cjs` checks NestJS controllers and DTOs with the TypeScript parser from the project's own `node_modules`. Run from the backend folder, it checks the controller and DTO files the branch adds or changes against `SWAGGER_CHECK_BASE` (default `origin/main`); `--all` checks every file, and file arguments check only those. Controllers need `@ApiTags` and `@ApiBearerAuth`; each route needs an `@ApiOperation` summary, a typed success response, `@ApiUnauthorizedResponse` unless public, `@ApiBadRequestResponse` when it takes a body or query, a typed `@Body`, and documented path and query parameters. Each DTO property needs `@ApiProperty`/`@ApiPropertyOptional` with a description. Fourss declares it as a Required build command in its "API documentation" skill.

## Ticket app and the enforced browser check (added)

A project skill can declare three lines:

- ``App start command: `...` `` is the command the agent runs from the root of its checkout to get its own running app. The prompt names it.
- ``Required browser check for changes in: `path/`, `path/` `` lists folders. When the branch changes a file under one of them (or the changed files cannot be read), report.php reads the latest run of the agent log, after the last `[time] KEY started` marker. It refuses done unless the log shows successful chrome-devtools calls that:
  - left Chrome on a local app page that is not a sign-in page (taken from the selected page, "Page navigated to", or a snapshot's url);
  - acted on a page (click, fill, fill_form, press_key, drag, upload_file, handle_dialog, or an agent helper `set_fields`/`select_option`/`clicks`/`document_apply` through `evaluate_script`);
  - read the console;
  - read the network requests.
  A note in the pull request does not count.
- ``Ticket cleanup command: `...` `` is run from the project folder when the runner cleans up after a ticket, once per run, with `{key}` replaced by the shell-quoted ticket key. A failure is logged and does not block cleanup.

`templates/stack/ticket-app.sh` serves a NestJS (TypeORM, MySQL) API with a Vite dashboard:

- `start` copies the reference database (`TICKET_APP_SOURCE`, default `coding_db`) to `tkt_<key>` with the same charset and collation, or reuses it; `--fresh` copies it again.
- It writes `web_backend/.env` from `TICKET_APP_ENV`, with the ticket's database, free ports, development mode (no email) and a generated admin login. The backend's admin bootstrap creates that login.
- It runs the migrations, points `web_dashboard/public/config.json` at the API (skip-worktree, restored on stop), and starts both.
- With `TICKET_APP_RUNNER` set, it registers both processes with `bin/resource.php`.
- It waits for `/health` and the dashboard, and proves the login works.
- The login is kept in `.ticket-app/login.json` (mode 600, excluded through `.git/info/exclude`) and never printed.
- `status`, `stop` and `drop` (stop and drop the database) complete it.

The key defaults to the branch name. Fourss declares all three lines in its "Running the app and the browser check" skill.

## Committed conflict markers (added)

report.php refuses done while the ticket checkout's HEAD has a line starting with `<<<<<<< ` or `>>>>>>> ` in any tracked text file.
