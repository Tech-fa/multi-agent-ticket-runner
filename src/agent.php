<?php

declare(strict_types=1);

require_once __DIR__ . '/review.php';

/**
 * Always-on rule for the checkout. Paths in here are portable: Cursor loads this
 * file when the workspace opens, and the agent may commit it.
 */
function skill_rule_markdown(array $config): string
{
    $project = (string) ($config['project_skill'] ?? '');
    $projectBullet = $project === ''
        ? "- Project skill: none for this checkout.\n"
        : "- Project skill: `{$project}` in this checkout. What this repo is, how it is built, and the rules that must not be broken. If it is missing, create it from the template path in the task prompt, on the ticket branch. Update it before you report and commit it.\n";

    return "---\n"
        . "description: Where to find skills when this workspace opens\n"
        . "alwaysApply: true\n"
        . "---\n\n"
        . "# Skills\n\n"
        . "Before changing code, read the skills below. Cursor loads them from these folders when the workspace opens.\n\n"
        . $projectBullet
        . "- Ticket skill: `docs/skill.md` in the ticket-runner root (the other workspace; the task prompt has its path). Branch, pull request, tests, and how to report.\n"
        . "- This project's skills and knowledge hub are listed in the task prompt. Read them before you change code.\n"
        . "- Workflow skills on this machine: `~/.cursor/skills/` and `~/.agents/skills/`. Read `using-agent-skills` first, then the skill that matches the work.\n\n"
        . "This checkout's skill folders are `.cursor/skills/` and `.agents/skills/`.\n\n"
        . "This file is `.cursor/rules/skills.mdc`. Commit it on the ticket branch when it is new.\n";
}

function skill_rule_path(array $config): string
{
    return rtrim((string) $config['repo_path'], '/') . '/.cursor/rules/skills.mdc';
}

/** Write the skills rule into the checkout so it is there when the agent opens the workspace. */
function install_skill_rule(array $config): void
{
    $repo = (string) ($config['repo_path'] ?? '');
    if ($repo === '' || !is_dir($repo)) {
        throw new RuntimeException('REPO_PATH is not a directory.');
    }
    $path = skill_rule_path($config);
    $dir = dirname($path);
    if (!is_dir($dir) && !mkdir($dir, 0755, true) && !is_dir($dir)) {
        throw new RuntimeException('Could not create .cursor/rules in the checkout.');
    }
    $body = skill_rule_markdown($config);
    if (is_file($path) && file_get_contents($path) === $body) {
        return;
    }
    if (file_put_contents($path, $body) === false) {
        throw new RuntimeException('Could not write the skills rule.');
    }
}

