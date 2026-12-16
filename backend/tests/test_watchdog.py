"""Ports of the tests/run.php tests that cover src/watchdog.php."""

import os
import subprocess
import time
from datetime import datetime, timezone

from ticket_runner.services.watchdog import (
    agent_check,
    agent_cpu_quiet_seconds,
    agent_log_excerpt,
    agent_quiet_seconds_from,
    agent_session_id,
    cursor_chat_quiet_seconds,
    parse_cpu_time,
    pid_alive,
    pid_matches,
    process_tree,
    process_tree_cpu_seconds,
    stop_process,
    stuck_reason,
)


def _gmdate(ts: int) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


def test_watchdog_flags_a_dead_process_and_an_overrun_leaves_healthy_ones(tmp_path):
    # Ported: stuck_reason, agent_check, agent_log_excerpt. runner_recovery_action and runner_fault_note
    # are in test_runner.py.
    now = int(time.time())
    fresh = {"updated_at": _gmdate(now - 30)}
    old = {"updated_at": _gmdate(now - 600)}
    long = {"updated_at": _gmdate(now - 100 * 60)}
    assert stuck_reason(fresh, False, now, 90) is None, "fresh claim should get grace"
    assert stuck_reason(old, False, now, 90) is not None, "dead process should be stuck"
    assert stuck_reason(old, True, now, 90) is None, "running process within limit is fine"
    assert stuck_reason(long, True, now, 90) is not None, "overrun should be stuck"
    assert agent_check(False, 30, None, 45) == "ok", "a fresh dead agent was flagged"
    assert agent_check(False, 600, None, 45) == "dead", "a dead agent was left running"
    assert agent_check(True, 600, 10, 45) == "ok", "a live agent with a fresh log was called stuck"
    assert agent_check(True, 600, 300, 45) == "quiet", "a live agent with a stale log was left alone"
    assert agent_check(True, 100 * 60, 10, 45) == "overrun", "a long run was not stopped"
    log = tmp_path / "ticket-runner-agent-log.txt"
    log.write_text("line one\nError: the build failed\n")
    assert "Error: the build failed" in agent_log_excerpt(str(log)), "log excerpt missing"


def test_pid_check_rejects_a_dead_pid_and_a_pid_that_is_not_the_agent():
    assert not pid_matches(999999, "agent"), "dead pid"
    # macOS framework builds run as "..../MacOS/Python", so match the case-free part.
    assert pid_matches(os.getpid(), "ython"), "own process matches python"
    assert not pid_matches(os.getpid(), "definitely-not-this"), "wrong command rejected"


def test_stopping_a_process_stops_everything_it_started():
    out = subprocess.run(
        "sh -c 'sh -c \"sleep 61 & sleep 62 & wait\" & wait' > /dev/null 2>&1 & echo $!",
        shell=True, capture_output=True, text=True,
    ).stdout
    root = int(out.strip())
    deadline = time.time() + 3
    tree: list[int] = []
    while time.time() < deadline and len(tree) < 4:
        time.sleep(0.05)
        tree = process_tree(root)
    assert len(tree) >= 4, "the process tree did not start: " + " ".join(map(str, tree))
    stop_process(root)
    left = [p for p in tree if pid_alive(p)]
    assert left == [], "still running after stop: " + " ".join(map(str, left))


def test_the_checker_counts_a_changing_cursor_chat_as_activity(tmp_path):
    root = tmp_path / "tr-chats"
    session = "c295b93a-52e5-4e1f-ab07-2bc179bec070"
    (root / "abc123" / session).mkdir(parents=True)
    log = root / "agent.log"
    log.write_text('{"type":"thinking","session_id":"old-session-0001"}' + "\n" + '{"type":"tool_call","session_id":"' + session + '"}' + "\n")
    assert agent_session_id(str(log)) == session, "last session id"
    now = int(time.time())
    store = root / "abc123" / session / "store.db"
    store.touch()
    os.utime(store, (now - 20, now - 20))
    os.utime(root / "abc123" / session, (now - 900, now - 900))
    assert cursor_chat_quiet_seconds(session, now, str(root)) == 20, "chat quiet seconds"
    assert cursor_chat_quiet_seconds("missing-session-1", now, str(root)) is None, "missing chat"
    assert agent_quiet_seconds_from(900, 20) == 20, "chat activity ignored"
    assert agent_quiet_seconds_from(None, 20) == 20 and agent_quiet_seconds_from(900, None) == 900, "nulls"
    assert agent_check(True, 1000, agent_quiet_seconds_from(900, 20), 45) == "ok", "live chat sent back"
    assert agent_check(True, 1000, agent_quiet_seconds_from(900, 600), 45) == "quiet", "quiet chat kept"


def test_a_busy_cpu_counts_as_agent_activity(tmp_path):
    # Ported: the watchdog parts. return_quiet_ticket belongs to tickets.py.
    assert abs(parse_cpu_time("0:03.15") - 3.15) < 0.001, "m:ss"
    assert abs(parse_cpu_time("1:02:03.50") - 3723.5) < 0.001, "h:mm:ss"
    assert abs(parse_cpu_time("1-00:00:01.00") - 86401.0) < 0.001, "days"
    state = str(tmp_path / "tr-cpu.cpu")
    assert agent_cpu_quiet_seconds(state, 50, 10.0, 1000) is None, "first sample claimed work"
    assert agent_cpu_quiet_seconds(state, 50, 11.0, 1060) is None, "idle agent claimed work"
    assert agent_cpu_quiet_seconds(state, 50, 70.0, 1120) == 0, "busy tests not seen"
    assert agent_cpu_quiet_seconds(state, 50, 71.0, 1420) == 300, "quiet time since work"
    assert agent_cpu_quiet_seconds(state, 77, 2.0, 1480) is None, "a new agent kept the old sample"
    assert agent_cpu_quiet_seconds(state, 50, None, 1500) is None, "unreadable cpu"
    assert process_tree_cpu_seconds(os.getpid()) is not None, "own cpu not read"
