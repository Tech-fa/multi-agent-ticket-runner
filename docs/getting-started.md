# Getting started: from an empty server to agents at work

How ticket runner behaves now (emails, ticket statuses, permissions, GitHub, settings) is in [docs/knowledge/](knowledge/README.md). This page is the walk-through.

This walks one project from zero: install the server, sign in, link a GitHub repository, describe what to build,
turn requirements into tickets, and let your team's agents implement, review and merge them.

Each step shows three ways to do it: the **web app**, the **`trun`** CLI, and **curl** against the JSON API.
Use whichever you like; they call the same endpoints and follow the same rules. Where a step has no `trun`
command yet, it says so.

The curl examples assume:

```sh
export TR=https://tickets.example.com     # your server
export TOKEN=tr_...                       # an API token (step 2)
```

Every API request sends `Authorization: Bearer $TOKEN`. The full reference is the server's own
**`$TR/api/docs`** (OpenAPI, try it with *Authorize*) and [backend/API.md](../backend/API.md). Errors are always
`{"error": "..."}`, a sentence meant for the person; 401 means sign in, 403 not allowed, 404 not found or not
yours to see.

**Who does what.** The **admin** (a GitHub login in `ADMIN_GITHUB_LOGINS`) creates projects and decides who joins.
A project's **owners** change it directly. Its **members** run agents, and their changes to tickets and
requirements become *proposals* an owner approves.

---

## 1. Install and deploy

Run the server with Docker compose or systemd: follow [deploy/README.md](../deploy/README.md). You need:

- Postgres 16 or later (compose runs it for you);
- a GitHub OAuth app (sign-in) and the ticket-runner GitHub App (Contents and Pull requests Read and write,
  so jobs get a short-lived token for that repository): [docs/github-app.md](github-app.md);
- `PUBLIC_URL`, and `ADMIN_GITHUB_LOGINS` with your GitHub login.

Check it answers:

```sh
curl -s $TR/api/health          # {"ok":true,"version":"..."}
```

Each teammate who runs an agent installs `trun` (Python 3.10 or newer), plus `git`, the GitHub CLI `gh` and their
agent's CLI ([docs/agents.md](agents.md)):

```sh
pipx install "git+https://github.com/Tech-fa/multi-agent-ticket-runner.git#subdirectory=cli"
```

## 2. Sign in and get an API token

- **Web:** open `$TR`, *Sign in with GitHub*. Then *Profile → API tokens*: name the machine, *Make a token*, copy
  it (it is shown once).
- **trun:** `trun login $TR` shows a code, opens the browser to approve it, and keeps the token in your OS
  keychain. Every other `trun` command uses it.

  ```sh
  trun login https://tickets.example.com
  trun github                    # checks gh and lets git use it
  trun agent claude              # or grok, or codex
  # another coding agent: trun agent add NAME, then trun agent test NAME
  # see docs/custom-agents.md
  trun git-identity              # who the commits are by; set it with --name "…" --email "…"
  trun work                      # finds a browser tool by itself; `trun can` shows the answer
  # trun can browser             # optional: force browser (needed for desktop, mobile, or a built-in browser)
  # trun can --none              # this machine reviews only tickets that need nothing extra
  # trun can --auto              # forget a previous choice and find a browser again
  ```
- **curl:** the first token comes from the web app or `trun login`. With one you can make more, list and revoke
  them:

  ```sh
  curl -s -X POST $TR/api/tokens -H "Authorization: Bearer $TOKEN" \
       -H 'Content-Type: application/json' -d '{"machine": "ci"}'
  # 201 {"token": "tr_...", "api_token": {"id": 2, "machine": "ci", ...}, "notice": "..."}
  curl -s $TR/api/tokens -H "Authorization: Bearer $TOKEN"
  curl -s -X DELETE $TR/api/tokens/2 -H "Authorization: Bearer $TOKEN"
  ```

Who am I: `curl -s $TR/api/session -H "Authorization: Bearer $TOKEN"` (`signed_in`, `user`, `memberships`).

## 3. Install the GitHub App on the repository

Open `https://github.com/apps/<your-app-slug>/installations/new` and pick the repository (say `acme/shop`).
Without it, linking the repository fails with 400 and an `install_url` to this page. Details:
[docs/github-app.md](github-app.md).

There is no `trun` or API call for this step: it happens on GitHub.

## 4. Create the project (admin)

