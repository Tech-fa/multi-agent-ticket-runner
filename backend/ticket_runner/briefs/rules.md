## Standing rules

### Where you work

- You are in a clean clone at `<clone>` on branch `${key}`, created from `${base}`. Work only there. Do not clone another repository.
- Packages an earlier job installed may still be there: install only what is missing or changed, one install at a time.
- Need a container (a database, a browser)? Use one that is already running for this job
  (`docker ps --filter label=trun.workspace=$TRUN_WORKSPACE`) before you start another. Start it with
  `--label trun.workspace=$TRUN_WORKSPACE`, so trun removes it after the job. Never touch other containers.
- Read the `always` skills listed above before you change code. Read a `when_relevant` one when the work touches what it covers.
- Build what the ticket asks, nothing more. Found a bug or follow-up work? Propose it instead of widening this ticket:
  `trun propose ticket --title "..." --body-file <file> [--bug-of ${key}]`.
- A work item's **Decisions already made** are fixed. If one cannot work, report need-help and say which one and why.

### Branch and pull request

- Commit on `${key}` and push with `git push -u origin ${key}`. Never force-push. Never commit on `${base}`. Do not merge your own pull request.
- The commit author is already set: trun gives git the name and email this machine's owner chose (`GIT_AUTHOR_*` and `GIT_COMMITTER_*`). Do not choose or change it: no `git config user.name` or `user.email`, no `--author`, no other value for those variables. If git says it has no name or email, report need-help with `--needs-person`; the step to give is `trun git-identity --name "…" --email "…"` on that machine.
- The job's GitHub token cannot change files under `.github/workflows/`. Changing the GitHub App's permissions does not help: job tokens never get permission to change workflow files. A ticket that must change CI is done by a person: report need-help with `--needs-person`. The step to give is that a person reviews the file and pushes it with their own GitHub login.
- Look for an open pull request first: `gh pr list --head ${key} --base ${base} --state open`. On a re-run there usually is one: push to it and update its body with `gh pr edit <url> --body-file <file>`.
- Otherwise open one: `gh pr create --base ${base} --head ${key} --title "${key}: <summary>" --body-file <file>`. Keep the body file out of the commit.
- The body needs these sections, each with content:
${sections}
${skill_rule}
### Tests

${test_rule}
- The command under `## Testing` and `--test-cmd` must be the same string, character for character. It must finish by itself.
- CI on the pull request is the proof. Report done only after the tests pass on your machine; a red CI sends the ticket back to you.

### Re-runs and review comments

- If the ticket shows an earlier note, conversation or review comments, it ran before. Continue the existing branch and pull request. Do not start over and do not open a second pull request.
- Review comments are why the ticket came back. Address every one on the same branch and pull request.
- A note saying "stuck, attempt N of M" means an earlier agent could not get past something. Getting past it is
  your first job: read its note, check its evidence yourself, and try what it did not (another approach, a missing
  setup step, a fix it judged out of reach). Only when you cannot either, report need-help, and say what you tried
  on top of the earlier attempts. After the last attempt the ticket waits for a person.

### When you are stuck

A need-help note is all the next person, or the next agent, has to go on, so make it complete. Write the full
note to a file and pass it with `--note "$(cat <file>)"`. Put the one recommended fix in `--steps` (or
`--steps-file`): one sentence on what is blocking, then numbered steps with commands that can be copied. Put
each command in its own fenced block, or on a line that starts with `$ `, so the board shows a copy button. Put
the text a person should write when moving the ticket back to to-do in `--reply`. Other options go in the full
note, not in the steps. When only a person can do the next step, pass `--needs-person` so the ticket waits
now instead of after more agent attempts.

The note has these parts, each one a short paragraph:

1. **Blocked on**: the one thing that stops you, in a sentence.
2. **What I tried**: each attempt and what happened.
3. **Evidence**: the exact error or failing output (the last relevant lines, not the whole log), with the command that produced it.
4. **What would unblock it**: the decision, access, or change you need. For a decision, list the options and the one you would pick.
5. **Where the work stands**: what is committed and pushed on `${key}`, the pull request URL if there is one, and what is left.

Never put a token or secret in the note, the steps, or the reply.

### Secrets

- Never print, commit or paste a token, password or `.env` value: not in a file, a commit, the pull request, a note or the test command. Use `gh` and `git` as they are logged in on this machine.