function agent_command(array $config, array $ticket): array
{
    $php = $config['php_binary'];
    $key = (string) $ticket['ticket_key'];
    $report = $php . ' ' . $config['app_root'] . '/bin/report.php --key ' . $key;
    $ghpr = $php . ' ' . $config['app_root'] . '/bin/pr.php';
    $resource = $php . ' ' . $config['app_root'] . '/bin/resource.php --key ' . $key;
    $base = (string) $config['base_branch'];
    $skill = (string) $config['skill_path'];
    $previous = trim((string) ($ticket['help_note'] ?? ''));
    $previousBlock = $previous === ''
        ? ''
        : "\nThis ticket was run before and stopped. The earlier note and the answer, if any:\n{$previous}\n\nThe branch or a pull request may already exist. Follow the skill's re-run rules.\n";
    $chatBlock = ticket_chat_prompt($key);
    $reviewBlock = '';
    $existingPrs = trim((string) ($ticket['pr_urls'] ?? ''));
    $commentBlock = review_comments_prompt((string) ($ticket['pr_comments'] ?? ''));
    if ($existingPrs !== '' || $commentBlock !== '') {
        $reviewBlock = "\n";
        if ($existingPrs !== '') {
            $reviewBlock .= "This ticket already has a pull request. Update it. Do not open another.\n{$existingPrs}\n";
        }
        if ($commentBlock !== '') {
            $reviewBlock .= "\n{$commentBlock}";
        }
    }
    $summary = (string) $ticket['summary'];
    $description = (string) $ticket['description'];
    $attachmentBlock = '';
    $files = $ticket['attachments'] ?? [];
    if (is_array($files) && $files !== []) {
        $lines = [];
        foreach ($files as $file) {
            if (!is_array($file)) {
                continue;
            }
            $lines[] = '- ' . (string) ($file['filename'] ?? '') . ' (' . (string) ($file['path'] ?? '') . ')';
        }
        if ($lines !== []) {
            $attachmentBlock = "\nAttachments, read these files, they are part of the ticket:\n" . implode("\n", $lines) . "\n";
        }
    }
    $workItemBlock = '';
    $workItem = $ticket['work_item'] ?? null;
    if (is_array($workItem) && is_array($workItem['spec'] ?? null)) {
        $workItemBlock = "\n" . work_item_prompt_block(
            $workItem['spec'],
            is_array($workItem['epic'] ?? null) ? $workItem['epic'] : null,
            is_array($workItem['meta'] ?? null) ? $workItem['meta'] : []
        );
        $acIds = [];
        foreach (($workItem['spec']['acceptance_criteria'] ?? []) as $ac) {
            if (is_array($ac) && isset($ac['id'])) {
                $acIds[] = (string) $ac['id'];
            }
        }
        if ($acIds !== []) {
            $workItemBlock .= "\nThe pull request body must have a `## Acceptance criteria` section that names every criterion ("
                . implode(', ', $acIds)
                . ") and says which test, eval, benchmark or checklist verifies it and the measured result. report.php refuses done without it.\n";
        }
    }
    $dependencyLine = '';
    if ($workItemBlock === '') {
        $deps = ticket_dependencies($ticket);
        if ($deps !== []) {
            $dependencyLine = "\nDepends on (done before this ticket starts): " . implode(', ', $deps) . ".\n";
        }
    }
    $documentBlock = '';
    $skillDocs = [];
    $knowledgeDocs = [];
    foreach (is_array($config['documents'] ?? null) ? $config['documents'] : [] as $doc) {
        if (!is_array($doc)) {
            continue;
        }
        $line = '- ' . (string) ($doc['title'] ?? '') . ' (' . (string) ($doc['path'] ?? '') . ')';
        if (($doc['role'] ?? '') === 'knowledge') {
            $knowledgeDocs[] = $line;
        } else {
            $skillDocs[] = $line;
        }
    }
    if ($skillDocs !== []) {
        $documentBlock .= "\nProject skills. Read each file before you change code:\n" . implode("\n", $skillDocs) . "\n";
    }
    $skillBodies = [];
    foreach (is_array($config['documents'] ?? null) ? $config['documents'] : [] as $doc) {
        if (is_array($doc) && ($doc['role'] ?? '') !== 'knowledge' && is_file((string) ($doc['path'] ?? ''))) {
            $skillBodies[] = (string) file_get_contents((string) $doc['path']);
        }
    }
    $declaredSections = function_exists('declared_pr_sections') ? declared_pr_sections($skillBodies) : [];
    if ($declaredSections !== []) {
        $documentBlock .= "\nThe project skills require these pull request sections, each with content: "
            . implode(', ', array_map(fn (string $h): string => '`## ' . $h . '`', $declaredSections))
            . ". report.php refuses done without them. Follow the skill that asks for each one.\n";
    }
    $buildCommands = function_exists('declared_build_commands') ? declared_build_commands($skillBodies) : [];
    if ($buildCommands !== []) {
        $documentBlock .= "\nThe project must build. Run each of these in your checkout and fix every error before you push: "
            . implode('; ', array_map(fn (string $c): string => '`' . $c . '`', $buildCommands))
            . ". report.php runs them again after your tests and refuses done if any fails. Do not push a pull request whose build you have not seen pass.\n";
    }
    $browserPaths = function_exists('declared_browser_check_paths') ? declared_browser_check_paths($skillBodies) : [];
    if ($browserPaths !== []) {
        $appCommand = function_exists('declared_app_start_command') ? declared_app_start_command($skillBodies) : '';
        $documentBlock .= "\nTest your change in the running app. When this ticket changes "
            . implode(', ', array_map(fn (string $p): string => '`' . $p . '`', $browserPaths))
            . ', start the app' . ($appCommand !== '' ? ' with `' . $appCommand . '` from the root of your checkout. It gives you your own copy of the database, starts the API and the dashboard, and prints their URLs and where the login is; read the login from that file and never print it' : '')
            . '. Sign in in Chrome with the chrome-devtools tools and create the data you need through the app, the way a user would, then use every screen and flow this ticket touches.'
            . ' Read the console and the network requests while you do, and fix every error and failed request.'
            . ' report.php reads your log and refuses done unless it shows you opened app pages past the sign-in screen, created or changed something through a page, and read the console and the network requests.'
            . " If the app will not start or you cannot sign in, fix that or report need_help; a note in the pull request does not replace the check.\n";
    }
    if ($knowledgeDocs !== []) {
        $documentBlock .= "\nKnowledge hub. Read these so you understand the project before you change code:\n" . implode("\n", $knowledgeDocs) . "\n";
    }
    $stylePath = (string) ($config['style_path'] ?? '');
    if ($stylePath !== '') {
        $documentBlock .= "\nStyle page: {$stylePath}. It is this project's look: colours, type, spacing, components and screen layouts. Read it before you build or change any UI, and make the UI match it."
            . " The components it shows (buttons, selects, inputs, tables, dialogs and the rest) are shared: every screen uses the same ones from the project's shared component folder, so find and reuse them instead of building or copying a control in a feature."
            . " If a shared component is missing or needs a new option, add it to the shared folder in this pull request so other screens can use it. Take colours, type and spacing from the project's theme tokens, never hard-coded values."
            . " Do not invent a look the page does not show. If the ticket needs UI it does not cover, report need_help and say what is missing.\n";
    }
    $projectSkill = (string) ($config['project_skill'] ?? '');
    $skillBlock = "\n`.cursor/rules/skills.mdc` is already in this checkout and applies as soon as the workspace opens. It lists where skills are. Follow it.\n"
        . "Workflow skills on this machine live in `~/.cursor/skills/` and `~/.agents/skills/`. Read `using-agent-skills` before you start.\n";
    if ($projectSkill !== '') {
        $template = (string) ($config['skill_template'] ?? '');
        $plan = (string) ($config['plan_path'] ?? '');
        $skillBlock .= "\nProject skill: `{$projectSkill}` in this checkout describes what the project is and how it is built. Read it before you start."
            . ($template !== '' ? " If it does not exist yet, create it from `{$template}`." : '')
            . " Before you report, update it with what this ticket added or changed (structure, commands, decisions, gotchas) and add a changelog line. Commit it on the ticket branch. report.php refuses done when the branch does not change it.\n"
            . ($plan !== '' ? "The full system plan is `{$plan}`. Read the sections that matter for this ticket.\n" : '')
            . (($config['big_picture_path'] ?? '') !== '' ? "The big picture (architecture, data flow, glossary, which item builds which component) is `{$config['big_picture_path']}`. Read it if anything in this ticket is unclear.\n" : '');
    }
    $cypressPath = (string) ($config['cypress_path'] ?? '');
    $cypressBlock = cypress_prompt_block($cypressPath, $key, $ghpr, $report);
    $doneLine = $cypressPath === ''
        ? "{$report} --status done --pr <pull request url> --test-cmd \"<the same command>\"\n"
        : "{$report} --status done --pr <pull request url> --test-cmd \"<the same command>\" --cypress-cmd \"<cypress command>\" --cypress-pr <cypress pull request url>\n"
            . "{$report} --status done --pr <pull request url> --test-cmd \"<the same command>\" --cypress-skip \"<why it cannot be fully tested in a browser>\"\n";
    $prompt = "Work ticket {$key}.\n\n"
        . "Summary: {$summary}\n\n"
        . "Description:\n{$description}\n"
        . $dependencyLine
        . bug_prompt_block($ticket)
        . $workItemBlock
        . $documentBlock
        . $skillBlock
        . $attachmentBlock
        . $previousBlock
        . $chatBlock
        . $reviewBlock
        . "\nRead {$skill} and follow it. Work only in this checkout. It is a worktree for this ticket, not the main project directory. The branch name is {$key}. The pull request base is {$base}.\n\n"
        . "Open the pull request with `{$ghpr}` from this checkout. It finds the host (GitHub or Bitbucket) and the credentials from the checkout's origin URL. Do not call a host's API by hand, do not print the origin URL, and never copy a token into a file, a commit, a pull request or a note.\n\n"
        . $cypressBlock
        . "\nAnything you start that keeps running after its command returns (a browser or Chrome session, a dev server, a watcher), register as soon as it starts: `{$resource} --pid <pid> --label \"<what it is>\"`. Leave browser profiles and temp files in \$TMPDIR, which is this run's own folder. Close what you can before you report. After the ticket leaves In progress the runner stops what you registered and anything using that folder. Register only processes you started.\n"
        . "\nBrowser check: if this ticket changes anything a browser shows or runs (pages, components, styles, client code, the endpoints they call), open it in Chrome before you report, using the `chrome-devtools` MCP server (`--headless --isolated`). Follow the Browser check section of {$skill}. Start the app with the run command from the project skill, register the server, go through every screen and flow the ticket touches, and read the console and the network log. Fix every console error, uncaught exception, failed request and 4xx/5xx response, then check again. Do not report done until a clean pass. Put what you checked under `## Browser check` in the pull request body. If the chrome-devtools tools are not available, report need_help and say so.\n"
        . "\nRun the tests that prove this ticket. Then report. The report script runs your test command itself and stores the output on the ticket. A non-zero exit is not done. "
        . (!empty($config['auto_approve'])
            ? "This project auto-approves. When the report is accepted, the pull request is merged and the ticket is marked done. It does not wait for a review.\n\n"
            : "Reporting done moves the ticket to In review until the pull request is approved.\n\n")
        . $doneLine
        . "{$report} --status need_help --note \"<what you need>\"\n\n"
        . "Do not start another ticket. Do not edit the ticket-runner app unless this ticket asks for that.\n";

    $argv = [
        $config['agent_bin'],
        '--workspace',
        $config['repo_path'],
        '--add-dir',
        $config['app_root'],
        '-p',
        '--output-format',
        'stream-json',
        '--force',
        '--trust',
        // Loads MCP servers without a prompt, so chrome-devtools can drive a browser for the browser check.
        '--approve-mcps',
        '--sandbox',
        'disabled',
        $prompt,
    ];
    if ($cypressPath !== '') {
        // Before the prompt, with the other --add-dir.
        array_splice($argv, 5, 0, ['--add-dir', $cypressPath]);
    }
    return $argv;
}

