<?php

declare(strict_types=1);

if (PHP_SAPI !== 'cli') {
    http_response_code(404);
    exit(1);
}

require dirname(__DIR__) . '/src/bootstrap.php';

try {
    boot();
    $args = parse_report_args($argv);
    $db = open_database();
    if ($args['status'] === 'done') {
        $commandProblems = test_command_problems($args['test_cmd']);
        if ($commandProblems !== []) {
            throw new InvalidArgumentException($commandProblems[0]);
        }
        $ticket = load_ticket($db, $args['key']);
        $projectId = (int) ($ticket['project_id'] ?? 0);
        $project = $projectId > 0 ? project_by_id($db, $projectId) : null;
        if (is_array($project) && (string) $project['directory'] !== '') {
            $repo = (string) $project['directory'];
            $base = (string) $project['base_branch'];
            $skillPath = (string) $project['checkout_skill'];
        } else {
            $repo = env_value('REPO_PATH');
            $base = env_value('BASE_BRANCH', 'main');
            $skillPath = project_skill_path();
        }
        $repoRun = ticket_checkout($repo, $args['key']);
        // Cypress arguments are checked before any test runs, so a missing one fails fast.
        $cypressDir = is_array($project) ? (string) ($project['cypress_directory'] ?? '') : '';
        $cypressRun = $cypressDir === '' ? '' : ticket_checkout($cypressDir, $args['key']);
        $cypressProblems = cypress_report_problems(
            $cypressDir,
            $args['cypress_cmd'],
            $args['cypress_skip'],
            $args['cypress_pr'],
            getenv('SKIP_PR_VERIFY') === '1' ? null : fn (string $url): ?array => forge_pr_lookup($url, [$cypressRun])
        );
        if ($cypressProblems !== []) {
            throw new InvalidArgumentException('Not reported. ' . implode(' ', $cypressProblems));
        }
        $acceptanceIds = ticket_acceptance_ids($ticket);
        $problems = getenv('SKIP_PR_VERIFY') === '1'
            ? github_pr_url_problems($args['pr'])
            : pull_request_problems(
                $args['pr'],
                $args['test_cmd'],
                fn (string $url): ?array => forge_pr_lookup($url, [$repoRun]),
                $acceptanceIds,
                ticket_requirement_ids($ticket)
            );
        if ($problems === [] && is_array($project) && getenv('SKIP_PR_VERIFY') !== '1') {
            // Sections a project skill declares, such as fourss's ## Agent helper.
            $declared = declared_pr_sections(array_map(
                fn (array $doc): string => (string) $doc['body'],
                list_project_documents($db, (int) $project['id'], 'skill')
            ));
            if ($declared !== []) {
                $problems = declared_section_problems(
                    $declared,
                    pull_request_bodies($args['pr'], fn (string $url): ?array => forge_pr_lookup($url, [$repoRun]))
                );
            }
        }
        if ($problems === []) {
            $problems = case_clash_problems(tracked_paths($repoRun) ?? []);
        }
        if ($problems === []) {
            $problems = conflict_marker_problems($repoRun);
        }
        if ($problems === []) {
            if ($skillPath !== '') {
                $problems = project_skill_problems(branch_changed_files($repoRun, $base), $skillPath);
            }
        }
        if ($problems === [] && is_array($project)) {
            // A project skill can require proof, from the agent's own log, that it tested its change in Chrome.
            $skillBodies = array_map(
                fn (array $doc): string => (string) $doc['body'],
                list_project_documents($db, (int) $project['id'], 'skill')
            );
            $browserPaths = declared_browser_check_paths($skillBodies);
            if ($browserPaths !== [] && (($changedForBrowser = branch_changed_files($repoRun, $base)) === null || changes_need_browser_check($changedForBrowser, $browserPaths))) {
                $logPath = ticket_agent_file($args['key'], 'log');
                $problems = browser_check_problems(
                    latest_run_log(is_file($logPath) ? (string) file_get_contents($logPath) : ''),
                    declared_app_start_command($skillBodies)
                );
                if ($problems !== []) {
                    throw new InvalidArgumentException('Not reported. ' . implode(' ', $problems));
                }
            }
        }
        if ($problems !== []) {
            throw new InvalidArgumentException('Not reported. ' . implode(' ', $problems) . ' Fix the pull request, or report need_help.');
        }
        $timeout = (int) env_value('TEST_TIMEOUT_SECONDS', '600');
        if ($timeout < 1) {
            throw new InvalidArgumentException('TEST_TIMEOUT_SECONDS must be at least 1.');
        }
        // Long test and build runs keep the agent log fresh, so the checker does not stop a working agent.
        $agentLog = ticket_agent_file($args['key'], 'log');
        $tick = static function () use ($agentLog): void {
            if (is_file($agentLog)) {
                @touch($agentLog);
            }
        };
        $captured = capture_command($repoRun, $args['test_cmd'], $timeout, $tick);
        $evidence = finish_evidence($args['test_cmd'], $captured);
        // Build commands a project skill declares, such as fourss's backend and dashboard builds.
        $buildCommands = is_array($project)
            ? declared_build_commands(array_map(
                fn (array $doc): string => (string) $doc['body'],
                list_project_documents($db, (int) $project['id'], 'skill')
            ))
            : [];
        foreach ($buildCommands as $buildCommand) {
            $built = capture_command($repoRun, $buildCommand, $timeout, $tick);
            $buildText = evidence_text($buildCommand, (int) $built['code'], (string) $built['stdout'], (string) $built['stderr']);
            if ((int) $built['code'] !== 0) {
                throw new RuntimeException("Not reported. The build failed. Fix it, push, and report again.\n" . $buildText);
            }
            $evidence .= "\n\nBuild check:\n" . $buildText;
        }
        $prUrls = $args['pr'];
        if ($cypressDir !== '' && trim($args['cypress_cmd']) !== '') {
            // Runs in the Cypress checkout. A failing run throws, and the ticket stays in progress.
            $cypressCaptured = capture_command($cypressRun, $args['cypress_cmd'], $timeout);
            $evidence .= "\n\n" . cypress_run_evidence($cypressDir, finish_evidence($args['cypress_cmd'], $cypressCaptured));
            $prUrls[] = trim($args['cypress_pr']);
        } elseif ($cypressDir !== '') {
            $evidence .= "\n\n" . cypress_skip_evidence($args['cypress_skip']);
        }
        $auto = is_array($project) && project_auto_approve($project);
        if ($auto) {
            $dirs = array_values(array_filter(
                [$repoRun, $cypressRun],
                static fn (string $dir): bool => $dir !== ''
            ));
            try {
                foreach ($prUrls as $url) {
                    forge_merge_pr((string) $url, $dirs);
                }
            } catch (Throwable $e) {
                throw new RuntimeException('Not reported. ' . forge_redact($e->getMessage()), 0, $e);
            }
        }
        report_ticket($db, $args['key'], 'done', $prUrls, '', $evidence, $auto);
        if ($auto) {
            try {
                apply_finished_ticket($db, $ticket);
            } catch (Throwable $e) {
                record_apply_failure($db, $args['key'], $e->getMessage());
            }
        }
    } else {
        report_ticket($db, $args['key'], $args['status'], $args['pr'], $args['note']);
        $auto = false;
    }
    $stored = $args['status'] === 'done' ? ($auto ? 'done' : 'in_review') : $args['status'];
    fwrite(STDOUT, $args['key'] . ' ' . $stored . "\n");
} catch (Throwable $e) {
    fwrite(STDERR, $e->getMessage() . "\n");
    exit(1);
}
