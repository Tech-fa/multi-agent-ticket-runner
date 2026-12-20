"""Cypress step. Port of src/cypress.php.

A project can name a Cypress tests directory: a separate checkout, outside the project directory. When
it is set, every done report must either run the Cypress suite (the report command runs the command itself, in
that directory, and stores the output) together with the Cypress pull request, or say why the ticket
cannot be fully tested in a browser.
"""

from __future__ import annotations

from typing import Callable

from ..coerce import trim
from .evidence import test_command_problems, text_length
from .forge import forge_kind, forge_label
from .prverify import github_pr_url_problems


def cypress_report_problems(
    cypress_dir: str,
    command: str,
    skip: str,
    pr: str,
    lookup: Callable[[str], dict | None] | None = None,
) -> list[str]:
    """Check the Cypress arguments of a done report before anything runs.
    lookup takes a pull request URL and returns {'state': ...} or None. Pass None to skip the check on the git host."""
    command = trim(command)
    skip = trim(skip)
    pr = trim(pr)
    if cypress_dir == "":
        if command != "" or skip != "" or pr != "":
            return ["This project has no Cypress tests directory. Drop --cypress-cmd, --cypress-skip and --cypress-pr."]
        return []
    if command == "" and skip == "":
        return ['This project has Cypress tests. Report --cypress-cmd "<command>" with --cypress-pr <url>, or --cypress-skip "<why the ticket cannot be fully tested in a browser>".']
    if command != "" and skip != "":
        return ["Use --cypress-cmd or --cypress-skip, not both."]
    if skip != "":
        if pr != "":
            return ["--cypress-skip does not take a --cypress-pr."]
        if text_length(skip) < 10:
            return ["--cypress-skip needs the reason in a sentence."]
        return []
    problems = test_command_problems(command)
    if problems:
        return ["Cypress: " + p for p in problems]
    if pr == "":
        return ["--cypress-cmd needs --cypress-pr with the pull request of the Cypress specs."]
    url_problems = github_pr_url_problems([pr])
    if url_problems:
        return ["Cypress: " + p for p in url_problems]
    if lookup is not None:
        found = lookup(pr)
        if found is None:
            return ["Cypress: " + pr + " could not be read on " + forge_label(forge_kind(pr)) + "."]
        if (found.get("state") or "") == "CLOSED":
            return ["Cypress: " + pr + " is closed."]
    return []


def cypress_skip_evidence(reason: str) -> str:
    """The text added to the ticket's evidence for a skipped Cypress step."""
    return "Cypress: skipped\nReason: " + trim(reason)


def cypress_run_evidence(cypress_dir: str, run_evidence: str) -> str:
    """The text added to the ticket's evidence for a Cypress run (already finished with finish_evidence)."""
    return "Cypress (" + cypress_dir + ")\n" + run_evidence


def cypress_prompt_block(cypress_dir: str, key: str, pr_tool: str, report: str) -> str:
    """The prompt block for a project with a Cypress tests directory. Empty when there is none."""
    if cypress_dir == "":
        return ""
    return (
        f"\nCypress tests for this project live in {cypress_dir}, a separate checkout outside this one. They make sure a change meets its requirements and does not break what already works.\n"
        "If this ticket can be fully tested in a browser:\n"
        "1. Before you change application code, write Cypress specs from the ticket's requirements: the acceptance criteria above when there are any, otherwise the summary and description. One `it` per requirement, named after it: when the ticket lists requirement ids and criteria, start the name with them, like `FR-REG-04 / AC-1: ...`. Cover what must be refused as well as what must work.\n"
        "2. The specs test the requirements, not your implementation. Never copy an expected value, message or number from code you wrote into an assertion unless the ticket states it. If a requirement is unclear, report need_help with the question instead of guessing.\n"
        "3. Run the new specs before you change the application. They must fail for the new behaviour. A spec that already passes does not test the requirement; find out why before you continue.\n"
        "4. Implement until the new specs pass together with every existing spec. Do not weaken an assertion to make it pass.\n"
        f"5. In {cypress_dir}, commit the specs on branch {key}, push, and open a pull request with `{pr_tool}` run from that directory (it uses that checkout's own host and credentials). Its body lists each requirement and the `it` that covers it.\n"
        f'6. Report with `--cypress-cmd "<command>" --cypress-pr <cypress pull request url>`. The report command runs that command itself in {cypress_dir} and stores the output. The command must start anything the specs need, such as the application server, and stop it again. A non-zero exit is not done.\n'
        'If the ticket cannot be fully tested in a browser (for example no visible change, email or file contents, background jobs, a data fix with no visible effect), report with `--cypress-skip "<why, in one sentence>"` instead.\n'
    )