Only the admin creates projects. The creator becomes its first owner. `github_repo` is checked through the App
before anything is created.

- **Web:** *Create project* (home page or the side list), fill in the name and the GitHub repository, and untick
  *This project has a UI and starts with a design theme* for a project with no UI (an API, a library). Leave
  *Have an agent write down how this project works* ticked to add a first ticket that writes `AGENTS.md` and
  `docs/knowledge/` when the repository lacks them. Untick it for no ticket. *Create project*.
- **trun:**

  ```sh
  trun project create --name Shop --repo acme/shop --base main --prefix SH
  trun project create --name Billing-API --repo acme/billing --no-design   # no UI: no design theme
  # Created project 1: Shop on acme/shop, base main, keys SH-N.
  trun project list
  trun project show 1
  ```
- **curl:**

  ```sh
  curl -s -X POST $TR/api/projects -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
       -d '{"name": "Shop", "github_repo": "acme/shop", "base_branch": "main", "key_prefix": "SH"}'
  # 201 {"project": {"id": 1, "name": "Shop", "github_repo": "acme/shop", "installed": true, ...}, "notice": "Created Shop."}
  ```

  Optional fields: `needs_design` (default `true`: the project starts with a design theme, step 6, and implement
  tickets wait for it; `false` for a project with no UI, which never waits), `write_knowledge` (default `true`:
  add a first ticket that writes `AGENTS.md` and `docs/knowledge/` when the repository lacks them), `parallel` (tickets in progress at once, 1 to 8, default 1), `review_threshold` (agents review
  before implementing once this many pull requests wait, 1 to 50, default 3). `directory`, `checkout_skill` and
  `cypress_directory` are legacy (projects the server's own agent runs from a local checkout); leave them out.
  Change settings later with `PUT /api/projects/1` (owner; a field left out keeps its value).

## 5. Optional: a ticket-runner.yml

Most projects need no `ticket-runner.yml`. The server's defaults apply: agents read `AGENTS.md` and, when that folder is on the base branch, `docs/knowledge/README.md`; there is no setup command; the agent takes the test and build commands from `AGENTS.md`; the merge method is `merge`. A change of a default reaches every project without a change in any repository.

Add the file only for what differs. A key it does not name keeps the default. Commands that `trun` runs (`setup`, `services`, `cleanup`, `after_merge`) come only from this file on the base branch, never from the server. A minimal file:

```yaml
version: 1
requires: [git, node >= 20]     # tools each agent's machine must have
setup: [npm ci]                 # run before the agent starts, for every job
test: npm test                  # the command agents run and report
review:
  merge_method: squash          # merge, squash or rebase
  user_test: |                  # how the reviewer tries the change by hand (optional)
    npm run dev, then open http://localhost:5173 and sign in as demo / demo.
design: docs/design.html        # the project's design page (the default; see docs/design.md)
```

All the fields are in [backend/API.md](../backend/API.md#github-repository-ticket-runneryml-and-skills).
`setup`, `services` and `cleanup` run on each member's machine. The first time, `trun` shows those commands
and asks; the answer is kept in `~/.trun/approved.json`. When they change, it asks again. `trun work` does not
wait on that question: it gives the job back until someone runs `trun approve <project>` (`--yes` for a
service). A project with no commands needs no approval.

Commit it to the base branch. The server reads it on the next push (webhook) or when an owner refreshes:

- **Web:** *Settings → GitHub* shows the settings in effect. When there is no file it says *Using ticket runner's defaults*, with no error. Keys that come from the file are marked. *Refresh* reads again. When the repository has no `AGENTS.md` or no `docs/knowledge/`, the Knowledge tab and the GitHub panel say *Agents have no description of this project*. An owner can add the ticket that writes them.
- **trun:** `trun export --project 1` opens a pull request that adds `AGENTS.md`, `CLAUDE.md` and `docs/knowledge/` when they are missing, and never overwrites a file. It writes `ticket-runner.yml` only when a saved setting differs from the defaults.
- **curl:**

  ```sh
  curl -s -X POST $TR/api/projects/1/github/refresh -H "Authorization: Bearer $TOKEN"   # owner
  curl -s $TR/api/projects/1/github -H "Authorization: Bearer $TOKEN"   # config.error is "" when it is valid
  ```

## 6. Pick a design theme, or describe one

Every project with a user interface starts with its look: one HTML page in the repository (`design:` in
ticket-runner.yml, `docs/design.html` by default) that every screen follows. Pick a starter theme or describe your
own; a *design ticket* is created, a member's agent builds the page, and **the other implement tickets wait for
it**, so every screen is built on the same theme. A project without a UI skips this. Details:
[docs/design.md](design.md).

- **Web:** *Settings → Design*: preview the starter themes, pick one or describe yours; or *Skip* (no UI).
- **trun:**

  ```sh
  trun design themes                         # the starter themes
  trun design set --project 1 --theme <id>   # or --describe "Calm, lots of white, one green accent"
  trun design status --project 1
  trun design skip --project 1               # no UI (--undo to take it back)
  ```
- **curl:**

  ```sh
  curl -s $TR/api/design-themes -H "Authorization: Bearer $TOKEN"
  curl -s -X POST $TR/api/projects/1/design -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
       -d '{"theme": "<theme id>"}'           # or {"description": "..."}; 201 {design, key, notice}
  curl -s $TR/api/projects/1/design -H "Authorization: Bearer $TOKEN"                 # its state
  curl -s -X POST $TR/api/projects/1/design/skip -H "Authorization: Bearer $TOKEN"    # DELETE undoes it
  ```

  An owner's call creates the ticket (201); a member's becomes a proposal (202); 409 while a design ticket is
  already open.

## 7. Add requirements

Requirements say what the project must do. Tickets list the requirements they deliver, and the requirements page
shows which are covered.

A requirement has:

| Field | Values |
|---|---|
| `kind` (required) | `functional` (id prefix FR), `non-functional` (NFR), `business` (BR), `constraint` (CON), `interface` (IFR), `data` (DR), `transition` (TR) |
| `text` (required) | 1 to 2000 characters |
| `priority` | `must`, `should`, `could`, or empty |
| `area` | up to 10 letters or digits, e.g. `PAY`: the generated id becomes `FR-PAY-01` |
| `id` | leave it empty for the next free one, or give one like `FR-REG-04` (uppercase; a letter, then 1 to 3 `-` parts) |
| `source` | where it came from, up to 200 characters |

An owner's requirement is added at once (201 `{id, notice}`); a member's is sent to the owners as a proposal
(202 `{proposal, notice}`).

### One by one

- **Web:** *Requirements → Add requirement*. Area, Id and Source are under *More options*.
- **trun:**

  ```sh
  trun requirement add --project 1 --kind functional --text "A shopper pays by card." --priority must --area PAY
  # Added FR-PAY-01.            (a member sees: Proposed (proposal #7): ...)
  trun requirement list --project 1
  ```
- **curl:**

  ```sh
  curl -s -X POST $TR/api/projects/1/requirements -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
       -d '{"kind": "functional", "text": "A shopper pays by card.", "priority": "must", "area": "PAY"}'
  # 201 {"id": "FR-PAY-01", "notice": "Added FR-PAY-01."}
  curl -s $TR/api/projects/1/requirements -H "Authorization: Bearer $TOKEN"   # rows, coverage, drafts
  ```

  Change one with `PUT /api/projects/1/requirements/FR-PAY-01` (`{kind, text, priority, source}`), delete it with
  `DELETE` (refused while a ticket lists it).

### Many at once: import a requirements file

A requirements file has a `requirements` object and no work items. Importing it adds new ids and replaces those
it defines; it removes nothing. A minimal file, `requirements.json`:

<!-- requirements-example: tests import this block as it is (backend/tests/test_openapi.py) -->
```json
{
  "requirements": {
    "FR-PAY-01": {"kind": "functional", "priority": "must", "text": "A shopper pays by card."},
    "FR-PAY-02": {"kind": "functional", "priority": "should", "text": "A shopper sees a receipt after paying."},
    "NFR-PERF-01": {"kind": "non-functional", "priority": "must", "text": "Checkout answers within 300 ms."}
  }
}
```

Check it first (nothing changes), then import:

- **Web:** *Requirements → More → Import*, pick the file, *Check*, then *Import*.
- **trun:**

  ```sh
  trun import-requirements requirements.json --project 1 --check
  trun import-requirements requirements.json --project 1
  ```
- **curl** (multipart, the file in `work_items`):

  ```sh
  curl -s -X POST "$TR/api/projects/1/import?check=1" -H "Authorization: Bearer $TOKEN" -F work_items=@requirements.json
  curl -s -X POST $TR/api/projects/1/import -H "Authorization: Bearer $TOKEN" -F work_items=@requirements.json
  # {"checked": false, "result": {"requirements": {"added": ["FR-PAY-01", ...], ...}, ...}, "notice": "..."}
  ```

A full backlog file (epics and work items with acceptance criteria) imports the same way and creates tickets
directly; step 12 exports one.

## 8. Start the project

Jobs are handed out for a project with the App installed and a valid `ticket-runner.yml`, or no file (the defaults).

- **Web:** *Board → Start*.
- **trun:** not needed: a one-off owner decision, made in the web app or through the API (an agent can do it
  with your API token).
- **curl:** `curl -s -X POST $TR/api/projects/1/start -H "Authorization: Bearer $TOKEN"` (owner; `/stop` stops
  handing out new jobs).

## 9. Draft tickets from requirements, accept the draft

A draft asks an agent to read the requirements (up to 20 at a time) and the repository, and propose tickets with
acceptance criteria. For a GitHub project the draft is a job: the next `trun work` of a project member takes it
(step 11).

- **Web:** *Requirements*: tick the requirements, *Draft tickets*. When the draft is *Ready for review*, read its
  plan and *Accept: add to the board* (or *Discard*; a failed draft can be retried).
- **trun:** `trun work` runs the draft job. Queueing and accepting are owner decisions: the web app, or the API
  below (which an agent can call with your API token).
- **curl:**

  ```sh
  curl -s -X POST $TR/api/projects/1/drafts -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
       -d '{"ids": ["FR-PAY-01", "FR-PAY-02"], "note": "Stripe is already set up."}'
  # 201 {"id": 3, "notice": "Draft 3 is queued. ..."}
  curl -s $TR/api/projects/1/requirements -H "Authorization: Bearer $TOKEN"   # drafts[]: status, plan
  curl -s -X POST $TR/api/projects/1/drafts/3/accept -H "Authorization: Bearer $TOKEN"   # owner, when status is ready
  # {"id": 3, "created": ["SH-1", "SH-2"], "notice": "Draft 3 accepted. Added SH-1, SH-2 to the board as to do."}
  ```

  `/discard` and `/retry` work the same way (owner).

## 10. Show a board: public, or a view-only link

Both are off until an owner (or the admin) turns them on in *Project settings*. Existing projects stay private.

- **Public board.** Tick *Public board*. Anyone can open `/projects/{id}/board`, signed in or not. A visitor sees
  the project name, the columns, and each ticket's key, title and priority. They can *Request to join*; signed out,
  that goes through GitHub sign-in first. Public projects also appear in the side bar, so people can open them
  without the address. Turning it off takes effect on the next request. A private project's
  address answers *This board is not available* and 404.
- **Share a view-only link.** *Create link* makes `/share/{code}` (the project id is not in the address). Signed
  out, a visitor sees the board and can open a ticket to read its title, details, status, priority, epic,
  dependencies, goal, scope and acceptance criteria. They cannot change anything. A ticket that needs human is marked
  *Needs human*, without its note. *Replace link* makes a new address and the old one stops working. *Turn off*
  does the same. Signed in, the link opens the real board (or *Request to join* when the project is private and
  you are not a member; the shared board itself when the project is hidden from you).
- **Hide the project.** Tick *Hide this project* in *General* and save. Only its members, the people you invite and the
  admin can then see that it exists. It turns the public board off; a share link keeps working until you turn it off.

```sh
# owner
curl -s -X PUT $TR/api/projects/1/public-board -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
     -d '{"enabled": true}'
curl -s -X POST $TR/api/projects/1/share-link -H "Authorization: Bearer $TOKEN"
# anyone, no token
curl -s $TR/api/public/projects/1/board
curl -s $TR/api/share/<code>
```

## 11. Members join, owners approve

- **Web:** a teammate signs in and opens *Join a project*, picks it and asks (as many projects as they like). The
  project's owners approve it in the project's *Settings* (under Members), or the admin on the *Admin* page, where
  the admin can also make them an owner. Owners decide members' proposals on the project's *Proposals* page.
- **Invite:** an owner enters a GitHub username in *Settings*, under Members. The person accepts on *Join a project*
  after they sign in. This is the only way into a hidden project.
- **trun:** joining and deciding are people's decisions, made in the web app or through the API below. A member
  proposes with `trun requirement add` (above) and `trun propose ticket|edit|requirement`.
- **curl:**

  ```sh
  # the teammate
  curl -s $TR/api/projects/directory -H "Authorization: Bearer $THEIR_TOKEN"
  curl -s -X POST $TR/api/projects/1/join -H "Authorization: Bearer $THEIR_TOKEN" -H 'Content-Type: application/json' \
       -d '{"note": "I work on checkout."}'
  # the admin
  curl -s $TR/api/admin/requests -H "Authorization: Bearer $TOKEN"
  curl -s -X POST $TR/api/admin/requests/5/approve -H "Authorization: Bearer $TOKEN"
  curl -s -X PUT $TR/api/projects/1/members/12 -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
       -d '{"role": "owner"}'                                    # optional: make them an owner
  # an owner, for members' proposals
  curl -s "$TR/api/projects/1/proposals?status=pending" -H "Authorization: Bearer $TOKEN"
  curl -s -X POST $TR/api/proposals/7/approve -H "Authorization: Bearer $TOKEN"   # or /reject {"note": "..."}
  ```

## 12. Members run `trun work`

Each member's agent runs on their own machine. When the App may write, jobs use a short-lived token for that
repository; otherwise they use the person's own GitHub login. `trun work` asks the server for the next job
(implement, review, merge or draft), clones the repository, runs the agent and reports back. Two agents never
get the same job. If the project's `ticket-runner.yml` has `setup`, `services` or `cleanup` commands, approve
them first (`trun approve 1`); otherwise `trun work` gives the job back and prints that command.

```sh
trun approve 1            # show the project's commands and confirm they may run here
trun work                 # until Ctrl-C
trun work --once          # one job
trun work --project 1 --reviews-only
trun status               # what runs on this machine
```

The API it uses (`POST /api/jobs/next`, heartbeats, reports) is in [docs/agents-protocol.md](agents-protocol.md),
for anyone writing another client. The web board shows who works on what, live.

## 13. Review, merge, budgets

- **Review.** When an implementation's pull request passes CI, another member's agent reviews it (never the
  author's own account, unless the project has one member or no other member's agent is connected; then the
  author's agent reviews it with a comment, since GitHub does not let an account approve its own pull request). A
  card in review shows who is reviewing it, or why nobody is yet (CI, no agent connected). The bar above the board
  counts the connected agents: working, idle, and paused because their owner's token budget is reached. The reviewer's agent approves and merges it; when CI is
  still running or the branch is behind, a merge job merges it later. Changes requested send it back to the author. Watch it on the board; each ticket's **Log** shows every job that ran on it (who, which machine, how it ended
  and why) and the agent's output.
- **Stuck agents.** An agent that reports need-help hands the ticket to the next agent with its note; after three
  stuck attempts in a row the ticket needs human. A report marked `--needs-person` does that on the first attempt.
  The card opens with the steps. A project owner, or the person whose agent ran it, writes what is
  missing on the card and moves it back to to do. The details stay on the ticket for every later agent and person.
- **Budgets.** Each person limits what their own agents spend **on each project**: the most tokens per day, week
  or month (only runs on that project count). It is soft: a running job finishes, then `trun work` waits for the
  reset on that project; other projects are unaffected.
  - **Web:** *Project settings → Token budget*; *Usage* (with a project selected) shows yours there.
  - **trun:** `trun work` reads the budget for the project it is about to take a job from, before every job.
  - **curl** (project `1`):

    ```sh
    curl -s $TR/api/projects/1/budget -H "Authorization: Bearer $TOKEN"
    curl -s -X PUT $TR/api/projects/1/budget -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
         -d '{"max_tokens": 2000000, "period": "week", "timezone": "Europe/Berlin"}'   # null removes the limit
    curl -s "$TR/api/usage?project_id=1" -H "Authorization: Bearer $TOKEN"
    ```

## 14. Export the backlog

Take the requirements, or the whole backlog (epics, requirements and work items, without statuses), to another
ticket-runner or into version control.

- **Web:** *Requirements → More → Export requirements* or *Export backlog*.
- **trun:**

  ```sh
  trun export-requirements --project 1 -o shop-requirements.json
  trun export-requirements --project 1 --backlog -o shop-backlog.json
  ```
- **curl:**

  ```sh
  curl -s $TR/api/projects/1/export/requirements -H "Authorization: Bearer $TOKEN" -o shop-requirements.json
  curl -s $TR/api/projects/1/export/backlog -H "Authorization: Bearer $TOKEN" -o shop-backlog.json
  ```

Both files import as they are (step 7).
