"""The agent's report command. Port of bin/report.php.

    report --key KEY --status done --pr URL --test-cmd COMMAND [--cypress-cmd COMMAND --cypress-pr URL | --cypress-skip REASON]
    report --key KEY --status need_help --note TEXT

report_main(argv) runs the same checks, in the same order, as the PHP script and returns its exit code.
argv[0] is the program name, as in PHP's $argv.
"""

from __future__ import annotations

import os
import sys

from .config import boot, env_value
from .db import open_database
from .coerce import to_int, to_str, trim
from .services.agent import apply_finished_ticket, record_apply_failure, ticket_checkout
from .services.cypress import cypress_report_problems, cypress_run_evidence, cypress_skip_evidence
from .services.evidence import capture_command, evidence_text, finish_evidence, test_command_problems
from .services.forge import forge_merge_pr, forge_pr_lookup, forge_redact
from .services.projects import list_project_documents, project_auto_approve, project_by_id
from .services.prverify import (
    browser_check_problems,
    case_clash_problems,
    changes_need_browser_check,
    conflict_marker_problems,
    declared_app_start_command,
    declared_browser_check_paths,
    declared_build_commands,
    declared_pr_sections,
    declared_section_problems,
    github_pr_url_problems,
    latest_run_log,
    pull_request_bodies,
    pull_request_problems,
    tracked_paths,
)
from .services.tickets import load_ticket, parse_report_args, report_ticket
from .services.workitems import (
    branch_changed_files,
    project_skill_path,
    project_skill_problems,
    ticket_acceptance_ids,
    ticket_requirement_ids,
)


def _skill_bodies(db, project: dict) -> list[str]:
    return [to_str(doc["body"]) for doc in list_project_documents(db, to_int(project["id"]), "skill")]