/** Run a shell command and return its stdout. Throws when it does not finish within $seconds. */
function command_output(string $command, int $seconds): string
{
    $process = proc_open($command, [0 => ['file', '/dev/null', 'r'], 1 => ['pipe', 'w'], 2 => ['pipe', 'w']], $pipes);
    if (!is_resource($process)) {
        throw new RuntimeException('Could not start the agent.');
    }
    stream_set_blocking($pipes[1], false);
    stream_set_blocking($pipes[2], false);
    $stdout = '';
    $deadline = time() + max(1, $seconds);
    while (time() <= $deadline) {
        $stdout .= (string) stream_get_contents($pipes[1]);
        stream_get_contents($pipes[2]);
        $status = proc_get_status($process);
        if (!$status['running']) {
            $stdout .= (string) stream_get_contents($pipes[1]);
            fclose($pipes[1]);
            fclose($pipes[2]);
            proc_close($process);
            return $stdout;
        }
        usleep(50000);
    }
    $status = proc_get_status($process);
    if ($status['running']) {
        proc_terminate($process, 15);
    }
    fclose($pipes[1]);
    fclose($pipes[2]);
    proc_close($process);
    throw new RuntimeException('The agent start did not return.');
}

/** The saved conversation, so a stopped ticket continues instead of starting over. */
function ticket_chat_prompt(string $key): string
{
    if (!function_exists('ticket_agent_file') || !function_exists('ticket_chat_entries')) {
        return '';
    }
    $path = ticket_agent_file($key, 'log');
    if (!is_file($path)) {
        return '';
    }
    $raw = file_get_contents($path);
    if (!is_string($raw) || trim($raw) === '') {
        return '';
    }
    $lines = [];
    foreach (ticket_chat_entries($raw) as $entry) {
        if (($entry['role'] ?? '') === 'you') {
            continue;
        }
        $text = trim((string) ($entry['text'] ?? ''));
        if ($text === '') {
            continue;
        }
        if (strlen($text) > 2000) {
            $text = substr($text, 0, 2000) . '...';
        }
        $role = (string) ($entry['role'] ?? '');
        $label = $role === 'agent' ? 'Agent' : ($role === 'tool' ? 'Tool' : 'Note');
        $lines[] = $label . ': ' . $text;
    }
    if ($lines === []) {
        return '';
    }
    $omitted = false;
    while ($lines !== [] && strlen(implode("\n\n", $lines)) > 16000) {
        array_shift($lines);
        $omitted = true;
    }
    if ($lines === []) {
        return '';
    }
    $body = implode("\n\n", $lines);
    if ($omitted) {
        $body = "Earlier messages were omitted. Continue from the latest part:\n\n" . $body;
    }
    return "\nEarlier conversation for this ticket. Continue from it. Do not start the ticket over. The full log is {$path}.\n\n{$body}\n";
}

