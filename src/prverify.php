<?php

declare(strict_types=1);

require_once __DIR__ . '/forge.php';
require_once __DIR__ . '/workitems.php';

/** @param string[] $urls @return string[] */
function github_pr_url_problems(array $urls): array
{
    return forge_pr_url_problems($urls);
}

/** @param string[] $urls @return string[] Only GitHub URLs. Kept for callers that need GitHub. */
function github_only_pr_url_problems(array $urls): array
{
    $problems = [];
    $kept = 0;
    foreach ($urls as $url) {
        $url = trim((string) $url);
        if ($url === '') {
            continue;
        }
        $kept++;
        if (gh_parse_pr_url($url) === null) {
            $problems[] = $url . ' is not a GitHub pull request URL (https://github.com/OWNER/REPO/pull/N).';
        }
    }
    if ($kept === 0) {
        $problems[] = 'done requires a pull request URL.';
    }
    return $problems;
}

/**
 * $lookup returns ['state' => OPEN|MERGED|CLOSED, 'body' => text], or null when GitHub cannot find the pull request.
 * Empty means every URL is a real, not-closed pull request and the command is in a ## Testing section.
 *
 * @param string[] $urls
 * @param callable(string): (?array) $lookup
 * @param list<string> $acceptanceIds Work item criteria the body must cover. Empty for a plain ticket.
 * @return string[]
 */
function pull_request_problems(array $urls, string $command, callable $lookup, array $acceptanceIds = [], array $requirementIds = []): array
{
    $problems = github_pr_url_problems($urls);
    if ($problems !== []) {
        return $problems;
    }
    $bodies = [];
    foreach ($urls as $url) {
        $url = trim((string) $url);
        if ($url === '') {
            continue;
        }
        $record = $lookup($url);
        $state = is_array($record) ? ($record['state'] ?? null) : null;
        if (!is_string($state) || $state === '') {
            $problems[] = $url . ' could not be read on ' . forge_label(forge_kind($url)) . '. Check that the checkout\'s origin URL carries a token.';
            continue;
        }
        if ($state === 'CLOSED') {
            $problems[] = $url . ' is closed.';
        }
        $bodies[] = (string) ($record['body'] ?? '');
    }
    if ($problems === [] && !evidence_published($command, $bodies)) {
        $problems[] = 'The pull request body needs a ## Testing section that includes the test command.';
    }
    if ($problems === []) {
        $problems = acceptance_body_problems($acceptanceIds, $bodies);
    }
    if ($problems === []) {
        $problems = requirement_body_problems($requirementIds, $bodies);
    }
    return $problems;
}

/** True when a body has a Testing heading and contains the exact command. */
function evidence_published(string $command, array $bodies): bool
{
    $command = trim($command);
    if ($command === '') {
        return false;
    }
    foreach ($bodies as $body) {
        if (preg_match('/^## Testing[ \t\r]*$/m', (string) $body) === 1 && str_contains((string) $body, $command)) {
            return true;
        }
    }
    return false;
}

/**
 * Headings a project's skill documents require in the pull request body. A skill declares one with a line
 * `Required pull request section: \`## Agent helper\``.
 *
 * @param list<string> $skillBodies
 * @return list<string> Heading text without the `## `.
 */
function declared_pr_sections(array $skillBodies): array
{
    $headings = [];
    foreach ($skillBodies as $body) {
        if (preg_match_all('/^Required pull request section:\s*`?##\s+([^`\r\n]+?)`?\s*$/mi', (string) $body, $matches) > 0) {
            foreach ($matches[1] as $heading) {
                $heading = trim($heading);
                if ($heading !== '' && !in_array($heading, $headings, true)) {
                    $headings[] = $heading;
                }
            }
        }
    }
    return $headings;
}

/**
 * Each declared heading must be in some body, with at least one line of text under it.
 *
 * @param list<string> $headings
 * @param list<string> $bodies
 * @return string[]
 */
