"""Ports of the tests/run.php "cypress: ..." tests that cover src/cypress.php.

"cypress: a project stores an outside Cypress directory ..." is in test_projects.py.
"""

from __future__ import annotations

import shlex
import sys

import pytest

from ticket_runner.services.cypress import cypress_report_problems, cypress_run_evidence, cypress_skip_evidence
from ticket_runner.services.evidence import capture_command, finish_evidence
from ticket_runner.services.tickets import parse_report_args

PY = shlex.quote(sys.executable)


def test_cypress_report_arguments_are_checked_against_the_project():
    pr = "https://github.com/o/app-cypress/pull/3"
    assert cypress_report_problems("", "", "", "") == [], "no cypress project should need nothing"
    assert len(cypress_report_problems("", "npx cypress run", "", pr)) == 1, "cypress args accepted without a cypress directory"
    assert len(cypress_report_problems("/cy", "", "", "")) == 1, "missing cypress outcome accepted"
    assert len(cypress_report_problems("/cy", "npx cypress run", "no ui here at all", "")) == 1, "both cmd and skip accepted"
    assert len(cypress_report_problems("/cy", "npx cypress run", "", "")) == 1, "cmd without cypress pr accepted"
    assert len(cypress_report_problems("/cy", "echo ok", "", pr)) == 1, "fake command accepted"
    assert len(cypress_report_problems("/cy", "npx cypress run", "", "https://gitlab.com/x/y/-/merge_requests/1")) == 1, "unknown host pr accepted"
    assert cypress_report_problems("/cy", "npx cypress run", "", "https://bitbucket.org/x/y/pull-requests/1") == [], "bitbucket cypress pr rejected"
    assert len(cypress_report_problems("/cy", "", "no", "")) == 1, "reason too short accepted"
    assert len(cypress_report_problems("/cy", "", "Only changes an email template.", pr)) == 1, "skip with a pr accepted"
    assert cypress_report_problems("/cy", "", "Only changes an email template.", "") == [], "valid skip rejected"
    assert cypress_report_problems("/cy", "npx cypress run", "", pr, lambda u: {"state": "OPEN"}) == [], "valid run rejected"
    assert len(cypress_report_problems("/cy", "npx cypress run", "", pr, lambda u: {"state": "CLOSED"})) == 1, "closed pr accepted"
    assert len(cypress_report_problems("/cy", "npx cypress run", "", pr, lambda u: None)) == 1, "unknown pr accepted"
    args = parse_report_args(["report.php", "--key", "C-1", "--status", "done", "--pr", "https://github.com/o/app/pull/1",
                              "--test-cmd", "php tests/run.php", "--cypress-cmd", "npx cypress run", "--cypress-pr", pr])
    assert args["cypress_cmd"] == "npx cypress run" and args["cypress_pr"] == pr and args["cypress_skip"] == "", "cypress args not parsed"


def test_cypress_a_passing_run_and_a_skip_are_stored_in_the_evidence_a_failing_run_is_not_done(tmp_path):
    directory = str(tmp_path / "cy-run")
    (tmp_path / "cy-run").mkdir(mode=0o700)
    ok_cmd = PY + ' -c "print(3)"'
    ok = finish_evidence(ok_cmd, capture_command(directory, ok_cmd, 30))
    text = cypress_run_evidence(directory, ok)
    assert text.startswith("Cypress (" + directory + ")") and "Result: exit 0" in text, "run evidence wrong"
    bad_cmd = PY + ' -c "raise SystemExit(2)"'
    with pytest.raises(RuntimeError) as e:
        finish_evidence(bad_cmd, capture_command(directory, bad_cmd, 30))
    assert str(e.value).startswith("Tests failed."), "unexpected failure: " + str(e.value)
    assert cypress_skip_evidence(" Only an email. ") == "Cypress: skipped\nReason: Only an email.", "skip evidence wrong"