function agent_shell(array $config, array $ticket): string
{
    $argv = agent_command($config, $ticket);
    return 'cd ' . escapeshellarg($config['repo_path'])
        . ' && env -u GH_TOKEN'
        // Its own temp folder: browsers and tools it starts keep their files there, which marks them as this run's.
        . (($config['tmp_dir'] ?? '') !== '' ? ' TMPDIR=' . escapeshellarg((string) $config['tmp_dir']) : '')
        . ' nohup ' . implode(' ', array_map('escapeshellarg', $argv))
        . ' >> ' . escapeshellarg($config['log_path'])
        . ' 2>&1 < /dev/null & echo $!';
}

function start_agent(array $config, array $ticket): int
{
    install_skill_rule($config);
    foreach ([$config['pid_path'], $config['log_path']] as $path) {
        $dir = dirname((string) $path);
        if (!is_dir($dir) && !mkdir($dir, 0700, true) && !is_dir($dir)) {
            throw new RuntimeException('Could not store the agent log.');
        }
    }
    $marker = '[' . gmdate('c') . '] ' . (string) ($ticket['ticket_key'] ?? '') . " started\n";
    if (file_put_contents($config['log_path'], $marker, FILE_APPEND) === false) {
        throw new RuntimeException('Could not store the agent log.');
    }
    $output = command_output(agent_shell($config, $ticket), 20);
    $pid = (int) trim($output);
    if ($pid < 1) {
        throw new RuntimeException('Cursor agent did not start.');
    }
    file_put_contents($config['pid_path'], (string) $pid);
    return $pid;
}

