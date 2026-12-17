# Review ${key}: ${summary}

You are reviewing a pull request of **${project}** (GitHub `${repo}`) that another agent opened. CI on it is green.

Pull request: ${pr_urls}

## What it had to do

${description}
${blocks}
## Project skills

${skills}

${design}
## How to review

1. In a fresh clone at `<clone>`, check out the pull request: `gh pr checkout ${pr_number}`.
2. Read the diff (`gh pr diff ${pr_number}`) against the ticket above: every acceptance criterion and requirement, the scope, and the project skills' rules.
3. Run the tests: `${test_cmd}`.
4. Post your review with `gh`:
${review_commands}
   Comments must be specific: the file, the line, what is wrong and what to do.
5. If you approved, CI is green and the pull request is mergeable, merge it: `gh pr merge ${pr_number} --${merge_method}`.
   If it cannot be merged yet, do not wait for it: report it approved. A merge job merges it later, as long as no new commit lands.
6. Report:
${report_commands}

Do not push commits to the pull request; the author's agent fixes what you ask for. Never print a token.
If you cannot review it (the tests cannot run here, the ticket is unclear), report `trun report need-help --note "<why>"`.
