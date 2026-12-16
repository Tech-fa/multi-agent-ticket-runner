"""tests/run.php tests whose subject is src/evidence.php. PHP_BINARY becomes this Python interpreter."""

from __future__ import annotations

import shlex
import sys
import tempfile

from ticket_runner.services.evidence import capture_command, finish_evidence
from ticket_runner.services.evidence import test_command_problems as command_problems

PY = shlex.quote(sys.executable)


def test_no_op_test_commands_are_rejected_and_a_real_command_is_captured():
    for command in ("true", "echo ok", "exit 0", ""):
        assert command_problems(command) != [], "accepted " + command
    assert command_problems("php tests/run.php") == [], "real command rejected"
    root = tempfile.gettempdir()
    ran = capture_command(root, PY + " -c " + shlex.quote('import sys; sys.stdout.write("ok\\n"); sys.stderr.write("warn\\n")'), 10)
    assert ran["code"] == 0, "exit " + str(ran["code"])
    assert "ok" in ran["stdout"], "stdout missing"
    assert "warn" in ran["stderr"], "stderr missing"
    text = finish_evidence(PY + " -c pass", ran)
    assert "Result: exit 0" in text and "Output:" in text and "ok" in text, "evidence text incomplete"
    failed_run = capture_command(root, PY + " -c " + shlex.quote("raise SystemExit(2)"), 10)
    assert failed_run["code"] == 2, "failing exit was " + str(failed_run["code"])
    threw = False
    try:
        finish_evidence("php tests/run.php", failed_run)
    except RuntimeError as e:
        threw = "Result: exit 2" in str(e)
    assert threw, "failing capture was accepted"


def test_a_test_command_that_runs_too_long_is_stopped():
    threw = False
    try:
        capture_command(tempfile.gettempdir(), PY + " -c " + shlex.quote("import time; time.sleep(5)"), 1)
    except RuntimeError as e:
        threw = "timed out" in str(e)
    assert threw, "timeout was not reported"