function git_run(string $repo, array $args): array
{
    $command = 'git -C ' . escapeshellarg($repo);
    foreach ($args as $arg) {
        $command .= ' ' . escapeshellarg((string) $arg);
    }
    $out = [];
    exec($command . ' 2>&1', $out, $code);
    return ['code' => $code, 'out' => implode("\n", $out)];
}

function git_ok(string $repo, array $args): bool
{
    return git_run($repo, $args)['code'] === 0;
}

/** A directory outside the project checkout, one per ticket. */
function ticket_worktree_path(string $repo, string $key): string
{
    $real = realpath($repo);
    $root = $real === false ? $repo : $real;
    $safe = preg_replace('/[^A-Za-z0-9._-]/', '_', $key);
    if (!is_string($safe) || $safe === '') {
        $safe = 'ticket';
    }
    return dirname(__DIR__) . '/data/worktrees/' . substr(hash('sha256', $root), 0, 12) . '/' . $safe;
}

function ticket_checkout(string $repo, string $key): string
{
    if ($repo === '' || !is_dir($repo)) {
        return $repo;
    }
    $path = ticket_worktree_path($repo, $key);
    return is_dir($path) ? $path : $repo;
}

function prepare_ticket_worktree(string $repo, string $base, string $key): string
{
    if (!is_dir($repo)) {
        throw new RuntimeException('The project directory was not found.');
    }
    $path = ticket_worktree_path($repo, $key);
    if (is_dir($path) && git_ok($path, ['rev-parse', '--is-inside-work-tree'])) {
        return $path;
    }
    $parent = dirname($path);
    if (!is_dir($parent) && !mkdir($parent, 0700, true) && !is_dir($parent)) {
        throw new RuntimeException('Could not create the worktree directory.');
    }
    git_run($repo, ['worktree', 'prune']);
    $exists = git_ok($repo, ['rev-parse', '--verify', '--quiet', 'refs/heads/' . $key]);
    if ($exists) {
        $head = trim(git_run($repo, ['rev-parse', '--abbrev-ref', 'HEAD'])['out']);
        if ($head === $key) {
            if (trim(git_run($repo, ['status', '--porcelain'])['out']) !== '') {
                throw new RuntimeException('The project directory is on ' . $key . ' and has uncommitted changes.');
            }
            $leave = git_run($repo, ['checkout', $base]);
            if ($leave['code'] !== 0) {
                throw new RuntimeException('Could not move the project directory off ' . $key . '.');
            }
        }
        $add = git_run($repo, ['worktree', 'add', $path, $key]);
    } else {
        $add = git_run($repo, ['worktree', 'add', '-b', $key, $path, $base]);
    }
    if ($add['code'] !== 0) {
        throw new RuntimeException('Could not create a worktree for ' . $key . '. ' . trim($add['out']));
    }
    return $path;
}

