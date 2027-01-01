# trun

How jobs, leases, GitHub tokens and updates behave is in [docs/knowledge/](../docs/knowledge/README.md). This page is the CLI.

The agent-side CLI of ticket-runner. `trun` signs in to a ticket-runner server, takes jobs (implement a ticket,
review a pull request, merge an approved one, draft tickets for requirements), runs **your own** coding agent
(Claude Code, Grok Build, Codex, or a custom agent from [docs/custom-agents.md](../docs/custom-agents.md)) on them in a temporary clone, streams the agent's output to the ticket's Log, measures the token
usage, and reports back. A job's GitHub token never goes to the server.

The job protocol it speaks is in `docs/agents-protocol.md`; the short teammate guide is `docs/agents.md`.

## Install

Python 3.10 or newer, `git`, and the GitHub CLI `gh` (signed in with `gh auth login`).

```sh
pipx install "git+https://github.com/Tech-fa/multi-agent-ticket-runner.git#subdirectory=cli"
# or, from a checkout: pipx install ./cli
trun --help
```

Dependencies: httpx, typer, tomli-w, PyYAML, keyring and sigstore. trun does not import the backend package.

Or install the exact trun your server expects, straight from it:
`pipx install https://tickets.example.com/api/cli/trun-<version>-py3-none-any.whl` (`GET /api/cli` names the file).

### Updates

The server's image carries the trun built from the same commit, and every response says that version in the
`X-Trun-Version` header. A trun older than that is refused with 426 before it can take new work. trun then
downloads the new version from the server (`/api/cli/…`), installs it into the Python it runs on, and starts the
same command again. While any job of this trun is running, a 426 does not install: `trun work` stops taking new
jobs, lets the running ones finish and report, then updates and starts again. If another session on this machine
still has a job, a new `trun work` stays open, names every open job, and updates when they finish. Ctrl-C stops
that wait at once. Only one session installs; the others start again on the new version. `trun report` and the
other commands an agent runs inside a job never update and never wait; when the server refuses them they name
the job the update is waiting for and answer `trun is updating after this job`. A job already running can always
report, beat, upload logs, renew its GitHub token and download ticket files on the old version, so nothing in
flight is lost. If the server does answer "update first" during a job, cleanup still finishes. Every update
attempt is written to `~/.trun/updates.log` (mode 0600): time, server, from version, to version, SHA-256, what
was verified, and the result. `trun status` shows the last one.

trun does not update itself when it runs from a source checkout (pull and `pip install -e ./cli` instead), or with
`TRUN_NO_AUTO_UPDATE=1` or `auto_update = "off"` in `config.toml`, where it prints the command to run.

The `download` in the 426 answer must be exactly `/api/cli/trun-<version>-py3-none-any.whl`, with that version equal
to the answer's version and higher than the running one. Anything else is refused. Redirects are not followed, and
the file is refused above 20 MB.

Updating from a server is a choice per server, kept as `auto_update = "ask" | "on" | "off"` (default `ask`). The
first time a server asks for an update, trun says "This server can replace trun on this machine. Only allow it for a
server you trust.", shows the version and the file's SHA-256, and asks. Answering yes sets `on` for that server.
With no terminal attached and `ask`, trun stops and prints the command to run by hand.

trun then fetches the GitHub release `cli-v<version>` of the repository in `trusted_builds` (`config.toml`, default
`Tech-fa/multi-agent-ticket-runner`). It compares the file's SHA-256 with `SHA256SUMS`, refuses a release that has a
`YANKED` file, and verifies the attestation bundle `attestation.sigstore.json`: the bundle must be valid, name this
file's SHA-256, and have been made by `.github/workflows/cli-release.yml` of that repository on `main`. A version
with no such release is refused: `trun <version> from <server> is not a release of <repository>. Not installed.`
The refusal names what was expected and what was found.

A self-hosted fork that publishes its own signed releases is trusted only after the person on that machine runs
`trun trust <owner>/<repo>`. That command says "releases built by <owner>/<repo> will be installed on this machine
without asking" and asks to confirm. The server cannot set or suggest `trusted_builds`; its message may name the
repository, and the person types the command.

## Getting started

```sh
trun login https://tickets.example.com   # shows a code; approve it in the browser
trun github                              # checks gh; offers `gh auth setup-git`
trun agent claude                        # or grok, or codex
# or: trun agent add my-agent            # another coding agent; see docs/custom-agents.md
trun git-identity                        # who the commits are by; --name and --email set it
trun work                                # take jobs until Ctrl-C; finds a browser tool by itself
trun can                                 # optional: show what it found, or set desktop/mobile by hand
```

## Commands