function declared_section_problems(array $headings, array $bodies): array
{
    $problems = [];
    foreach ($headings as $heading) {
        $found = false;
        $pattern = '/^##[ \t]+' . preg_quote($heading, '/') . '[ \t\r]*\n(.*?)(?=^##[ \t]|\z)/msi';
        foreach ($bodies as $body) {
            if (preg_match($pattern, str_replace("\r\n", "\n", (string) $body), $match) === 1 && trim($match[1]) !== '') {
                $found = true;
                break;
            }
        }
        if (!$found) {
            $problems[] = 'The project skill requires a ## ' . $heading . ' section in the pull request body, with content.';
        }
    }
    return $problems;
}

/** Bodies of the open pull requests, for checks that run after pull_request_problems passed. */
function pull_request_bodies(array $urls, callable $lookup): array
{
    $bodies = [];
    foreach ($urls as $url) {
        $url = trim((string) $url);
        if ($url === '') {
            continue;
        }
        $record = $lookup($url);
        $bodies[] = is_array($record) ? (string) ($record['body'] ?? '') : '';
    }
    return $bodies;
}

/**
 * Build commands the project skills declare with a line such as
 * Required build command: `cd web_backend && npm run build`
 * report.php runs each one in the ticket checkout and refuses done when one fails.
 * @param list<string> $skillBodies
 * @return list<string>
 */
function declared_build_commands(array $skillBodies): array
{
    $commands = [];
    foreach ($skillBodies as $body) {
        if (preg_match_all('/^Required build command:\s*`([^`\r\n]+)`\s*$/mi', $body, $m) < 1) {
            continue;
        }
        foreach ($m[1] as $command) {
            $command = trim($command);
            if ($command !== '' && !in_array($command, $commands, true)) {
                $commands[] = $command;
            }
        }
    }
    return $commands;
}

/**
 * Paths that differ only by letter case. A Mac or Windows disk keeps one of them, so every checkout
 * shows the other as changed and finished tickets can no longer be applied.
 * @param list<string> $paths
 * @return list<string> One message per clash.
 */
function case_clash_problems(array $paths): array
{
    $groups = [];
    foreach ($paths as $path) {
        $path = trim($path);
        if ($path !== '') {
            $groups[strtolower($path)][$path] = true;
        }
    }
    $problems = [];
    foreach ($groups as $names) {
        if (count($names) > 1) {
            $problems[] = 'These files differ only by letter case: ' . implode(', ', array_keys($names))
                . '. Keep one of them and move its content into it.';
        }
    }
    return $problems;
}

/** @return list<string>|null Every path tracked at HEAD in $repo. */
function tracked_paths(string $repo): ?array
{
    $out = [];
    exec('git -C ' . escapeshellarg($repo) . ' ls-tree -r --name-only HEAD 2>/dev/null', $out, $code);
    return $code === 0 ? $out : null;
}

/**
 * Commands the project skills declare with a line such as
 * After merge command: `cd web_backend && bash check-migrations.sh --apply coding_db`
 * They run in the ticket's checkout after its pull request is merged, for example to bring a long-lived
 * database in step with the base branch.
 * @param list<string> $skillBodies
 * @return list<string>
 */
function declared_after_merge_commands(array $skillBodies): array
{
    $commands = [];
    foreach ($skillBodies as $body) {
        if (preg_match_all('/^After merge command:\s*`([^`\r\n]+)`\s*$/mi', $body, $m) < 1) {
            continue;
        }
        foreach ($m[1] as $command) {
            $command = trim($command);
            if ($command !== '' && !in_array($command, $commands, true)) {
                $commands[] = $command;
            }
        }
    }
    return $commands;
}

/**
 * Folders whose changes need a browser check, from a project skill line such as
 * Required browser check for changes in: `web_dashboard/src/`, `web_backend/src/`
 * @param list<string> $skillBodies
 * @return list<string>
 */