/** The ticket key named by the dirty-checkout start failure, or null. */
function dirty_directory_ticket_key(string $note): ?string
{
    if (preg_match('/The project directory is on (\S+) and has uncommitted changes\./', $note, $match) !== 1) {
        return null;
    }
    return $match[1];
}

/** @return list<string> */
function dirty_worktree_paths(string $repo): array
{
    $status = git_run($repo, ['status', '--porcelain', '-uall']);
    if ($status['code'] !== 0) {
        return [];
    }
    $paths = [];
    foreach (preg_split('/\R/', $status['out']) ?: [] as $line) {
        if (strlen($line) < 4) {
            continue;
        }
        $path = substr($line, 3);
        $arrow = strrpos($path, ' -> ');
        if ($arrow !== false) {
            $path = substr($path, $arrow + 4);
        }
        $path = trim($path);
        if ($path !== '') {
            $paths[] = $path;
        }
    }
    return $paths;
}

/** @return list<string> */
function branch_changed_paths(string $repo, string $base): array
{
    $diff = git_run($repo, ['diff', '--name-only', $base . '...HEAD']);
    if ($diff['code'] !== 0) {
        return [];
    }
    $paths = [];
    foreach (preg_split('/\R/', $diff['out']) ?: [] as $line) {
        $line = trim($line);
        if ($line !== '') {
            $paths[] = $line;
        }
    }
    return $paths;
}

/** @return list<string> */
function ticket_path_terms(string $summary): array
{
    $stop = [
        'and', 'the', 'for', 'with', 'from', 'this', 'that', 'into', 'onto', 'not', 'but', 'are', 'was',
        'has', 'its', 'per', 'via', 'out', 'use', 'all', 'can', 'may', 'new', 'any', 'who', 'how', 'what',
        'when', 'then', 'than', 'them', 'they', 'such', 'also', 'only', 'your', 'have', 'been', 'will',
        'must', 'without', 'rules', 'draft', 'each', 'build', 'force',
    ];
    $words = preg_split('/[^A-Za-z0-9]+/', strtolower($summary)) ?: [];
    $terms = [];
    foreach ($words as $word) {
        if (strlen($word) < 3 || in_array($word, $stop, true)) {
            continue;
        }
        $terms[] = $word;
    }
    return array_values(array_unique($terms));
}

function path_names_other_ticket(string $path, string $key): bool
{
    if (preg_match_all('/\b[A-Za-z][A-Za-z0-9]*-\d+\b/', $path, $matches) < 1) {
        return false;
    }
    foreach ($matches[0] as $found) {
        if (strcasecmp($found, $key) !== 0) {
            return true;
        }
    }
    return false;
}

/** @param list<string> $branchFiles */
function path_belongs_to_ticket(string $key, string $summary, string $path, array $branchFiles): bool
{
    if (path_names_other_ticket($path, $key)) {
        return false;
    }
    if (stripos($path, $key) !== false) {
        return true;
    }
    if (in_array($path, $branchFiles, true)) {
        return true;
    }
    $segments = preg_split('/[\/._-]+/', strtolower($path)) ?: [];
    foreach (ticket_path_terms($summary) as $term) {
        if (in_array($term, $segments, true)) {
            return true;
        }
    }
    return false;
}

/**
 * Commit uncommitted paths that belong to the ticket and stash the rest.
 * Returns committed, stashed, clear, or an empty string when the checkout was left dirty.
 */
