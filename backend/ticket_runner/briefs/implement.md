# Ticket ${key}: ${summary}

You are working one ticket of **${project}** (GitHub `${repo}`).

## The ticket

${description}
${blocks}
## Project skills

${skills}

${design}
${rules}

## Finish

When the pull request is open, its body is complete and the tests pass on your machine:

    trun report done --pr <pull request url> --test-cmd "${test_cmd}"

When you are stuck, with the specific question (not a status word):

    trun report need-help --note "<what you need>"

The server checks the pull request on GitHub before it accepts done: the branch is `${key}`, the sections are there, the files above changed. Stop after one of those commands. Do not take another ticket.