function declared_browser_check_paths(array $skillBodies): array
{
    $paths = [];
    foreach ($skillBodies as $body) {
        if (preg_match_all('/^Required browser check for changes in:(.*)$/mi', $body, $m) < 1) {
            continue;
        }
        foreach ($m[1] as $line) {
            if (preg_match_all('/`([^`\r\n]+)`/', $line, $p) > 0) {
                foreach ($p[1] as $path) {
                    $path = trim($path);
                    if ($path !== '' && !in_array($path, $paths, true)) {
                        $paths[] = $path;
                    }
                }
            }
        }
    }
    return $paths;
}

/** @param list<string> $changed @param list<string> $prefixes */
function changes_need_browser_check(array $changed, array $prefixes): bool
{
    foreach ($changed as $file) {
        foreach ($prefixes as $prefix) {
            if (str_starts_with($file, $prefix)) {
                return true;
            }
        }
    }
    return false;
}

/** True for an app page on this machine that is not a sign-in page. */
function browser_app_page(string $url): bool
{
    $parts = parse_url($url);
    if (!is_array($parts) || !in_array($parts['scheme'] ?? '', ['http', 'https'], true)) {
        return false;
    }
    if (!in_array(strtolower((string) ($parts['host'] ?? '')), ['localhost', '127.0.0.1', '[::1]', '::1'], true)) {
        return false;
    }
    $path = strtolower((string) ($parts['path'] ?? '/'));
    return preg_match('#^/(login|signin|sign-in|auth|activate|reset|forgot)#', $path) !== 1;
}

/**
 * What the agent's own log shows it did in Chrome (chrome-devtools MCP), read from stream-json events:
 * whether it reached an app page past sign-in, read the console, read the network log, and acted on a page.
 * @return array{page:bool,console:bool,network:bool,acted:bool,pages:list<string>}
 */
function browser_check_evidence(string $raw): array
{
    $seen = ['page' => false, 'console' => false, 'network' => false, 'acted' => false, 'pages' => []];
    foreach (preg_split('/\R/', $raw) ?: [] as $line) {
        if (!str_contains($line, 'mcpToolCall') || !str_contains($line, '"completed"')) {
            continue;
        }
        $event = json_decode($line, true);
        $call = is_array($event) ? ($event['tool_call']['mcpToolCall'] ?? null) : null;
        if (!is_array($call)) {
            continue;
        }
        $args = is_array($call['args'] ?? null) ? $call['args'] : [];
        $server = (string) ($args['serverIdentifier'] ?? $args['providerIdentifier'] ?? '');
        $tool = (string) ($args['toolName'] ?? '');
        if ($tool === '' && preg_match('/^chrome-devtools-(.+)$/', (string) ($args['name'] ?? ''), $m) === 1) {
            $tool = $m[1];
            $server = 'chrome-devtools';
        }
        if ($server !== 'chrome-devtools') {
            continue;
        }
        $result = $call['result'] ?? [];
        if (!is_array($result) || !isset($result['success']) || in_array(($result['success']['isError'] ?? false), [true, 'True', 'true'], true)) {
            continue;
        }
        $text = json_encode($result['success']['content'] ?? []) ?: '';
        $text = stripcslashes($text);
        // The selected page after the call: "Title (url) [selected]".
        // Where the call left the page: the selected page in the page list, "Page navigated to URL"
        // after a click, or the url of a page snapshot.
        $urls = [];
        foreach ([
            '/\((https?:\/\/[^)\s]+)\)\s*\[selected\]/',
            '/Page navigated to (https?:\/\/[^\s"\x5c]+?)[.,]?(?:\s|$)/',
            '/RootWebArea "[^"\n]*" url="(https?:\/\/[^"\s]+)"/',
        ] as $pattern) {
            if (preg_match_all($pattern, $text, $sel) > 0) {
                array_push($urls, ...$sel[1]);
            }
        }
        if ($urls !== []) {
            foreach ($urls as $url) {
                if (browser_app_page($url)) {
                    $seen['page'] = true;
                    if (!in_array($url, $seen['pages'], true) && count($seen['pages']) < 20) {
                        $seen['pages'][] = $url;
                    }
                }
            }
        }
        $inner = is_array($args['args'] ?? null) ? $args['args'] : [];
        if (in_array($tool, ['list_console_messages', 'get_console_message'], true)) {
            $seen['console'] = true;
        }
        if (in_array($tool, ['list_network_requests', 'get_network_request'], true)) {
            $seen['network'] = true;
        }
        if (in_array($tool, ['click', 'fill', 'fill_form', 'press_key', 'drag', 'upload_file', 'handle_dialog'], true)) {
            $seen['acted'] = true;
        }
        if ($tool === 'evaluate_script') {
            $script = json_encode($inner) ?: '';
            if (preg_match('/__appControl.{0,40}(set_fields|select_option|clicks|document_apply)/s', $script) === 1) {
                $seen['acted'] = true;
            }
        }
    }
    return $seen;
}

