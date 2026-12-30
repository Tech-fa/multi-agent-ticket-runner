# Ticket ${key}: ${summary}

You are working one ticket of **${project}** (GitHub `${repo}`).

${security}
## The ticket

${description}
${blocks}
## Project skills

${skills}

${knowledge}

${design}
${codeowners}
${code_quality}
Before you report done, read your own diff once (`git diff ${base}...HEAD`) against these rules. For each new function,
class or component in it, be sure you searched for one that already exists.

${rules}

## Finish

When the pull request is open, its body is complete and the tests pass on your machine:

    trun report done --pr <pull request url> --test-cmd "${test_cmd}"

When you are stuck, with a full note (see "When you are stuck" below: blocked on, what you tried, evidence,
what would unblock it, where the work stands), the recommended steps, and the reply a person can send:

    trun report need-help --note "<the note>" --steps "<steps>" --reply "<reply>"

When only a person can do the next step, add `--needs-person`.

The server checks the pull request on GitHub before it accepts done: the branch is `${key}`, the sections are there, the files above changed. Stop after one of those commands. Do not take another ticket.