| Command | What it does |
|---|---|
| `trun login <server> [--machine NAME] [--no-browser]` | Device flow: `POST /api/device/start`, prints the code and the URL, opens the browser, polls `/api/device/token`, stores the API token. The server must be `https://`, except `http://localhost`, `http://127.0.0.1` and `http://[::1]`. |
| `trun logout` | Revokes this machine's token on the server when it can, and forgets it locally. |
| `trun github [--yes]` | Checks that `gh` is installed and `gh auth status` is OK, shows the GitHub login, and offers `gh auth setup-git` so plain git over https uses gh's login. |
| `trun git-identity [--name NAME] [--email EMAIL]` | Who the commits of jobs are by (see **Who the commits are by**). With options: saves it in `config.toml`. Without: shows the identity in use and where it comes from. The email becomes public in the commits of a public repository. |
| `trun can [browser] [desktop] [mobile] \| --none \| --auto` | What the agent on this machine can do for a hands-on review test. A ticket can need a browser, a desktop app or a mobile simulator to be tested; its review is offered only to a machine that can. With no `can` in config.toml, `trun work` and `trun next` ask the agent which MCP servers it has (about 15 s, no prompt) and add `browser` when a connected server can open a page and click, or is a known browser server such as `chrome-devtools` or `playwright` when the actions cannot be listed. A person's `can` always wins. `--none`: none of them. `--auto`: remove `can` and find a browser again. No arguments: show the current answer and whether it was found by itself or set here. Desktop and mobile stay manual: set the whole list. |
| `trun agent claude\|grok\|codex [--bin PATH] [--model NAME] [--review-model NAME] [--show] [--list-models] [--yes]` | Sets the default agent and checks its binary. `--model` is used for implement and draft jobs; `--review-model` for reviews (falls back to `--model`). Pass an empty value (`--model ""`) to clear. `--show` prints the command line trun uses (and a separate line for reviews when the model differs). `trun agent grok --list-models` lists Grok Build model names. The first time on a machine it shows the unattended-permissions warning (below) and asks you to confirm. A machine already set to the old Cursor agent keeps working; run `trun agent grok` to move it. `trun agent NAME` also chooses a custom agent already saved in config.toml. |
| `trun agent add NAME` / `list` / `remove NAME` / `test [NAME]` | Add, list, remove or test a custom coding agent. Settings come only from this machine's config.toml. See [docs/custom-agents.md](../docs/custom-agents.md). |
| `trun work [--project ID\|slug\|name] [--tickets-only\|--reviews-only] [--at-a-time N] [--once] [--keep] [--yes] [--ignore-limit]` | The loop (below). Without `--project`, trun asks which project this session is for (or picks the only one). `--tickets-only` takes implementations, drafts and merges; `--reviews-only` reviews and merges. `--keep` gives each job a workspace of its own and keeps it, for debugging. `--yes` accepts the unattended-permissions warning without asking (for a service). `--ignore-limit` tries a job now even if this agent's usage limit is paused. |
| `trun approve <project> [--yes]` / `trun approve --list` | Show a project's `requires`, `setup`, `services` and `cleanup` (and the difference from the commands already approved) and ask before they may run on this machine. `--yes` records the approval without asking, for a service setup. `--list` shows what is approved. |
| `trun next [--project ID\|slug\|name]` | Interactive: claims one job, prepares the workspace exactly like `work`, prints the brief and the workspace path, and exits. Your own agent session does the work. When the App may write, it prints `export GH_CONFIG_DIR=…` for that job's token folder. Exit code 3 when your token budget is reached (below). |
| `trun report done --pr URL --test-cmd CMD [--test-output-file F] [--usage-input N --usage-output N]` | The pull request is ready. The server checks it on GitHub. |
| `trun report need-help --note "…" [--steps "…" \| --steps-file F] [--reply "…" \| --reply-file F] [--needs-person]` | Stuck: the note, the recommended steps, and the reply a person can send. `--needs-person` makes the ticket wait now. Older calls with only `--note` still work. |
| `trun report review --approved [--merged] \| --changes-requested [--note …] \| --commented-approve [--merged]` | The review's result (`--commented-approve` when GitHub does not let this account approve). |
| `trun report draft --answer-file F` | A requirement draft's JSON answer. Every `trun report` takes `--usage-input N --usage-output N`. |
| `trun heartbeat [KEY]` | Extends the lease of an interactive job. |
| `trun release [KEY] --reason "…" [--usage-input N --usage-output N]` | Gives a job back: the ticket returns to the queue with its branch and pull request. |
| `trun status` | The agent on this machine (program, version, signed in or not), the name on commits, a usage-limit pause if one is on, then your token budget for this period and the open runs: lease, workspace, the last log lines. |
| `trun propose ticket --title … [--body-file F] [--bug-of KEY] [--reason …]` | A new ticket. |
| `trun propose edit KEY --field value … [--field-file F]` | Changes fields of a ticket. trun reads the ticket's form (`GET /api/tickets/KEY`), merges your fields over it, and sends it. `--description-file notes.md` reads a field from a file. |
| `trun propose requirement --text … [--kind …] [--priority …] [--id …] [--edit ID]` | A new requirement, or a change to one. |
| `trun project create --name … [--repo owner/name] [--base main] [--prefix T] [--parallel N] [--review-threshold N] [--json]` | A token cannot create a project. Open the board in the browser and use Create project. |
| `trun project list [--json]` / `trun project show ID [--json]` | The projects you are in, and one project's settings and your role. |
| `trun requirement add --project ID --kind K --text … [--priority must\|should\|could] [--area A] [--id ID] [--source …] [--reason …] [--json]` | Adds a requirement (kinds: functional, non-functional, business, constraint, interface, data, transition). In a project with more than one member this is a proposal until an owner approves it in the browser, and trun says so. |
| `trun requirement list --project ID [--kind K] [--state S] [--json]` | The requirements with the state of the tickets that deliver them. |
| `trun export --project ID` | A token cannot export. Download the files in the browser, on the project's Settings page, then add them to the repository. |
| `trun export-requirements --project ID [--backlog] [-o FILE]` | Members: downloads the project's requirements (`--backlog`: epics, requirements and every work item) as a work items JSON file another ticket-runner imports. Statuses are not included. Without `-o` it prints the file. Not the same as `trun export`, which writes repository files. |
| `trun import-requirements --project ID FILE [--check] [--reason …]` | Imports a requirements file or a backlog file. `--check` shows what would change. In a project with more than one member the import is a proposal until an owner approves it in the browser. |
| `trun trust <owner>/<repo>` | Trust signed CLI releases built by that GitHub repository. Prints that those releases will be installed on this machine without asking, and asks to confirm. Writes `trusted_builds` in `config.toml`. The server cannot set this value. |
| `trun config-show` | Prints config.toml, including `env_keep`. |

