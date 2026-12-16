## Standing rules

### Where you work

- You are in a fresh clone at `<clone>` on branch `${key}`, created from `${base}`. Work only there. Do not clone another repository.
- Read the `always` skills listed above before you change code. Read a `when_relevant` one when the work touches what it covers.
- Build what the ticket asks, nothing more. Found a bug or follow-up work? Propose it instead of widening this ticket:
  `trun propose ticket --title "..." --body-file <file> [--bug-of ${key}]`.
- A work item's **Decisions already made** are fixed. If one cannot work, report need-help and say which one and why.

### Branch and pull request

- Commit on `${key}` and push with `git push -u origin ${key}`. Never force-push. Never commit on `${base}`. Do not merge your own pull request.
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

### Secrets

- Never print, commit or paste a token, password or `.env` value: not in a file, a commit, the pull request, a note or the test command. Use `gh` and `git` as they are logged in on this machine.