/** @return list<string> Why the log does not show a browser check; empty when it does. */
function browser_check_problems(string $raw, string $howToStart): array
{
    $seen = browser_check_evidence($raw);
    $missing = [];
    if (!$seen['page']) {
        $missing[] = 'opened an app page past the sign-in screen (signed in)';
    }
    if (!$seen['acted']) {
        $missing[] = 'created or changed something through the page (click, fill, or the agent helper set_fields/select_option/clicks)';
    }
    if (!$seen['console']) {
        $missing[] = 'read the console (list_console_messages)';
    }
    if (!$seen['network']) {
        $missing[] = 'read the network requests (list_network_requests)';
    }
    if ($missing === []) {
        return [];
    }
    return ['This ticket changes code that needs a browser check, and your log does not show that you ' . implode('; ', $missing) . '. '
        . 'Start the app' . ($howToStart !== '' ? ' (' . $howToStart . ')' : '') . ', sign in, create the data you need through the app, '
        . 'and test what this ticket changed in Chrome with the chrome-devtools tools. If you cannot, report need_help; a note in the pull request is not a browser check.'];
}

/** The command that starts a ticket's own app, from ``App start command: `...` `` in a project skill. */
function declared_app_start_command(array $skillBodies): string
{
    foreach ($skillBodies as $body) {
        if (preg_match('/^App start command:\s*`([^`\r\n]+)`\s*$/mi', $body, $m) === 1) {
            return trim($m[1]);
        }
    }
    return '';
}

/**
 * Commands run from the project folder when the runner cleans up after a ticket, from
 * ``Ticket cleanup command: `...` ``. {key} is replaced with the ticket key, shell-quoted.
 * @return list<string>
 */
function declared_cleanup_commands(array $skillBodies): array
{
    $found = [];
    foreach ($skillBodies as $body) {
        if (preg_match_all('/^Ticket cleanup command:\s*`([^`\r\n]+)`\s*$/mi', $body, $m) > 0) {
            foreach ($m[1] as $command) {
                $command = trim($command);
                if ($command !== '' && !in_array($command, $found, true)) {
                    $found[] = $command;
                }
            }
        }
    }
    return $found;
}

/** The part of an agent log written by its latest run: after the last "[time] KEY started" marker. */
function latest_run_log(string $raw): string
{
    if (preg_match_all('/^\[[^\]\r\n]+\] \S+ started$/m', $raw, $m, PREG_OFFSET_CAPTURE) > 0) {
        $last = end($m[0]);
        return substr($raw, (int) $last[1]);
    }
    return $raw;
}

/**
 * Committed merge conflict markers in the checkout's HEAD.
 * @return list<string>
 */
function conflict_marker_problems(string $repo): array
{
    $out = [];
    $code = 0;
    exec('git -C ' . escapeshellarg($repo) . " grep -n -I -E '^(<<<<<<<|>>>>>>>)( |$)' HEAD -- . 2>/dev/null", $out, $code);
    if ($code !== 0 || $out === []) {
        return [];
    }
    $places = [];
    foreach (array_slice($out, 0, 10) as $line) {
        $places[] = preg_replace('/^HEAD:/', '', $line);
    }
    return ['Your branch has merge conflict markers committed: ' . implode('; ', $places)
        . '. Resolve them (keep both sides where both are right), commit, push, and report again.'];
}