The report commands find the job from the folder you are in (any folder inside its workspace), from
`$TRUN_RUN_ID` (set for agents started by `trun work`), or from `--key KEY`.

`propose` goes through the normal write endpoints: a member's change becomes a proposal for the owners. An owner's
token does the same in a project with more than one member, unless "Owners' agents may change tickets directly"
is on. trun prints which happened. Inside a job, the proposal names the ticket it came from.

## Who the commits are by

```sh
trun git-identity --name "Your Name" --email "you@example.com"
```

This is saved as `[git_identity]` in `config.toml` and used for every project on this machine. Without it, trun
uses what git gives in a job's folder: it asks git in a throwaway repository under `~/.trun/work` with the
project's remote, so `includeIf` rules for that folder or remote apply. A name or email git would guess from the
machine does not count. (`trun git-identity` and `trun status` ask without a project, so a rule about a remote
does not show there.)

trun finds the identity before it asks for a job. With none, `trun work` and `trun next` take no job that could
commit: they run the merge jobs that wait (`trun next`: one), which make no local commit, and otherwise exit with
an error that shows the command above. `trun export` needs an identity too.

The agent, the project's commands and trun's own git commands get it as `GIT_AUTHOR_NAME`, `GIT_AUTHOR_EMAIL`,
`GIT_COMMITTER_NAME` and `GIT_COMMITTER_EMAIL`, which win over every git setting. trun does not change your git
settings. `trun next` does not start your agent, so it prints the `export` lines to run in the shell that commits.

When a job reports done with commits it made under another author, trun prints a warning that names them. The
report is still sent and the commits are not rewritten.

The email becomes public in the commits of a public repository; GitHub's noreply address avoids that. trun does
not send it to the ticket server and replaces it with `[redacted]` in uploaded logs, notes and reports.

## The unattended-permissions warning

The first `trun work` on a machine (and `trun agent` when it sets an agent) prints a warning and asks you to
confirm, default no:

- the agent runs unattended with its permission prompts off (`--permission-mode bypassPermissions`, `--force`,
  `--dangerously-bypass-approvals-and-sandbox`, or the `flags` you set);
- each job runs in a temporary clone with a private `TMPDIR`. A file sandbox is on by default where the
  machine supports it (see Security); `sandbox = "off"` runs the agent as you, on the host, as before;
- when the server's GitHub App may write, the job uses a short-lived token for that repository; otherwise it
  uses your own git and `gh` credentials, so it pushes, opens, approves and merges pull requests as your
  GitHub account.

Your answer is kept in `config.toml` as `accepted_unattended = true`, so trun asks once per machine. Answering
no (or no terminal to answer from) stops without running anything. `--yes` skips the question and records the
same answer: use it in a service unit or a script, after you have read the warning once.

## `trun work`