def report_main(argv: list[str]) -> int:
    try:
        boot()
        args = parse_report_args(argv)
        db = open_database()
        skip_verify = os.environ.get("SKIP_PR_VERIFY", "") == "1"
        if args["status"] == "done":
            from .services.runner import ticket_agent_file

            command_problems = test_command_problems(args["test_cmd"])
            if command_problems:
                raise ValueError(command_problems[0])
            ticket = load_ticket(db, args["key"])
            project_id = to_int(ticket.get("project_id") or 0)
            project = project_by_id(db, project_id) if project_id > 0 else None
            if isinstance(project, dict) and to_str(project["directory"]) != "":
                repo = to_str(project["directory"])
                base = to_str(project["base_branch"])
                skill_path = to_str(project["checkout_skill"])
            else:
                repo = env_value("REPO_PATH")
                base = env_value("BASE_BRANCH", "main")
                skill_path = project_skill_path()
            repo_run = ticket_checkout(repo, args["key"])
            # Cypress arguments are checked before any test runs, so a missing one fails fast.
            cypress_dir = to_str(project.get("cypress_directory") or "") if isinstance(project, dict) else ""
            cypress_run = "" if cypress_dir == "" else ticket_checkout(cypress_dir, args["key"])
            cypress_problems = cypress_report_problems(
                cypress_dir,
                args["cypress_cmd"],
                args["cypress_skip"],
                args["cypress_pr"],
                None if skip_verify else (lambda url: forge_pr_lookup(url, [cypress_run])),
            )
            if cypress_problems:
                raise ValueError("Not reported. " + " ".join(cypress_problems))
            acceptance_ids = ticket_acceptance_ids(ticket)
            if skip_verify:
                problems = github_pr_url_problems(args["pr"])
            else:
                problems = pull_request_problems(
                    args["pr"],
                    args["test_cmd"],
                    lambda url: forge_pr_lookup(url, [repo_run]),
                    acceptance_ids,
                    ticket_requirement_ids(ticket),
                )
            if not problems and isinstance(project, dict) and not skip_verify:
                # Sections a project skill declares, such as fourss's ## Agent helper.
                declared = declared_pr_sections(_skill_bodies(db, project))
                if declared:
                    problems = declared_section_problems(
                        declared,
                        pull_request_bodies(args["pr"], lambda url: forge_pr_lookup(url, [repo_run])),
                    )
            if not problems:
                problems = case_clash_problems(tracked_paths(repo_run) or [])
            if not problems:
                problems = conflict_marker_problems(repo_run)
            if not problems and skill_path != "":
                problems = project_skill_problems(branch_changed_files(repo_run, base), skill_path)
            if not problems and isinstance(project, dict):
                # A project skill can require proof, from the agent's own log, that it tested its change in Chrome.
                skill_bodies = _skill_bodies(db, project)
                browser_paths = declared_browser_check_paths(skill_bodies)
                if browser_paths:
                    changed = branch_changed_files(repo_run, base)
                    if changed is None or changes_need_browser_check(changed, browser_paths):
                        log_path = ticket_agent_file(args["key"], "log")
                        raw = ""
                        if os.path.isfile(log_path):
                            with open(log_path, encoding="utf-8", errors="replace", newline="") as fh:
                                raw = fh.read()
                        problems = browser_check_problems(latest_run_log(raw), declared_app_start_command(skill_bodies))
                        if problems:
                            raise ValueError("Not reported. " + " ".join(problems))
            if problems:
                raise ValueError("Not reported. " + " ".join(problems) + " Fix the pull request, or report need_help.")
            timeout = to_int(env_value("TEST_TIMEOUT_SECONDS", "600"))
            if timeout < 1:
                raise ValueError("TEST_TIMEOUT_SECONDS must be at least 1.")
            # Long test and build runs keep the agent log fresh, so the checker does not stop a working agent.
            agent_log = ticket_agent_file(args["key"], "log")

            def tick() -> None:
                if os.path.isfile(agent_log):
                    try:
                        os.utime(agent_log, None)
                    except OSError:
                        pass

            captured = capture_command(repo_run, args["test_cmd"], timeout, tick)
            evidence = finish_evidence(args["test_cmd"], captured)
            # Build commands a project skill declares, such as fourss's backend and dashboard builds.
            build_commands = declared_build_commands(_skill_bodies(db, project)) if isinstance(project, dict) else []
            for build_command in build_commands:
                built = capture_command(repo_run, build_command, timeout, tick)
                build_text = evidence_text(build_command, to_int(built["code"]), to_str(built["stdout"]), to_str(built["stderr"]))
                if to_int(built["code"]) != 0:
                    raise RuntimeError("Not reported. The build failed. Fix it, push, and report again.\n" + build_text)
                evidence += "\n\nBuild check:\n" + build_text
            pr_urls = list(args["pr"])
            if cypress_dir != "" and trim(args["cypress_cmd"]) != "":
                # Runs in the Cypress checkout. A failing run raises, and the ticket stays in progress.
                cypress_captured = capture_command(cypress_run, args["cypress_cmd"], timeout)
                evidence += "\n\n" + cypress_run_evidence(cypress_dir, finish_evidence(args["cypress_cmd"], cypress_captured))
                pr_urls.append(trim(args["cypress_pr"]))
            elif cypress_dir != "":
                evidence += "\n\n" + cypress_skip_evidence(args["cypress_skip"])
            auto = isinstance(project, dict) and project_auto_approve(project)
            if auto:
                dirs = [d for d in (repo_run, cypress_run) if d != ""]
                try:
                    for url in pr_urls:
                        forge_merge_pr(to_str(url), dirs)
                except Exception as e:  # noqa: BLE001 - PHP catches Throwable
                    raise RuntimeError("Not reported. " + forge_redact(str(e))) from e
            report_ticket(db, args["key"], "done", pr_urls, "", evidence, auto)
            if auto:
                try:
                    apply_finished_ticket(db, ticket)
                except Exception as e:  # noqa: BLE001
                    record_apply_failure(db, args["key"], str(e))
        else:
            report_ticket(db, args["key"], args["status"], args["pr"], args["note"])
            auto = False
        stored = ("done" if auto else "in_review") if args["status"] == "done" else args["status"]
        sys.stdout.write(args["key"] + " " + stored + "\n")
        sys.stdout.flush()
    except Exception as e:  # noqa: BLE001 - PHP catches Throwable
        sys.stderr.write(str(e) + "\n")
        sys.stderr.flush()
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(report_main(sys.argv))
