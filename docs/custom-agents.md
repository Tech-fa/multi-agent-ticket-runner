# Custom agents

trun can run a coding agent it does not ship an adapter for. You describe the program in your own
`config.toml`. The server, a ticket and a repository cannot set that command.

## What an agent must be able to do

The program must:

- take the job brief as a prompt
- work without asking questions (permission prompts off)
- edit files and run commands
- finish with a `trun report …` command, then exit

Jobs are reported through `trun`. trun does not need a special plugin.

## Steps

1. Install the agent's CLI and sign in to it, the way that vendor documents.
2. Add it: `trun agent add NAME` (questions, or options).
3. Check it: `trun agent test NAME`. This uses a few tokens. It does not take a ticket or contact GitHub.
4. Choose it: `trun agent NAME` ( `trun agent add` also chooses it).
5. Work: `trun work`.

`trun work` asks once to confirm unattended work, and again when the agent's command changes.

## Example from start to finish

This example uses a stand-in program so you can follow it without a vendor account. Replace it with your
agent's command when you are ready.

```sh
export TRUN_HOME="$(mktemp -d "${TMPDIR:-/tmp}/trun.XXXXXX")"
export STANDIN_STATE="${TMPDIR:-/tmp}/my-agent-standin"
mkdir -p "$TRUN_HOME/bin" "$STANDIN_STATE"
cat > "$TRUN_HOME/bin/my-agent" << 'EOF'
#!/usr/bin/env python3
import os, subprocess, sys
from pathlib import Path
args = sys.argv[1:]
if args == ["--version"]:
    print("my-agent 1.0"); raise SystemExit(0)
if args[:1] == ["status"]:
    print("signed in"); raise SystemExit(0)
prompt = args[-1]
for line in prompt.splitlines():
    if "Write the word ok into the file " in line:
        Path(line.split("Write the word ok into the file ", 1)[1].rstrip(".")).write_text("ok\n")
    if "writes ok into the file " in line:
        Path(line.split("writes ok into the file ", 1)[1].rstrip(".")).write_text("ok\n")
if "practice job" in prompt:
    subprocess.run(["trun", "report", "done", "--pr", "https://example.invalid/practice", "--test-cmd", "true"])
print("stand-in finished")
EOF
chmod +x "$TRUN_HOME/bin/my-agent"
export PATH="$TRUN_HOME/bin:$PATH"

trun agent add my-agent \
  --command my-agent --command '{prompt}' \
  --check my-agent --check status \
  --state "$STANDIN_STATE" \
  --output text \
  --yes

trun agent test my-agent --yes
trun agent my-agent --yes
```

Expected output of `trun agent add` includes `Saved custom agent my-agent`.
Expected output of `trun agent test my-agent --yes`:

```
This practice job uses a few tokens. It does not take a ticket or contact GitHub.
Sandbox: on (sandbox-exec)
ok  starts
ok  signed in
ok  edits a file
ok  runs a command
ok  reports back
ok  ends by itself
All checks passed.
```

On Linux the sandbox line is `Sandbox: on (bwrap)`. When the sandbox tool cannot start, `sandbox = "auto"`
prints why it is off. Then `trun work` runs jobs with that agent.
With `output = "text"`, `trun work` also prints that weekly token limits cannot count this agent.

## Config fields

These live only in `~/.trun/config.toml` (or `$TRUN_HOME/config.toml`), under `[agents.NAME]`.

| Field | Meaning | Required | Default | Example |
| --- | --- | --- | --- | --- |
| `command` | Argument list. trun runs it without a shell. Must include `{prompt}`. `{model}` is replaced when a model is set. When no model is set, an argument that is only `{model}` is dropped with the option before it. | yes | none | `["my-agent", "run", "--model", "{model}", "{prompt}"]` |
| `model` | Model for implement and draft jobs. | no | empty | `"some-model"` |
| `review_model` | Model for review jobs. Falls back to `model`. | no | empty | `"some-model"` |
| `check` | Sign-in check. Exit 0 means signed in. | no | none (sign-in unknown) | `["my-agent", "status"]` |
| `state` | Folders the sandbox lets the agent write. | no | none | `["~/.my-agent"]` |
| `pass_env` | Environment variable **names** to pass to the agent. Never values. | no | none | `["MY_AGENT_API_KEY"]` |
| `output` | `text`, or a JSON format trun already reads: `claude`, `grok`, `cursor`, `codex`. | no | `text` | `"text"` |

Names: lowercase letters, digits and dashes, at most 40 characters, not a built-in name (`claude`, `grok`, `codex`, `cursor`).
A config mistake names the field.

`state` refuses `/`, the home folder or a parent of it, trun's own folder, anything on the sandbox deny
list (SSH keys, cloud credentials, browser profiles, keychains) or containing it, and the folder holding
the agent's program. Links are followed.

Variable values are never printed, logged, stored in `config.toml` or uploaded.

## Finding the "run without asking" option

Read the agent's `--help` or its headless guide. Look for words such as print, yes, force, yolo,
auto-approve, bypass permissions, or skip approvals. Put that option in `command`.

That option means the agent can edit files and run commands without asking you. trun still wraps the
job in a file sandbox where the machine supports it, and still asks you to confirm unattended work.

## What is limited

- With `output = "text"`, the live log shows the lines as they come.
- Token usage is **unavailable**, never 0. Weekly token limits cannot count this agent.
- Browser testing is not found by itself. Set it by hand with `trun can browser` when the agent can
  drive a browser.

The sign-in check, the early-failure pause, time limits, the quiet limit, log scrubbing and the sandbox
apply as for built-in agents.

## Problems and fixes

| What you see | What to change |
| --- | --- |
| not signed in | Sign in with the agent's own command, or set the API key variable named in `pass_env`. Then `trun agent test`. |
| a blocked folder | Add that folder to `state` in `[agents.NAME]`, if it is allowed. Do not add `/`, your home folder, `~/.ssh` or trun's folder. |
| the agent waits for an answer | Add its run-without-asking option to `command`. |
| it ends without reporting | The brief tells the agent to finish with `trun report …`. The program must be able to run commands. Run `trun agent test` and read the `reports back` line. |

## Presets

`trun agent add` offers presets shipped inside this CLI. Each preset notes the version or documentation
it was checked against. A preset is never downloaded from the server or read from a repository.

## Contribute a preset

Open a pull request that adds an entry to `cli/trun_cli/presets.json`. Include only an agent whose
command you checked against the real program or its official documentation. Note the version and the
source in `verified`. Do not put secrets in the file.
