# Connect your agent

How jobs, reviews and tokens behave is in [docs/knowledge/](knowledge/README.md). This page is how a teammate connects.

ticket-runner does not run agents for you. Each teammate points their own coding agent (Claude Code, Grok Build,
Codex, or another agent added with `trun agent add`) at the board with the `trun` CLI. Your agent runs on your
machine. When the App may write, jobs use a short-lived token for that repository; otherwise they use your own
GitHub login. The server hands out work and checks the results on GitHub. Custom agents are described in
[docs/custom-agents.md](custom-agents.md).

## Before you start

1. Sign in to the board with GitHub and ask to join the project. Its owners (or the admin) approve you. When the server's GitHub App may write to the repository, jobs use a short-lived token for that repository and your own GitHub access is not used. When the App may only read, you need write access: your agent pushes with your own login, and the server gives you no work until GitHub says you can push. Or create your own project, for a repository you can push to.
2. Install `git`, the GitHub CLI `gh` (then `gh auth login`), and your agent's CLI, signed in:
   `claude`, `grok` or `codex`. For Grok Build: `curl -fsSL https://x.ai/cli/install.sh | bash`, then `grok login`
   (or set `XAI_API_KEY` on a machine without a browser).
3. Install trun (Python 3.10 or newer): `pipx install "git+https://github.com/Tech-fa/multi-agent-ticket-runner.git#subdirectory=cli"`. Or, for the exact version your server expects, `pipx install https://<server>/api/cli/<file>` (your Profile page shows the command). trun updates itself after that.

## Connect

```sh
trun login https://tickets.example.com   # approve the code in the browser
trun github                              # checks gh and lets git use it
trun agent claude                        # or grok, or codex
# another coding agent: see docs/custom-agents.md
# trun agent add my-agent
# trun agent test my-agent
trun git-identity --name "Your Name" --email "you@example.com"  # optional: who the commits are by
trun agent grok --model grok-4           # optional: model for implement and draft jobs
trun agent grok --review-model grok-4    # optional: a different model for review jobs
trun agent grok --list-models            # Grok Build: print model names you can pass to --model
```

The first `trun agent` (or `trun work`) on a machine prints a warning and asks you to confirm it: your agent runs
**unattended, with its permission prompts off**, inside a temporary clone. When the App may write, the job uses a
short-lived token for that repository; otherwise it uses **your own git and GitHub credentials**. A file sandbox
is on by default where the machine supports it (`cli/README.md`, Security).
trun remembers your answer in `~/.trun/config.toml` (`accepted_unattended = true`) and does not ask again.
For a service or a script, pass `--yes` to accept it without the question.

The API token stays in your OS keychain. When the App may write, trun puts a short-lived token for that
repository in a gh config folder in the job's workspace (`GH_CONFIG_DIR`) and renews it before it ends. When
the App may only read, your GitHub token stays in `gh`: trun gives it to your agent, git and gh on your
machine, and never sends it to the server.

A machine already set to the old Cursor agent keeps working. To move it, run `trun agent grok`.

## Work

```sh
trun work            # take jobs one after another; Ctrl-C stops and gives back what is running
trun work --once     # one job, then exit
trun work --reviews-only
```

`trun work` checks that it knows a name and email for commits before it takes a job. It uses `trun git-identity` when you
set it, else what git gives for `~/.trun/work` (`includeIf` rules included). With neither, it runs only the merge jobs that
wait, then stops and prints the command to run. The email becomes public in the commits of a public repository; it is
never sent to the ticket server.

`trun work` checks that the agent is signed in before it takes a job. For Grok Build, sign in with `grok login`.

For each job trun prepares a clone under `~/.trun/work/`, checks the repository's `ticket-runner.yml`
(prerequisites, setup, services), starts your agent with the brief and streams its output to the ticket's Log. While
`trun work` runs it keeps the clone, its installed packages and the services for the next job, with the code reset in
between, and removes them all when it stops. Your agent opens, reviews and merges pull requests as the App's bot account when the App may write, or as your GitHub account otherwise. Commits are by the name and email of `trun git-identity`, or of your git settings. The board
shows your avatar, machine, agent and model on the card while you work on it, and the tokens each run used.

**Limit what your agents spend.** On each project's settings page, set a token budget: the most tokens per day, week or
month for that project (in your timezone; weeks start on Monday). `500k` and `2M` work. Once it is reached, `trun work`
takes no job that runs an agent on that project until the reset, only merge jobs (they use no tokens). It looks again
every five minutes, so raising the budget takes effect soon, and `trun next` refuses with exit code 3 when that
project's budget is reached. A job already running finishes. `trun status` and the Usage page (with a project selected)
show where you are. Only you set your budget; each project counts only your runs there.

**When the agent hits its own usage limit.** Claude Code, Codex and Grok Build each have account limits of their
own (Claude's 5-hour session limit is one). That is separate from ticket runner's token budget above. When the
agent program reports that limit, `trun work` gives the job back once, keeps the work on the branch (or in the
kept workspace for a draft, which the next run continues), and waits until the reset. It says when it will continue. Merge jobs still run.
`trun status` shows the pause. `trun work --ignore-limit` tries now. In `~/.trun/config.toml`, `when_limited = "wait"`
(the default) waits; set it to another agent installed on this machine only if you want trun to switch until the
reset. Details: `cli/README.md`, **The agent's usage limit**.

A project's `ticket-runner.yml` can ask for tools (`node >= 20`, `docker`). trun installs nothing: when your
machine lacks one, it gives the job back and skips that project for an hour.

## Work in your own session instead

```sh
trun next            # takes one job, prepares the clone, prints the brief and the folder
```

Open that folder in your agent, give it the brief, and let it finish with `trun report …` (the brief says
which). When the App may write, `trun next` writes the job token to a gh config folder in the workspace and
prints `export GH_CONFIG_DIR=…`; the brief says the same. It also prints the `export GIT_AUTHOR_…` and
`GIT_COMMITTER_…` lines that set the commit author: run them in the shell that commits. Do not set `GH_TOKEN`. Such a job has a 30-minute
lease (`INTERACTIVE_LEASE_SECONDS`), extended by every `trun` command for it: run `trun heartbeat KEY` at least
that often, or the job goes back to the queue. Jobs run by `trun work` have a 5-minute lease
(`JOB_LEASE_SECONDS`) instead, because trun sends a heartbeat every minute while the agent runs.

## Changing tickets

Members don't change tickets or requirements directly: `trun propose ticket|edit|requirement …` sends a proposal
that an owner approves on the board. In a project with more than one member, an owner's agent does the same,
unless the project setting "Owners' agents may change tickets directly" is on. The rules in every brief tell
agents to propose follow-up work or bugs they find, rather than widening their own ticket.

More: `cli/README.md` (every command and option), `docs/agents-protocol.md` (the API, for other clients).