function repair_dirty_ticket_checkout(PDO $db, array $ticket): string
{
    $key = (string) ($ticket['ticket_key'] ?? '');
    $projectId = (int) ($ticket['project_id'] ?? 0);
    $project = $projectId > 0 ? project_by_id($db, $projectId) : null;
    if ($key === '' || !is_array($project)) {
        return '';
    }
    $repo = (string) ($project['directory'] ?? '');
    $base = (string) ($project['base_branch'] ?? 'main');
    if ($repo === '' || !is_dir($repo) || !git_ok($repo, ['rev-parse', '--is-inside-work-tree'])) {
        return '';
    }
    $head = trim(git_run($repo, ['rev-parse', '--abbrev-ref', 'HEAD'])['out']);
    if ($head !== $key) {
        return '';
    }
    $paths = dirty_worktree_paths($repo);
    if ($paths === []) {
        return 'clear';
    }
    $branchFiles = branch_changed_paths($repo, $base === '' ? 'main' : $base);
    $keep = [];
    $drop = [];
    foreach ($paths as $path) {
        if (path_belongs_to_ticket($key, (string) ($ticket['summary'] ?? ''), $path, $branchFiles)) {
            $keep[] = $path;
        } else {
            $drop[] = $path;
        }
    }
    if ($keep !== []) {
        $add = git_run($repo, array_merge(['add', '--'], $keep));
        if ($add['code'] !== 0) {
            return '';
        }
        $commit = git_run($repo, ['commit', '-m', $key . ': commit work left in the project directory.']);
        if ($commit['code'] !== 0) {
            return '';
        }
    }
    if ($drop !== []) {
        $stash = git_run($repo, array_merge(
            ['stash', 'push', '--include-untracked', '-m', 'ticket-runner: changes not part of ' . $key, '--'],
            $drop
        ));
        if ($stash['code'] !== 0) {
            return '';
        }
    }
    if (dirty_worktree_paths($repo) !== []) {
        return '';
    }
    return $keep === [] ? 'stashed' : 'committed';
}

/** Merge the ticket branch into the base branch of the main checkout, then remove the worktree. */
function apply_ticket_worktree(string $repo, string $base, string $key): void
{
    if (!is_dir($repo)) {
        return;
    }
    $path = ticket_worktree_path($repo, $key);
    $hasTree = is_dir($path);
    if ($hasTree && trim(git_run($path, ['status', '--porcelain'])['out']) !== '') {
        throw new RuntimeException('The worktree for ' . $key . ' has uncommitted changes.');
    }
    if ($hasTree) {
        $remove = git_run($repo, ['worktree', 'remove', '--force', $path]);
        if ($remove['code'] !== 0) {
            throw new RuntimeException('Could not remove the worktree for ' . $key . '. ' . trim($remove['out']));
        }
    }
    if (!git_ok($repo, ['rev-parse', '--verify', '--quiet', 'refs/heads/' . $key])) {
        return;
    }
    if (trim(git_run($repo, ['status', '--porcelain'])['out']) !== '') {
        throw new RuntimeException('The project directory has uncommitted changes, so ' . $key . ' was not applied.');
    }
    $checkout = git_run($repo, ['checkout', $base]);
    if ($checkout['code'] !== 0) {
        throw new RuntimeException('Could not check out ' . $base . ' to apply ' . $key . '.');
    }
    $merge = git_run($repo, ['merge', '--no-edit', $key]);
    if ($merge['code'] !== 0) {
        git_run($repo, ['merge', '--abort']);
        throw new RuntimeException('Could not apply ' . $key . ' onto ' . $base . '. ' . trim($merge['out']));
    }
}

function apply_finished_ticket(PDO $db, array $ticket): void
{
    $projectId = (int) ($ticket['project_id'] ?? 0);
    $project = $projectId > 0 ? project_by_id($db, $projectId) : null;
    if (!is_array($project)) {
        return;
    }
    $key = (string) $ticket['ticket_key'];
    $directory = (string) ($project['directory'] ?? '');
    $base = (string) ($project['base_branch'] ?? 'main');
    // Before the worktree is removed: it holds exactly the code that was merged.
    run_after_merge_commands($db, $project, $key);
    if ($directory !== '' && is_dir($directory)) {
        apply_ticket_worktree($directory, $base, $key);
    }
    $cypress = (string) ($project['cypress_directory'] ?? '');
    if ($cypress !== '' && is_dir($cypress) && $cypress !== $directory) {
        if (git_ok($cypress, ['rev-parse', '--verify', '--quiet', 'refs/heads/' . $key]) || is_dir(ticket_worktree_path($cypress, $key))) {
            apply_ticket_worktree($cypress, $base, $key);
        }
    }
}

function record_apply_failure(PDO $db, string $key, string $message): void
{
    $db->prepare('UPDATE tickets SET help_note = :note WHERE ticket_key = :key')
        ->execute(['note' => 'The worktree could not be applied: ' . $message, 'key' => $key]);
}