It asks `POST /api/jobs/next` with this machine's name, the agent, and `can` (found at start, or the `can` you
set). It prints `Browser tests: yes (found chrome-devtools).` or that no browser was found, then one line with
how many environment variables jobs will not inherit and how to keep one (`env_keep` in `config.toml`). Nothing to do (204): it waits 30 s, then
longer each time, up to 5 minutes. It runs up to `--at-a-time` jobs at once (default 1), each in its own thread.
Ctrl-C stops taking jobs, stops the running agents, gives their jobs back ("Stopped by the user") and cleans up.

It prints `Sandbox: on (bwrap)` or `Sandbox: on (sandbox-exec)`, or why the sandbox is off.

**Token budget.** Before it asks for each job on a project, `trun work` reads `GET /api/projects/{id}/budget` (you set
the budget on that project's settings page: a number of tokens per day, week or month, in your timezone). When it is
reached on that project, trun takes no job there that runs an agent, prints once

```
Token budget reached: 2.1M of 2.0M this week; resets Mon 00:00 Europe/Berlin
```

and sleeps until the reset, looking again every 15 minutes in case you raise the budget. Other projects are
unaffected. The budget is soft: a job that is already running always finishes, so a period can end a little over it.
The server applies the same rule per project (`POST /api/jobs/next` answers 429 with `reason: "budget"`), so a second
machine stops on that project too. Tokens are counted as on the Usage page: input + output + cache read + cache
write, every run of yours on that project and machine. Merge jobs run no agent and use no tokens, so over the budget
`trun work` still takes them on that project: it asks for merges only until the reset.

Each job:

1. **Workspace** `~/.trun/work/<OWNER>__<REPO>-<random>/`: `repo/` (the clone), `files/` (the ticket's attachments),
   `brief.md`, `agent.log`, `tmp/` (the agent's `TMPDIR`, and Claude's `CLAUDE_CODE_TMPDIR`). The clone uses a mirror,
   `~/.trun/mirrors/OWNER__REPO.git` (`git clone --mirror`, then `git fetch --prune` before each clone):
   `git -c core.hooksPath=/dev/null -c core.commitGraph=false clone --reference-if-able <mirror> --dissociate https://github.com/OWNER/REPO.git repo`.
   Every git command trun itself runs passes `-c core.hooksPath=/dev/null`, so a hook cannot run inside trun's
   own steps. The first job clones. While `trun work` runs, later jobs reuse the folder: changes, local branches
   and untracked files are removed and `origin` is fetched, but files git ignores and `node_modules`, `.venv` and
   `venv` stay, so packages are not installed again. Refresh also puts git's own files back to what the fresh
   clone had: everything in `.git/hooks` is removed, `.git/config` is rewritten to the content trun saved at
   clone time (a copy is kept in the workspace root), `.git/info/attributes` and `.git/info/exclude` go back
   to the clone-time content, and git worktrees and `.git/modules` are removed. One job uses a folder at a
   time (`--at-a-time 2` keeps two). A
   folder whose setup failed is not reused. A workspace that ran a review of someone else's pull request is not
   kept: it is removed after the job, unless the pull request's author is the person running trun. Implement
   and draft jobs keep it. The log line is `Not keeping this workspace: it ran someone else's pull request.`
   - implement: branch `KEY` from `origin/BASE`, or `origin/KEY` when it exists (a re-run);
   - review: the pull request's head (`refs/pull/N/head`, else `gh pr checkout N`);
   - draft: the base branch;
   - merge: no clone and no agent: `gh pr merge <url> --<method> --match-head-commit <sha>`, then `report merge`.
2. **Project config**: `ticket-runner.yml` from the base branch (`git show origin/BASE:ticket-runner.yml` after
   the fetch). `requires`, `setup`, `services` and `cleanup` always come from that file. When the base branch has
   no file, the server's copy in the job is used. When the checked-out branch changes `ticket-runner.yml`, the
   job notes it; a review brief also says: "This pull request changes ticket-runner.yml. Its commands were not
   run. Read the change." `requires` is checked with `which` and `<tool> --version`. When something is missing,
   the job is released ("This machine lacks: …") and the project is skipped for an hour. Before `setup` or
   `services.up` run, their commands (with `requires`, `services.down` and `cleanup`) must be approved on this
   machine (`trun approve`, below). Then `setup` runs, then `services.up`, before every job: on a kept folder
   they should find most of the work done. When `services.up` fails because the services are still up, trun
   runs `services.down` and tries once more.
3. **The agent** runs with cwd `repo/`, in its own process group, with a short environment (see Security):
   the allowlist, `TMPDIR` of the workspace, `TRUN_RUN_ID`, `TRUN_WORKSPACE` and `TRUN_HOME`, the commit
   author (`GIT_AUTHOR_*`, `GIT_COMMITTER_*`), plus that
   agent's own sign-in variables. When the App may write, `GH_CONFIG_DIR` points at `<workspace>/gh`
   (`hosts.yml`, mode 0600) and `GH_TOKEN` is unset; trun rewrites the file when the token has less than 15
   minutes left. When the App may only read, `GH_TOKEN` comes from `gh auth token`. The prompt is the brief (a
   brief over 100 KB is passed as "read brief.md").
4. **While it runs**: a heartbeat every 60 s with the usage so far; the chat lines are uploaded every 5 s; the
   watchdog stops an agent with no output for `quiet_seconds` (default 300) and releases the job ("went quiet;
   continue the existing branch and pull request"), and stops one running longer than `max_minutes` (default 60,
   or the ticket's own limit) and reports need-help with the last log lines. A lost lease (heartbeat 404/409)
   stops the agent.
5. **When the agent exits**: if it ran `trun report …`, done. If the agent program reported its own usage limit
   (session, weekly, or another plan limit), trun gives the job back once with a short note, keeps the work, and
   pauses that agent (see **The agent's usage limit** below). Otherwise exit 0 releases the job ("the agent ended
   without reporting"); another exit code releases it with the tail of the log. After a report, the final usage
   totals are sent (`POST /api/jobs/{run}/usage`), since the agent's last turn comes after its report.
6. **Cleanup, always**: the config's `cleanup`; then every process left in the agent's
   process group, or whose working folder or command line is under the workspace (never trun itself or the
   processes above it); containers labelled `trun.workspace=$TRUN_WORKSPACE` are
   removed (agents are told to label theirs); the workspace and the config's own services stay for the next job,
   except after a review of someone else's pull request. In that case, and when trun stops (Ctrl-C, or to update
   itself), it runs `services.down` and deletes the workspace. If trun was killed, the next `trun work` deletes
   what it left. Data in the services stays between jobs too: reset it in `cleanup` if your tests need a clean
   start.

`trun report …` run by the agent inside a `trun work` job does not call the server itself: it hands the call to
the running `trun work` through `relay/` in the workspace. That trun adds the usage it measured, sends it, and
knows the job was reported.

## The agent's usage limit

When Claude Code, Codex or Grok Build reports that **this account** cannot continue (for example Claude's 5-hour
session limit), `trun work` notices. A short "too many requests" or "overloaded" error is not this limit: the agent
retries those itself. The same words in a ticket, in code, in a tool result or in a normal answer do not pause trun.

It gives the job back once. Unfinished implement work is committed on the ticket branch with an "unfinished"
message and pushed. A draft has no ticket branch, so the workspace is kept, and the next run of that draft
continues there. If the unfinished implement work cannot be pushed, the workspace is kept the same way.
A review of someone else's pull request is never pushed. The ticket note is one short line, such as "Claude's
session limit was reached on laptop. The work so far is on the branch." Attempt counts do not change.

`trun work` then takes no job that uses this agent until the reset, and says: "Claude's session limit is reached.
It resets at 15:00. Continuing then." Times are local, with the date when it is not today. Merge jobs use no
agent and still run. Every `trun work` on this machine that uses the same agent waits together. Another agent is
not affected. When the limit is one model only and `review_model` is another model, jobs for the other model may
continue. After the reset, trun starts again by itself, with a small random delay. If the reset time is unknown,
it tries again after 15 minutes, then waits longer each time, up to 1 hour. Ctrl-C stops at once. `trun status`
shows the pause. `trun work --ignore-limit` tries now, for someone who bought more usage.

This is not ticket runner's weekly token budget. That budget is set on the project, counts tokens ticket runner
has recorded, and already pauses implement, review and draft jobs on that project while merges still run. The
agent's own usage limit is the coding agent's account limit on this machine.

`when_limited` in `config.toml` is `"wait"` by default. Set it to the name of another agent installed here
(`claude`, `grok`, `codex`, or a custom agent added with `trun agent add`) to use that agent until the reset.
trun never switches unless you set this: the other agent can cost money on another account. The board records
the agent that really ran each job.

## `trun next` (interactive)

`trun next` prepares the workspace like `work`, prints the brief, and stores the run in `~/.trun/runs.json`.
When your token budget is reached it takes nothing, prints the "Token budget reached: …" line and exits with
code 3.
There is no background heartbeat: run `trun heartbeat KEY` (or any trun command for that job) at least every
30 minutes, or the lease expires and the ticket goes back to the queue. Finish with `trun report …` from inside
the workspace. trun then runs the config's cleanup and removes the workspace (it stays if your shell is in it).

Usage in this mode: `--usage-input/--usage-output` on `trun report …` and `trun release` is stored as self-reported.
Without them, for Claude Code, trun reads the counts from the session's transcript in `~/.claude/projects/` (only the
numbers are sent):

- It counts the sessions started in the workspace, and the session that drives the job from any other folder. Claude
  Code tells the commands it runs which session they belong to (`CLAUDE_CODE_SESSION_ID`); `trun next` remembers it.
- It counts from when `trun next` took the job until the report or release, subagents included. Work before the job
  and other jobs of the same session are left out.
- It sends nothing when it cannot tell: one session has two jobs open at the same time, or a job is taken in one
  session and ended from another (also after `/clear`, which starts a new session) outside the workspace.
- When trun finds out that the lease of the job ended, it sends the usage then. The server takes it for an hour.
  `trun status` and `trun work` find it too; they count up to the end of the lease.

When nothing could be counted, trun says so after the report or release, and the board shows the job as "Not measured".

## The config file

`~/.trun/config.toml` (or `$TRUN_HOME/config.toml`):

```toml
server = "https://tickets.example.com"
agent = "claude"          # claude | grok | codex, or a custom name added with `trun agent add`
at_a_time = 1
quiet_seconds = 300
max_minutes = 60
accepted_unattended = true  # you confirmed the unattended-permissions warning (or ran with --yes)
# can = ["browser"]         # missing: find a browser at start. Set by `trun can`; `--none` writes []; `--auto` removes it.
# env_keep = ["NAME", "PREFIX_*"]  # extra variables jobs may inherit; `trun config-show` lists this
sandbox = "auto"            # auto | required | off. auto (default): use the sandbox when the tool is there.
                            # trun work refuses to start without a working sandbox unless this is "off"
# sandbox_deny = ["/path"]  # extra paths the sandbox may not read
# sandbox_write = ["/path"] # extra paths the sandbox may write
auto_update = "ask"         # ask | on | off. Whether this server may replace trun on this machine
trusted_builds = "Tech-fa/multi-agent-ticket-runner"  # GitHub owner/repo whose signed CLI releases this machine installs
when_limited = "wait"       # wait, or the name of another agent set up on this machine

[git_identity]            # who the commits of jobs are by, set by `trun git-identity`. Missing: git's settings
name = "Your Name"
email = "you@example.com"

[agents.claude]
bin = "/opt/homebrew/bin/claude"   # default: found on PATH
model = "opus"                     # or: trun agent claude --model opus
review_model = "sonnet"            # optional; reviews only (`trun agent --review-model …`), else model
args = []                          # extra arguments after trun's flags (do not also put --model here)

[agents.codex]
flags = ["--json", "--full-auto"]  # replaces trun's default flags (see below)

[agents.my-agent]         # a custom agent: docs/custom-agents.md
command = ["my-agent", "run", "--model", "{model}", "{prompt}"]
check = ["my-agent", "status"]
state = ["~/.my-agent"]
pass_env = ["MY_AGENT_API_KEY"]
output = "text"
```

The API token is not in this file. It is in the OS keychain (service `trun`, user = the server URL), or, when no
keychain works, in `~/.trun/credentials` with mode 0600. `TRUN_TOKEN` overrides both.

Other files: `runs.json` (open runs), `skips.json` (projects skipped for missing prerequisites or unapproved
commands), `approved.json` (the hash of each project's approved commands, per server), `limits.json` (this
machine's usage-limit pause per agent: kind and reset time only), `work/`, `mirrors/`.

## How each agent is driven

| Agent | Command | Usage read from |
|---|---|---|
| Claude Code | `claude -p <brief> --output-format stream-json --verbose --permission-mode bypassPermissions` | each assistant message's `usage` (one count per message id), replaced by the final `result` event's `modelUsage` (every model, subagents too) or `usage`; `total_cost_usd` as the cost |
| Grok Build | `grok -p <brief> --always-approve --trust --output-format stream-json` | the final `result` event's `usage` `{inputTokens, outputTokens, cacheReadTokens, cacheWriteTokens}`; a failed run writes no `result` line |
| Codex | `codex exec --json --dangerously-bypass-approvals-and-sandbox <brief>` | `turn.completed` `usage` (summed per turn), or the older `token_count` running totals. Cached tokens are counted apart: input = `input_tokens - cached_input_tokens` |
| Custom (`output = "text"`) | the `command` list from config.toml, with `{prompt}` and `{model}` filled in, never a shell | unavailable: weekly token limits cannot count this agent. See [docs/custom-agents.md](../docs/custom-agents.md) |

The flags were checked against `--help` of Claude Code 2.1.349 and codex-cli 0.44.0, and against Grok Build's
headless guide (`stream-json`, `--always-approve`, `--trust`). The Grok Build and earlier Cursor-shaped output
formats, usage included, come from recordings and that guide. The Claude Code and Codex output formats come
from their documentation (their recordings here show only a signed-out failure). See `tests/test_adapters.py`
for which fixtures are real. Each agent's own sign-in is its own: trun never reads it.

The ticket's Log gets the agent's words, one line per tool call (the command or the path only), and the final
answer. Tool results stay in the local `agent.log`.

## Security

- The only credential the server sees is trun's API token. A token not used for 30 days stops working; run
  `trun login` again. The Profile page shows when each token was last used and from which address.
- Logs, notes, test output and report bodies are scrubbed before they are uploaded, and the server scrubs
  the same shapes again when it stores them (so an older trun is covered too). Replaced with `[redacted]`:
  the trun API token; the job's GitHub token; the email on the commits; the value of every job environment variable whose name looks
  secret (`*TOKEN*`, `*SECRET*`, `*PASSWORD*`, `*PASSWD*`, `*KEY*`, `*CREDENTIAL*`, `*_DSN`, `DATABASE_URL`)
  when the value is 8 characters or longer; GitHub tokens (`ghp_`, `gho_`, `ghu_`, `ghs_`, `github_pat_`);
  `sk-…` and `sk-ant-…` keys; `AKIA…` AWS key ids; Slack tokens (`xox?-`); `-----BEGIN … PRIVATE KEY-----`
  blocks; `Authorization: Bearer …` and `Basic …` headers; passwords in URLs (`scheme://user:password@host`).
  The local `agent.log` in the workspace is not changed. This is a safety net, not a promise: a secret that
  does not match these shapes, or that is shorter than 8 characters, can still be uploaded. Do not print
  secrets.
- `trun login` and every request refuse an `http://` server unless the host is `localhost`, `127.0.0.1` or `::1`.
  An `http://` server already in `config.toml` is refused with a message to log in again with `https://`.
- A self-update only installs `/api/cli/trun-<version>-py3-none-any.whl` from that same server, at most 20 MB, and
  only after the path, version, size, SHA-256, yank and build-attestation checks against the GitHub release of
  `trusted_builds`. A version that is not a signed release of that repository is refused. The first update from a
  server asks; `auto_update` in `config.toml` remembers the answer. `trusted_builds` is set only by `trun trust` on
  this machine.
- A token cannot approve join requests, change roles, change project settings (repository, base branch, budgets,
  sharing, the public board), edit skills, knowledge documents or the design, list or mint tokens, or use admin
  routes. Those answer 403 "Do this in the browser." `trun project create`, `trun design` and `trun export` say
  to do the same thing in the browser. `trun logout` may still revoke this machine's own token.
- In a project with more than one approved member, a ticket or requirement created or edited with a token is a
  proposal, even when the token belongs to an owner. An owner approves it in the browser. A project with one
  member applies the change at once. Owners can turn this off with "Owners' agents may change tickets directly".
- When the server's GitHub App may write, a job gets a short-lived token for that repository only. trun writes
  it to `<workspace>/gh/hosts.yml` (mode 0600), sets `GH_CONFIG_DIR`, and does not set `GH_TOKEN`. The file is
  rewritten before the token ends, registered for scrubbing each time, and removed with the job. When the App
  may only read, the token is read with `gh auth token` and put only in the environment of the agent, git and
  gh. The HTTP client builds every request body from fixed fields, with no field for a GitHub token, and
  scrubs it from every request (paths, queries, bodies, the agent's chat lines). A test runs full fake jobs
  against the real server and asserts it never appears in any request.
- Agents run unattended with their permission prompts off, on your machine, as you. Each job still uses a
  temporary clone, a private `TMPDIR` and cleanup after the job. On top of that, a **file sandbox** wraps
  everything the job starts: `setup`, `services`, the agent and `cleanup`. Linux uses `bwrap` (bubblewrap).
  macOS uses `sandbox-exec` with a profile trun writes for the job. Network stays open: agents and package
  installs need it.
- **What the sandbox protects.** The job may read most of the disk, but not `~/.ssh`, `~/.aws`, `~/.azure`,
  `~/.config/gcloud`, `~/.kube`, `~/.gnupg`, `~/.netrc`, `~/.npmrc`, `~/.pypirc`, `~/.docker/config.json`,
  `~/.trun/credentials`, `~/.trun/config.toml`, other jobs' workspaces, keychain files (`~/Library/Keychains`),
  browser profiles (Chrome, Firefox, Safari, Edge, Brave), password-manager folders, or shell history files.
  `sandbox_deny = ["…"]` in `config.toml` adds paths. Writes are allowed only in the job's workspace, its
  `TMPDIR`, the repository's mirror, the agent's own state folders (`~/.claude`, `~/.grok`, `~/.codex`; Grok Build may write its state but not `~/.grok/bin` or `~/.grok/downloads`) and
  package caches (`~/.npm`, `~/.cache`, `~/Library/Caches`). `sandbox_write = ["…"]` adds paths, except
  trun's install folder, `~/.trun/config.toml`, `~/.trun/updates.log`, the pipx folders and the shell start
  files (`~/.zshrc`, `~/.bashrc`, `~/.profile`, `~/.zprofile`), which a job cannot write.
  On macOS the Keychain files stay unreadable to the job. `/usr/bin/security` may still use the Keychain, so
  Claude Code and Grok Build can sign in with the login already stored there.
- **What it does not protect.** When the App may write, the short-lived token is in `<workspace>/gh/hosts.yml`.
  When the App may only read, the person's GitHub token is in the job's environment, because the agent pushes
  and opens pull requests as that account. The agent can still read any file that is not on the deny list,
  including source in the clone. Docker started by a job talks to the Docker daemon, which runs **outside**
  the sandbox: a container is not confined by this profile. Only join projects you trust.
- A job does not inherit your whole environment. Setup commands, services, git, gh and the agent get a short
  allowlist: `PATH`, `HOME`, `USER`, `LOGNAME`, `SHELL`, `LANG`, `LC_*`, `TERM`, `TZ`, the workspace `TMPDIR`,
  proxy settings (`HTTP_PROXY`, `HTTPS_PROXY`, `NO_PROXY`, both cases), `SSL_CERT_FILE`, `SSL_CERT_DIR`,
  `NODE_EXTRA_CA_CERTS`, `XDG_*`, `DOCKER_HOST`, plus what trun sets itself (`GH_TOKEN` or `GH_CONFIG_DIR`
  and the git credential helper, `GIT_AUTHOR_*` and `GIT_COMMITTER_*`, `TRUN_RUN_ID`, `TRUN_WORKSPACE`, `TRUN_HOME`, `GH_PROMPT_DISABLED`,
  `GIT_TERMINAL_PROMPT`). Cloud keys, database URLs and other tokens stay out. `TRUN_TOKEN` is never passed
  into a job.
- The chosen agent's sign-in variables go only to that agent, not to setup: Claude `ANTHROPIC_API_KEY` and
  `CLAUDE_*`, Grok Build `XAI_API_KEY`, `GROK_CODE_XAI_API_KEY` and `GROK_*`, Codex `OPENAI_API_KEY` and `CODEX_*`.
  For Claude, trun sets `CLAUDE_CODE_TMPDIR` to the workspace's `tmp/`, in place of your own value: Claude's Bash
  tool does not use `TMPDIR`, and the sandbox blocks its default folder, `/tmp/claude-<uid>`.
- `env_keep = ["NAME", "PREFIX_*"]` in `config.toml` adds more names or prefixes. `trun config-show` lists it.
  At start, `trun work` prints how many variables were held back and how to keep one.
- `sandbox = "auto"` (default) uses the sandbox when the tool is there. `trun work` (unattended) refuses to
  start without a working sandbox, and says how to install the tool, or how to accept the risk:
  `sandbox = "off"` set by hand. `"required"` refuses to work without it. `"off"` is unsandboxed: each
  `trun work` start prints a warning that a job can then change the installed trun, `~/.trun/config.toml`
  (server address, `auto_update`, `trusted_builds`), `~/.trun/updates.log`, the pipx folders and the shell
  start files. `trun work` prints one line at start: `Sandbox: on (bwrap)`, `Sandbox: on (sandbox-exec)`,
  or why it is off. At start it also checks that those files are not writable by a job in a way the sandbox
  does not cover, and says so if they are. When a job fails because the sandbox blocked a path, the release
  reason names the path and how to allow it (`sandbox_write` or `sandbox_deny`).
- A project's `setup`, `services` and `cleanup` commands run on your machine as you, inside the sandbox.
  Before they run the first time, trun shows them and asks. The answer is kept in `~/.trun/approved.json` as a
  hash of `requires`, `setup`, `services.up`, `services.down` and `cleanup`, per server and project.
  Whitespace-only or key-order changes of `ticket-runner.yml` do not change the hash. When the commands
  change, trun asks again and shows what changed. A project with no commands needs no approval.
- `trun work` does not wait on that question: if the commands are not approved it gives the job back ("the
  project's commands changed and are not approved on this machine"), skips the project and prints
  `trun approve <project>`. The first `trun work` for a project, with a terminal attached, asks right there
  instead of releasing. `trun approve <project>` prints the commands (and the difference from the approved ones)
  and asks; `--yes` is for a service setup. `trun approve --list` shows what is approved.

## Tests

No GitHub Actions needed. The end-to-end test imports the backend, so run the tests from the backend's venv with
the CLI installed in it:

```sh
cd backend && .venv/bin/pip install -e ../cli && cd ../cli
../backend/.venv/bin/python -m pytest -q
```

Without the backend (a venv of the CLI alone, `pip install -e './cli[dev]'`), the end-to-end test is skipped.
Nothing in the tests uses the network: the server runs in-process, GitHub is a fake, the remote is a bare git
repository (`TRUN_GIT_URL_TEMPLATE=file:///…/{owner}/{name}.git`), and `gh` and the agents are fake scripts.
