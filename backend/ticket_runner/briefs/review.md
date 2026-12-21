# Review ${key}: ${summary}

You are reviewing a pull request of **${project}** (GitHub `${repo}`) that another agent opened. CI on it is green.
You own the outcome: when you finish, the ticket does what it should and the pull request is merged. If something
is wrong, fix it yourself on this pull request. Do not send it back to the author.

Pull request: ${pr_urls}

## What it had to do

${description}
${blocks}
## Project skills

${skills}

${design}
## How to review

1. In a fresh clone at `<clone>`, check out the pull request: `gh pr checkout ${pr_number}`.
2. Judge it against the ticket above, not only the diff (`gh pr diff ${pr_number}`): does the change do what the
   ticket asks, every acceptance criterion and requirement, within its scope and the project skills' rules? Read
   the code around the change too: a criterion the diff never touches is still a criterion.
3. Run the tests: `${test_cmd}`.
4. Test it as a user. Tests passing is not enough: use what was built, by hand, the way a person would.
${user_test}
   - Go through every acceptance criterion, then the obvious edge cases (empty input, a wrong value, a second
     click, a reload). Note what you did and what you saw.
   - Stop what you started (servers, watchers) when you are done.
5. Fix what you found. For every problem (a criterion not met, a bug in the user test, a failing test, a broken
   skill rule):
   - Fix it in this clone, on the pull request's branch. Keep to the ticket's scope: unrelated bugs or follow-up
     work become proposals (`trun propose ticket --title "..." --body-file <file> --bug-of ${key}`), not fixes here.
   - Run the tests and repeat the user test for what you changed.
   - Commit (`git commit -m "${key}: review fix: <what>"`) and push to the same pull request: `git push`. Never
     force-push, never open a second pull request.
   - Wait for CI on your commit: `gh pr checks ${pr_number} --watch`. If it fails, fix it the same way.
6. When the ticket does what it should and CI is green, post your review with `gh`:
${review_commands}
   The body says what you checked, the user test (what you did and saw), and each fix you pushed.
7. Merge it: `gh pr merge ${pr_number} --${merge_method}`.
   If it cannot be merged yet (the branch is behind, CI still running), do not wait for it: report it approved.
   A merge job merges it later, as long as no new commit lands.
8. Report:
${report_commands}

Never print a token.
If the ticket's notes say an earlier review got stuck ("stuck, attempt N of M"), get past that first: check its
evidence yourself and try what it did not.

Report `trun report need-help --note "<why>"` only when you cannot finish it: the ticket itself is wrong or unclear,
a **Decision already made** cannot work, the fix would rewrite most of the change, or this machine cannot run the
project. The note is all the next person has to go on: say what blocks the review, what you checked and tried, the
exact error or failing output with its command, what would unblock it (the options and the one you would pick), and
what you already pushed to the pull request.