/** The ticket this bug is in: what it was for, what it changed, and where its agent log is. */
function bug_prompt_block(array $ticket): string
{
    $bugOf = trim((string) ($ticket['bug_of'] ?? ''));
    if ($bugOf === '') {
        return '';
    }
    $ref = $ticket['bug_ref'] ?? null;
    if (!is_array($ref)) {
        return "\nThis is a bug in ticket {$bugOf}, which is no longer on the board.\n";
    }
    $cut = static fn (string $text, int $max): string => strlen($text) > $max ? substr($text, 0, $max) . '...' : $text;
    $block = "\nThis is a bug in ticket {$ref['key']} ({$ref['summary']}), status {$ref['status']}. "
        . "Find out what that ticket changed and why before you fix anything, and fix the cause, not the symptom. "
        . "Keep what {$ref['key']} was meant to do working.\n";
    if (trim((string) $ref['description']) !== '') {
        $block .= "\n{$ref['key']} description:\n" . $cut(trim((string) $ref['description']), 3000) . "\n";
    }
    if (trim((string) $ref['spec']) !== '') {
        $block .= "Its work item spec (JSON) is stored on that ticket; the parts that matter: "
            . $cut(trim((string) $ref['spec']), 4000) . "\n";
    }
    if ($ref['pr_urls'] !== []) {
        $block .= "\nIts pull requests: " . implode(' ', $ref['pr_urls'])
            . ". For a GitHub one, `gh pr view <url>` and `gh pr diff <url>` show what it changed.\n";
    }
    if ($ref['commits'] !== []) {
        $block .= "Commits on {$ref['base']} that mention {$ref['key']} (read them with `git show <sha>` in this checkout):\n"
            . implode("\n", array_map(static fn (string $c): string => '- ' . $c, $ref['commits'])) . "\n";
    }
    if ($ref['log_path'] !== '') {
        $kb = (int) ceil($ref['log_bytes'] / 1024);
        $block .= "\nIts agent log is `{$ref['log_path']}` ({$kb} KB, stream-json, one event per line). "
            . "Do not read it whole: search it with grep for the files, errors or decisions you need, and read the end for its final summary.\n";
    }
    if ($ref['last_words'] !== []) {
        $block .= "The last things its agent said:\n"
            . implode("\n---\n", array_map(static fn (string $w): string => $cut($w, 1500), $ref['last_words'])) . "\n";
    }
    if (trim((string) $ref['help_note']) !== '') {
        $block .= "Its last note: " . $cut(trim((string) $ref['help_note']), 1000) . "\n";
    }
    if (trim((string) $ref['evidence']) !== '') {
        $block .= "Its test evidence (end):\n" . substr(trim((string) $ref['evidence']), -1500) . "\n";
    }
    return $block . "In the pull request body, name {$ref['key']} and say what in it caused the bug.\n";
}

/**
 * Run the project's After merge commands in the ticket's checkout. A failure does not undo the merge:
 * it is added to the ticket's note so a person sees it.
 */
function run_after_merge_commands(PDO $db, array $project, string $key): void
{
    $commands = declared_after_merge_commands(array_map(
        fn (array $doc): string => (string) $doc['body'],
        list_project_documents($db, (int) $project['id'], 'skill')
    ));
    if ($commands === []) {
        return;
    }
    $directory = (string) ($project['directory'] ?? '');
    $checkout = $directory === '' ? '' : ticket_worktree_path($directory, $key);
    $problems = [];
    if ($checkout === '' || !is_dir($checkout)) {
        $problems[] = 'After merge commands did not run: the checkout for ' . $key . ' is gone. Run them by hand: ' . implode('; ', $commands);
    } else {
        $timeout = max(1, (int) env_value('TEST_TIMEOUT_SECONDS', '600'));
        foreach ($commands as $command) {
            try {
                $out = capture_command($checkout, $command, $timeout);
            } catch (Throwable $e) {
                $problems[] = 'After merge command failed: ' . $command . '. ' . $e->getMessage();
                continue;
            }
            if ((int) $out['code'] !== 0) {
                $tail = trim(substr((string) $out['stdout'] . "\n" . (string) $out['stderr'], -1500));
                $problems[] = 'After merge command failed (exit ' . (int) $out['code'] . '): ' . $command . "\n" . $tail;
            }
        }
    }
    if ($problems === []) {
        return;
    }
    $row = load_ticket($db, $key);
    $note = trim((string) ($row['help_note'] ?? ''));
    $db->prepare('UPDATE tickets SET help_note = :note WHERE ticket_key = :key')
        ->execute(['note' => trim($note . "\n\n" . implode("\n\n", $problems)), 'key' => $key]);
}
