<?php

declare(strict_types=1);

require dirname(__DIR__) . '/src/tickets.php';
require dirname(__DIR__) . '/src/prverify.php';
require_once dirname(__DIR__) . '/src/forge.php';
require dirname(__DIR__) . '/src/cypress.php';
require dirname(__DIR__) . '/src/agent.php';
require dirname(__DIR__) . '/src/watchdog.php';
require dirname(__DIR__) . '/src/runner.php';
require dirname(__DIR__) . '/src/map.php';
require dirname(__DIR__) . '/src/reqcatalog.php';
require dirname(__DIR__) . '/src/drafts.php';
require dirname(__DIR__) . '/src/resources.php';
// Declares env_value() and app_root() only. boot() is not called.
require_once dirname(__DIR__) . '/src/bootstrap.php';

$failed = 0;
$passed = 0;

function check(bool $condition, string $message): void
{
    if (!$condition) {
        throw new RuntimeException($message);
    }
}

function test(string $name, callable $fn): void
{
    global $failed, $passed;
    try {
        $fn();
        $passed++;
        echo "ok  {$name}\n";
    } catch (Throwable $e) {
        $failed++;
        echo "FAIL {$name}\n     {$e->getMessage()}\n";
    }
}

function memory_db(): PDO
{
    $db = new PDO('sqlite::memory:');
    $db->setAttribute(PDO::ATTR_ERRMODE, PDO::ERRMODE_EXCEPTION);
    $db->setAttribute(PDO::ATTR_DEFAULT_FETCH_MODE, PDO::FETCH_ASSOC);
    migrate_tickets($db);
    return $db;
}

function row(PDO $db, string $key): array
{
    $stmt = $db->prepare('SELECT * FROM tickets WHERE ticket_key = :key');
    $stmt->execute(['key' => $key]);
    $found = $stmt->fetch();
    check(is_array($found), "missing row {$key}");
    return $found;
}

function sample_evidence(string $command = 'php tests/run.php'): string
{
    return "Command: {$command}\nResult: exit 0\nCaptured: 2026-01-01T00:00:00+00:00\nOutput:\nok\n";
}

function sample_body(string $command = 'php tests/run.php'): string
{
    return "Fixes the queue.\n\n## Testing\n\n`{$command}`\n";
}

test('creating a ticket stores a numbered to-do row', function (): void {
    $db = memory_db();
    $first = create_todo_ticket($db, "  Fix  login\n", "Line one\n\nLine two");
    $second = create_todo_ticket($db, 'Second', '', 'T');
    check($first['ticket_key'] === 'T-1', 'first key ' . $first['ticket_key']);
    check($first['summary'] === 'Fix login', 'title was not trimmed');
    check($first['description'] === "Line one\n\nLine two", 'description was not kept');
    $saved = row($db, 'T-1');
    check($saved['status'] === 'todo', 'status should be todo');
    check($saved['help_note'] === '' && $saved['pr_urls'] === '' && $saved['evidence'] === '', 'done fields should start empty');
    check($second['ticket_key'] === 'T-2', 'second key ' . $second['ticket_key']);
    check((int) $db->query('SELECT COUNT(*) FROM tickets')->fetchColumn() === 2, 'row count');
});

test('creating a ticket stores nothing when the title is empty or too long', function (): void {
    $db = memory_db();
    foreach (['   ', str_repeat('a', 251)] as $title) {
        $threw = false;
        try {
            create_todo_ticket($db, $title, '');
        } catch (InvalidArgumentException) {
            $threw = true;
        }
        check($threw, 'bad title was accepted: ' . substr($title, 0, 20));
    }
    $threw = false;
    try {
        create_todo_ticket($db, 'Ok', 'body', '1bad');
    } catch (InvalidArgumentException) {
        $threw = true;
    }
    check($threw, 'bad prefix was accepted');
    check((int) $db->query('SELECT COUNT(*) FROM tickets')->fetchColumn() === 0, 'row stored');
    check((int) $db->query('SELECT n FROM ticket_seq')->fetchColumn() === 0, 'sequence moved');
});

test('claim returns nothing while a ticket is in progress', function (): void {
    $db = memory_db();
    create_todo_ticket($db, 'Busy', '');
    create_todo_ticket($db, 'Waiting', '');
    $db->exec("UPDATE tickets SET status = 'in_progress' WHERE ticket_key = 'T-1'");
    check(claim_next_ticket($db) === null, 'claim should refuse while one is in progress');
    check(row($db, 'T-2')['status'] === 'todo', 'waiting ticket was claimed');
});

test('claim marks the oldest todo ticket in progress', function (): void {
    $db = memory_db();
    create_todo_ticket($db, 'Newer', '');
    create_todo_ticket($db, 'Older', '');
    $db->exec("UPDATE tickets SET created_at = '2020-01-01T00:00:00+00:00' WHERE ticket_key = 'T-2'");
    $claimed = claim_next_ticket($db);
    check(is_array($claimed) && $claimed['ticket_key'] === 'T-2', 'oldest ticket was not claimed');
    check(row($db, 'T-2')['status'] === 'in_progress', 'claimed ticket is not in progress');
    check(row($db, 'T-1')['status'] === 'todo', 'newer ticket was also claimed');
    check(claim_next_ticket($db) === null, 'a second claim should wait');
});

test('started projects run only their own tickets', function (): void {
    $db = memory_db();
    $storage = sys_get_temp_dir() . '/ticket-runner-scope-' . getmypid() . '-' . bin2hex(random_bytes(3));
    $deleteDir = function (string $dir) use (&$deleteDir): void {
        if (!is_dir($dir)) {
            return;
        }
        foreach (scandir($dir) ?: [] as $entry) {
            if ($entry === '.' || $entry === '..') {
                continue;
            }
            $path = $dir . '/' . $entry;
            if (is_dir($path)) {
                $deleteDir($path);
            } else {
                unlink($path);
            }
        }
        rmdir($dir);
    };
    putenv('PROJECT_STORAGE=' . $storage);
    try {
        $missing = false;
        try {
            set_project_runner($db, 99999, true);
        } catch (InvalidArgumentException) {
            $missing = true;
        }
        check($missing, 'an unknown project was started');

        $alpha = create_project($db, 'Alpha', '', 'main', '', 'A');
        $beta = create_project($db, 'Beta', '', 'main', '', 'B');
        $alphaId = (int) $alpha['id'];
        $betaId = (int) $beta['id'];
        create_todo_ticket($db, 'Alpha work', '', 'A', $alphaId);
        create_todo_ticket($db, 'Beta work', '', 'B', $betaId);
        $db->exec("UPDATE tickets SET created_at = '2019-01-01T00:00:00+00:00' WHERE ticket_key = 'B-2'");

        check(run_ticket_once($db, []) === 'nothing to run', 'a stopped runner claimed work');
        check(row($db, 'A-1')['status'] === 'todo' && row($db, 'B-2')['status'] === 'todo', 'a stopped run changed a ticket');

        $older = claim_next_ticket($db);
        check(is_array($older) && $older['ticket_key'] === 'B-2', 'a one-shot claim ignored the older ticket');
        $db->exec("UPDATE tickets SET status = 'todo' WHERE ticket_key = 'B-2'");

        set_project_runner($db, $alphaId, true);
        $claimed = claim_next_ticket($db, running_project_ids($db));
        check(is_array($claimed) && $claimed['ticket_key'] === 'A-1', 'the started project was not claimed');
        check(row($db, 'B-2')['status'] === 'todo', 'the stopped project was claimed');

        set_project_runner($db, $betaId, true);
        $other = claim_next_ticket($db, running_project_ids($db));
        check(is_array($other) && $other['ticket_key'] === 'B-2', 'the other started project did not get its own ticket');
        check(row($db, 'A-1')['status'] === 'in_progress', 'the first project was claimed again');
        $db->exec("UPDATE tickets SET status = 'todo' WHERE ticket_key = 'B-2'");

        $db->exec("UPDATE tickets SET status = 'in_review', pr_urls = 'https://github.com/org/repo/pull/1', review_epoch = '2020-01-01T00:00:00+00:00' WHERE ticket_key = 'A-1'");
        $db->exec("UPDATE tickets SET status = 'in_review', pr_urls = 'https://github.com/org/repo/pull/2', review_epoch = '2020-01-01T00:00:00+00:00' WHERE ticket_key = 'B-2'");
        set_project_runner($db, $betaId, false);
        $approved = static fn (string $url): array => [
            'state' => 'OPEN',
            'review_decision' => 'APPROVED',
            'comments' => [],
        ];
        $line = review_once($db, $approved, running_project_ids($db));
        check($line === 'A-1 done', 'review ran the wrong project: ' . $line);
        check(row($db, 'A-1')['status'] === 'done', 'the started project was not reviewed');
        check(row($db, 'B-2')['status'] === 'in_review', 'the stopped project was reviewed');

        $now = gmdate('c');
        $insert = $db->prepare(
            'INSERT INTO drafts (project_id, requirement_ids, note, status, created_at, updated_at)
             VALUES (:project, "FR-1", "", "queued", :now, :now)'
        );
        $insert->execute(['project' => $alphaId, 'now' => $now]);
        $insert->execute(['project' => $betaId, 'now' => $now]);
        $draftLine = draft_once($db, running_project_ids($db));
        check(str_contains($draftLine, 'failed'), 'the started draft was not attempted: ' . $draftLine);
        $draftStatus = $db->prepare('SELECT status FROM drafts WHERE project_id = :project');
        $draftStatus->execute(['project' => $alphaId]);
        check($draftStatus->fetchColumn() === 'failed', 'the started project draft stayed queued');
        $draftStatus->execute(['project' => $betaId]);
        check($draftStatus->fetchColumn() === 'queued', 'the stopped project draft was started');

        set_project_runner($db, $alphaId, false);
        set_project_runner($db, $betaId, true);
        check(running_project_ids($db) === [$betaId], 'stopping one project stopped the other');
        $db->exec("UPDATE tickets SET status = 'todo', pr_urls = '', review_epoch = '' WHERE ticket_key = 'B-2'");
        $next = claim_next_ticket($db, running_project_ids($db));
        check(is_array($next) && $next['ticket_key'] === 'B-2', 'the newly started project was not claimed');
        check(row($db, 'A-1')['status'] === 'done', 'the stopped project was claimed');
    } finally {
        putenv('PROJECT_STORAGE');
        $deleteDir($storage);
    }
});

test('report rejects a ticket that is not in progress', function (): void {
    $db = memory_db();
    create_todo_ticket($db, 'Queued', '');
    $threw = false;
    try {
        report_ticket($db, 'T-1', 'done', ['https://github.com/org/repo/pull/1'], '', sample_evidence());
    } catch (InvalidArgumentException) {
        $threw = true;
    }
    check($threw, 'todo ticket was reported');
    check(row($db, 'T-1')['status'] === 'todo', 'rejected report changed the row');
});

test('report done requires a pull request and passing evidence', function (): void {
    $db = memory_db();
    create_todo_ticket($db, 'Fix export', '');
    claim_next_ticket($db);
    foreach ([
        [[], '', sample_evidence()],
        [['https://github.com/org/repo/pull/10'], '', ''],
        [['https://github.com/org/repo/pull/10'], '', "Command: php tests/run.php\nResult: exit 1\nOutput:\nno\n"],
    ] as [$urls, $note, $evidence]) {
        $threw = false;
        try {
            report_ticket($db, 'T-1', 'done', $urls, $note, $evidence);
        } catch (InvalidArgumentException) {
            $threw = true;
        }
        check($threw, 'bad done was accepted');
    }
    check(row($db, 'T-1')['status'] === 'in_progress', 'rejected done changed the row');
    $evidence = sample_evidence();
    report_ticket($db, 'T-1', 'done', ['https://github.com/org/repo/pull/10'], '', $evidence);
    $saved = row($db, 'T-1');
    check($saved['status'] === 'in_review', 'status was not in review');
    check($saved['review_epoch'] !== '', 'review period did not start');
    check((int) $saved['claim_boost'] === 0, 'a fresh review should not jump the queue');
    check($saved['pr_urls'] === 'https://github.com/org/repo/pull/10', 'pr url was not stored');
    check($saved['evidence'] === trim($evidence), 'evidence was not stored');
    check($saved['help_note'] === '', 'help note should be empty on done');
});

test('report need_help requires a note and clears evidence', function (): void {
    $db = memory_db();
    create_todo_ticket($db, 'Unclear rule', '');
    claim_next_ticket($db);
    $threw = false;
    try {
        report_ticket($db, 'T-1', 'need_help', [], '   ');
    } catch (InvalidArgumentException) {
        $threw = true;
    }
    check($threw, 'blank note was accepted');
    report_ticket($db, 'T-1', 'need_help', ['https://github.com/org/repo/pull/1'], 'Which service owns this setting?');
    $saved = row($db, 'T-1');
    check($saved['status'] === 'need_help', 'status was not need_help');
    check($saved['help_note'] === 'Which service owns this setting?', 'note was not stored');
    check($saved['pr_urls'] === '' && $saved['evidence'] === '', 'done fields should be empty on need_help');
});

test('requeue moves need_help back to todo and keeps the note and answer', function (): void {
    $db = memory_db();
    create_todo_ticket($db, 'Blocked', '');
    create_todo_ticket($db, 'Finished', '');
    $db->exec("UPDATE tickets SET status = 'need_help', help_note = 'Which table?' WHERE ticket_key = 'T-1'");
    $db->exec("UPDATE tickets SET status = 'done' WHERE ticket_key = 'T-2'");
    requeue_ticket($db, 'T-1', 'Use orders');
    $saved = row($db, 'T-1');
    check($saved['status'] === 'todo', 'should be todo');
    check(str_contains($saved['help_note'], 'Which table?') && str_contains($saved['help_note'], 'Answer: Use orders'), 'note and answer kept');
    $threw = false;
    try {
        requeue_ticket($db, 'T-2', '');
    } catch (InvalidArgumentException) {
        $threw = true;
    }
    check($threw, 'done ticket must not requeue');
});

test('report arguments accept the test command and repeated pull request urls', function (): void {
    $args = parse_report_args([
        'report.php',
        '--key', 'T-1',
        '--status', 'done',
        '--pr', 'https://github.com/org/repo/pull/1',
        '--test-cmd', 'php tests/run.php',
    ]);
    check($args['key'] === 'T-1' && $args['status'] === 'done', 'key or status mismatch');
    check($args['pr'] === ['https://github.com/org/repo/pull/1'], 'pr mismatch');
    check($args['test_cmd'] === 'php tests/run.php', 'test command mismatch');
    $threw = false;
    try {
        parse_report_args(['report.php', '--key', 'T-1', '--status', 'done', '--evidence', 'fake']);
    } catch (InvalidArgumentException) {
        $threw = true;
    }
    check($threw, 'evidence text must not be an argument');
});

test('pull request checks reject bad urls, missing and closed prs, and a body without the command', function (): void {
    $command = 'php tests/run.php';
    $open = ['state' => 'OPEN', 'body' => sample_body($command)];
    $records = [
        'https://github.com/o/r/pull/1' => $open,
        'https://github.com/o/r/pull/2' => ['state' => 'CLOSED', 'body' => sample_body($command)],
        'https://github.com/o/r/pull/3' => ['state' => 'MERGED', 'body' => sample_body($command)],
        'https://github.com/o/r/pull/4' => ['state' => 'OPEN', 'body' => 'No testing section'],
    ];
    $lookup = fn (string $url): ?array => $records[$url] ?? null;
    check(pull_request_problems(['https://github.com/o/r/pull/1', 'https://github.com/o/r/pull/3'], $command, $lookup) === [], 'open and merged are fine');
    check(count(pull_request_problems(['https://github.com/o/r/pull/2'], $command, $lookup)) === 1, 'closed rejected');
    check(count(pull_request_problems(['https://github.com/o/r/pull/9'], $command, $lookup)) === 1, 'missing rejected');
    check(count(pull_request_problems(['https://gitlab.com/o/r/-/merge_requests/1', 'not a url'], $command, $lookup)) === 2, 'bad urls rejected');
    check(count(pull_request_problems(['https://bitbucket.org/o/r/pull-requests/1'], $command, $lookup)) === 1, 'unreadable bitbucket pr accepted');
    check(count(pull_request_problems(['https://github.com/o/r/pull/4'], $command, $lookup)) === 1, 'missing testing section rejected');
    check(evidence_published($command, [sample_body($command)]) === true, 'published evidence not found');
    check(evidence_published('other', [sample_body($command)]) === false, 'wrong command matched');
});

test('github remotes, pull request urls, and gh commands parse', function (): void {
    check(gh_parse_remote('https://github.com/org/repo.git') === ['org', 'repo'], 'https remote');
    check(gh_parse_remote('git@github.com:org/repo.git') === ['org', 'repo'], 'ssh remote');
    check(gh_parse_remote('https://x-access-token:abc@github.com/org/repo') === ['org', 'repo'], 'https remote with token');
    check(gh_parse_remote('https://bitbucket.org/org/repo.git') === null, 'bitbucket remote rejected');
    check(gh_parse_pr_url('https://github.com/org/repo/pull/12') === ['org', 'repo', 12], 'pr url');
    check(gh_parse_pr_url('https://github.com/org/repo/pull/12/files') === null, 'pr url with suffix rejected');
    check(gh_normalize_state('open') === 'OPEN', 'state was not uppercased');
    check(gh_extract_pr_url("created\nhttps://github.com/org/repo/pull/4\n") === 'https://github.com/org/repo/pull/4', 'url not extracted');
    check(gh_pr_urls_from_json('[{"url":"https://github.com/org/repo/pull/4"}]') === ['https://github.com/org/repo/pull/4'], 'list json');
    $create = gh_pr_create_command('gh', 'main', 'T-1', 'T-1: fix', '', '/tmp/body.md');
    check($create === ['gh', 'pr', 'create', '--base', 'main', '--head', 'T-1', '--title', 'T-1: fix', '--body-file', '/tmp/body.md'], 'create command');
    check(gh_pr_list_command('gh', 'main', 'T-1')[1] === 'pr' && in_array('--json', gh_pr_list_command('gh', 'main', 'T-1'), true), 'list command');
    check(gh_pr_merge_command('gh', 'https://github.com/org/repo/pull/4') === ['gh', 'pr', 'merge', 'https://github.com/org/repo/pull/4', '--merge'], 'merge command');
    $args = parse_ghpr_args(['ghpr.php', 'create', '--base', 'main', '--title', 'T', '--body', 'B']);
    check($args['base'] === 'main' && $args['title'] === 'T' && $args['body'] === 'B' && $args['head'] === '', 'create args');
    foreach ([
        ['ghpr.php', 'create', '--title', 'T', '--body', 'B'],
        ['ghpr.php', 'create', '--base', 'main', '--title', 'T'],
        ['ghpr.php', 'create', '--base', 'main', '--title', 'T', '--body', 'B', '--body-file', 'f'],
        ['ghpr.php', 'nope'],
        ['ghpr.php', 'list'],
        ['ghpr.php', 'body', '--body', 'B'],
    ] as $bad) {
        $threw = false;
        try {
            parse_ghpr_args($bad);
        } catch (InvalidArgumentException) {
            $threw = true;
        }
        check($threw, 'bad args must throw: ' . implode(' ', $bad));
    }
});

test('no-op test commands are rejected and a real command is captured', function (): void {
    foreach (['true', 'echo ok', 'exit 0', ''] as $command) {
        check(test_command_problems($command) !== [], 'accepted ' . $command);
    }
    check(test_command_problems('php tests/run.php') === [], 'real command rejected');
    $root = sys_get_temp_dir();
    $ran = capture_command($root, PHP_BINARY . ' -r ' . escapeshellarg('fwrite(STDOUT, "ok\n"); fwrite(STDERR, "warn\n");'), 10);
    check($ran['code'] === 0, 'exit ' . $ran['code']);
    check(str_contains($ran['stdout'], 'ok'), 'stdout missing');
    check(str_contains($ran['stderr'], 'warn'), 'stderr missing');
    $text = finish_evidence(PHP_BINARY . ' -r exit', $ran);
    check(str_contains($text, 'Result: exit 0') && str_contains($text, 'Output:') && str_contains($text, 'ok'), 'evidence text incomplete');
    $failedRun = capture_command($root, PHP_BINARY . ' -r ' . escapeshellarg('exit(2);'), 10);
    check($failedRun['code'] === 2, 'failing exit was ' . $failedRun['code']);
    $threw = false;
    try {
        finish_evidence('php tests/run.php', $failedRun);
    } catch (RuntimeException $e) {
        $threw = str_contains($e->getMessage(), 'Result: exit 2');
    }
    check($threw, 'failing capture was accepted');
});

test('a test command that runs too long is stopped', function (): void {
    $threw = false;
    try {
        capture_command(sys_get_temp_dir(), PHP_BINARY . ' -r ' . escapeshellarg('sleep(5);'), 1);
    } catch (RuntimeException $e) {
        $threw = str_contains($e->getMessage(), 'timed out');
    }
    check($threw, 'timeout was not reported');
});

test('agent command names the ticket, the github helper, and the captured test run', function (): void {
    $config = [
        'agent_bin' => 'agent',
        'php_binary' => '/usr/local/bin/php',
        'app_root' => '/home/user/ticket-runner',
        'repo_path' => '/home/user/repo',
        'base_branch' => 'main',
        'skill_path' => '/home/user/ticket-runner/docs/skill.md',
        'log_path' => '/home/user/ticket-runner/data/agent.log',
        'project_skill' => '.cursor/skills/internal-audit-agent/SKILL.md',
        'app_password' => 'secret-token',
    ];
    $ticket = [
        'ticket_key' => 'T-12',
        'summary' => 'Fix the nightly export',
        'description' => 'Export drops the last row.',
        'help_note' => '',
    ];
    $argv = agent_command($config, $ticket);
    $text = implode("\n", $argv);
    check($argv[0] === 'agent', 'binary mismatch');
    check(in_array('-p', $argv, true), 'print mode missing');
    check(in_array('--force', $argv, true), 'unattended permission flag missing');
    check(in_array('--trust', $argv, true), 'trust flag missing');
    check(in_array('--sandbox', $argv, true) && in_array('disabled', $argv, true), 'sandbox not disabled');
    check(in_array('--approve-mcps', $argv, true), 'mcp approval flag missing');
    check(str_contains($text, 'chrome-devtools') && str_contains($text, '## Browser check'), 'browser check missing');
    check(in_array('--workspace', $argv, true) && in_array('/home/user/repo', $argv, true), 'workspace missing');
    check(in_array('--add-dir', $argv, true) && in_array('/home/user/ticket-runner', $argv, true), 'app dir missing');
    check(str_contains($text, 'T-12'), 'ticket key missing');
    check(str_contains($text, 'Fix the nightly export'), 'summary missing');
    check(str_contains($text, 'Export drops the last row.'), 'description missing');
    check(str_contains($text, '/usr/local/bin/php /home/user/ticket-runner/bin/report.php --key T-12'), 'report command missing');
    check(str_contains($text, '/home/user/ticket-runner/bin/pr.php'), 'pull request helper missing');
    check(str_contains($text, '--test-cmd'), 'test command flag missing');
    check(str_contains($text, 'docs/skill.md'), 'skill path missing');
    check(str_contains($text, '.cursor/rules/skills.mdc'), 'skills rule missing');
    check(str_contains($text, '~/.cursor/skills/'), 'workflow skills missing');
    check(str_contains($text, 'using-agent-skills'), 'skill index missing');
    check(str_contains($text, 'main'), 'base branch missing');
    check(str_contains($text, 'GitHub or Bitbucket') && str_contains($text, 'never copy a token'), 'host and token rule missing');
    check(in_array('stream-json', $argv, true), 'conversation log format missing');
    check(str_contains($text, 'In review until the pull request is approved'), 'review wait missing');
    $auto = implode("\n", agent_command($config + ['auto_approve' => true], $ticket));
    check(str_contains($auto, 'auto-approves') && str_contains($auto, 'merged') && !str_contains($auto, 'In review until'), 'auto-approve prompt missing');
    check(!str_contains($text, 'secret-token'), 'secret leaked into the agent command');
    $shell = agent_shell($config, $ticket);
    check(str_contains($shell, escapeshellarg('/home/user/repo')), 'working directory is not the repo');
});

test('skills rule is in the checkout before the agent opens it', function (): void {
    $repo = sys_get_temp_dir() . '/ticket-runner-rule-' . getmypid();
    exec('rm -rf ' . escapeshellarg($repo));
    mkdir($repo, 0700, true);
    $config = [
        'repo_path' => $repo,
        'project_skill' => '.cursor/skills/internal-audit-agent/SKILL.md',
        'skill_path' => '/home/user/ticket-runner/docs/skill.md',
        'skill_template' => '/home/user/ticket-runner/templates/project-skill/SKILL.md',
    ];
    try {
        install_skill_rule($config);
        $path = $repo . '/.cursor/rules/skills.mdc';
        $text = (string) file_get_contents($path);
        check(str_contains($text, 'alwaysApply: true'), 'rule is not always on');
        check(str_contains($text, '.cursor/skills/internal-audit-agent/SKILL.md'), 'project skill missing');
        check(str_contains($text, 'docs/skill.md'), 'ticket skill missing');
        check(str_contains($text, '~/.cursor/skills/'), 'user skills missing');
        check(str_contains($text, '~/.agents/skills/'), 'agents skills missing');
        check(str_contains($text, 'using-agent-skills'), 'skill index missing');
        check(!str_contains($text, '/home/user/ticket-runner'), 'machine path was written into the rule');
        chmod($path, 0400);
        $unchanged = true;
        try {
            install_skill_rule($config);
        } catch (RuntimeException) {
            $unchanged = false;
        }
        check($unchanged, 'unchanged rule was rewritten');
        $missing = $config;
        $missing['repo_path'] = $repo . '/nope';
        $threw = false;
        try {
            install_skill_rule($missing);
        } catch (RuntimeException) {
            $threw = true;
        }
        check($threw, 'missing checkout was accepted');
    } finally {
        exec('rm -rf ' . escapeshellarg($repo));
    }
});

test('watchdog flags a dead process and an overrun, leaves healthy ones', function (): void {
    $now = time();
    $fresh = ['updated_at' => gmdate('c', $now - 30)];
    $old = ['updated_at' => gmdate('c', $now - 600)];
    $long = ['updated_at' => gmdate('c', $now - 100 * 60)];
    check(stuck_reason($fresh, false, $now, 90) === null, 'fresh claim should get grace');
    check(stuck_reason($old, false, $now, 90) !== null, 'dead process should be stuck');
    check(stuck_reason($old, true, $now, 90) === null, 'running process within limit is fine');
    check(stuck_reason($long, true, $now, 90) !== null, 'overrun should be stuck');
    check(agent_check(false, 30, null, 45) === 'ok', 'a fresh dead agent was flagged');
    check(agent_check(false, 600, null, 45) === 'dead', 'a dead agent was left running');
    check(agent_check(true, 600, 10, 45) === 'ok', 'a live agent with a fresh log was called stuck');
    check(agent_check(true, 600, 300, 45) === 'quiet', 'a live agent with a stale log was left alone');
    check(agent_check(true, 100 * 60, 10, 45) === 'overrun', 'a long run was not stopped');
    check(runner_recovery_action(true, 10, true) === 'none', 'a fresh checker was restarted');
    check(runner_recovery_action(true, 300, true) === 'restart', 'a silent checker was left stuck');
    check(runner_recovery_action(true, null, true) === 'restart', 'a checker with no heartbeat was left stuck');
    check(runner_recovery_action(false, null, true) === 'start', 'a dead checker with work waiting was left down');
    check(runner_recovery_action(true, 300, false) === 'stop', 'a silent idle checker was restarted');
    check(runner_recovery_action(false, null, false) === 'none', 'an idle stopped checker was started');
    check(runner_fault_note('Cursor agent exited without reporting. No agent log was written.'), 'a missing log was left blocked');
    check(runner_fault_note('The agent start did not return.'), 'a hung start was left blocked');
    check(!runner_fault_note('Which service owns this setting?'), 'a question was treated as a runner fault');
    check(!runner_fault_note('The pull request was closed without being merged.'), 'a closed pull request was treated as a runner fault');
    check(!runner_fault_note("No agent log was written.\n\nAnswer: Sent back by the checker."), 'a ticket already sent back was eligible again');
    $log = sys_get_temp_dir() . '/ticket-runner-agent-log-' . getmypid() . '.txt';
    file_put_contents($log, "line one\nError: the build failed\n");
    check(str_contains(agent_log_excerpt($log), 'Error: the build failed'), 'log excerpt missing');
    @unlink($log);
});

test('pid check rejects a dead pid and a pid that is not the agent', function (): void {
    check(!pid_matches(999999, 'agent'), 'dead pid');
    check(pid_matches((int) getmypid(), 'php'), 'own process matches php');
    check(!pid_matches((int) getmypid(), 'definitely-not-this'), 'wrong command rejected');
});

test('report.php runs the test command and stores the capture', function (): void {
    $root = dirname(__DIR__);
    $dbPath = sys_get_temp_dir() . '/ticket-runner-' . getmypid() . '.sqlite';
    $ok = sys_get_temp_dir() . '/ticket-runner-ok-' . getmypid() . '.php';
    $bad = sys_get_temp_dir() . '/ticket-runner-bad-' . getmypid() . '.php';
    @unlink($dbPath);
    file_put_contents($ok, "<?php fwrite(STDOUT, \"captured-ok\\n\");\n");
    file_put_contents($bad, "<?php fwrite(STDOUT, \"captured-fail\\n\"); exit(2);\n");
    try {
        $db = new PDO('sqlite:' . $dbPath);
        $db->setAttribute(PDO::ATTR_ERRMODE, PDO::ERRMODE_EXCEPTION);
        migrate_tickets($db);
        create_todo_ticket($db, 'Show evidence', '');
        claim_next_ticket($db);
        unset($db);

        $run = function (string $script) use ($root, $dbPath): array {
            $command = 'SKIP_PR_VERIFY=1 PROJECT_SKILL_PATH=none REPO_PATH=' . escapeshellarg($root)
                . ' SQLITE_PATH=' . escapeshellarg($dbPath) . ' '
                . escapeshellarg(PHP_BINARY) . ' ' . escapeshellarg($root . '/bin/report.php')
                . ' --key T-1 --status done --pr ' . escapeshellarg('https://github.com/org/repo/pull/1')
                . ' --test-cmd ' . escapeshellarg(PHP_BINARY . ' ' . $script);
            $out = [];
            exec($command . ' 2>&1', $out, $code);
            return ['code' => $code, 'out' => implode("\n", $out)];
        };

        $fail = $run($bad);
        check($fail['code'] !== 0, 'failing tests were accepted: ' . $fail['out']);
        $during = new PDO('sqlite:' . $dbPath);
        $during->setAttribute(PDO::ATTR_DEFAULT_FETCH_MODE, PDO::FETCH_ASSOC);
        $mid = $during->query("SELECT status, evidence FROM tickets WHERE ticket_key = 'T-1'")->fetch();
        check($mid['status'] === 'in_progress' && $mid['evidence'] === '', 'failed run changed the row');

        $pass = $run($ok);
        check($pass['code'] === 0 && str_contains($pass['out'], 'T-1 in_review'), 'review was not stored: ' . $pass['out']);
        $saved = $during->query("SELECT status, pr_urls, evidence FROM tickets WHERE ticket_key = 'T-1'")->fetch();
        check($saved['status'] === 'in_review', 'status ' . $saved['status']);
        check($saved['pr_urls'] === 'https://github.com/org/repo/pull/1', 'pr was not stored');
        check(str_contains($saved['evidence'], 'Result: exit 0'), 'exit line missing');
        check(str_contains($saved['evidence'], 'captured-ok'), 'captured output missing');
        check(str_contains($saved['evidence'], 'Captured:'), 'capture time missing');
    } finally {
        @unlink($dbPath);
        @unlink($ok);
        @unlink($bad);
    }
});

test('saving a ticket can change its fields and dependencies and refuses a cycle', function (): void {
    $db = memory_db();
    import_work_items($db, sample_work_items());
    $before = row($db, 'WI-002');
    save_ticket_edit($db, 'WI-002', ticket_input_from_row($before));
    check(row($db, 'WI-002')['spec'] === $before['spec'], 'unchanged save rewrote the spec');

    $base = ticket_input_from_row(row($db, 'WI-001'));
    $base['provides'] = 'A repo and CI.';
    save_ticket_edit($db, 'WI-001', $base);
    $input = ticket_input_from_row(row($db, 'WI-003'));
    $input['summary'] = 'Vault 2';
    $input['goal'] = 'Tokens stay put';
    $input['epic'] = 'E01';
    $input['phase'] = '2';
    $input['priority'] = 'should';
    $input['estimate'] = '2.5';
    $input['depends_on'] = ['WI-001'];
    $input['criteria'][0]['criterion'] = 'Given a token, when stored, then it round-trips.';
    $input['why'] = 'Later items need a vault.';
    save_ticket_edit($db, 'WI-003', $input);
    $saved = row($db, 'WI-003');
    check($saved['summary'] === 'Vault 2' && $saved['epic'] === 'E01' && (int) $saved['phase'] === 2, 'columns were not saved');
    check($saved['priority'] === 'should' && (float) $saved['estimate_days'] === 2.5 && $saved['depends_on'] === 'WI-001', 'estimate or dependency was not saved');
    check($saved['status'] === 'todo', 'edit changed the status');
    $spec = ticket_spec($saved);
    check(is_array($spec) && $spec['goal'] === 'Tokens stay put' && $spec['acceptance_criteria'][0]['criterion'] === 'Given a token, when stored, then it round-trips.', 'spec was not saved');
    check(($spec['context']['builds_on'][0]['id'] ?? '') === 'WI-001' && ($spec['context']['builds_on'][0]['provides'] ?? '') === 'A repo and CI.', 'new dependency did not copy what it provides');
    $keep = ticket_input_from_row(row($db, 'WI-002'));
    $keep['description'] = 'L1 detectors.';
    save_ticket_edit($db, 'WI-002', $keep);
    check((ticket_spec(row($db, 'WI-002'))['context']['builds_on'][0]['provides'] ?? '') === 'A repo and CI.', 'existing builds-on note was replaced');
    $needed = ticket_spec(row($db, 'WI-001'))['context']['needed_by'] ?? [];
    $neededIds = array_map(fn (array $entry): string => (string) $entry['id'], $needed);
    check(in_array('WI-003', $neededIds, true), 'the dependency was not told it is needed');

    $cycle = ticket_input_from_row(row($db, 'WI-001'));
    $cycle['depends_on'] = ['WI-002'];
    $threw = false;
    try {
        save_ticket_edit($db, 'WI-001', $cycle);
    } catch (InvalidArgumentException $e) {
        $threw = str_contains($e->getMessage(), 'cycle');
    }
    check($threw, 'a dependency cycle was saved');
    check(row($db, 'WI-001')['depends_on'] === '', 'rejected cycle changed the dependency');

    $self = ticket_input_from_row(row($db, 'WI-003'));
    $self['depends_on'] = ['WI-003'];
    $threw = false;
    try {
        save_ticket_edit($db, 'WI-003', $self);
    } catch (InvalidArgumentException) {
        $threw = true;
    }
    check($threw, 'a ticket was allowed to depend on itself');

    claim_next_ticket($db);
    $threw = false;
    try {
        save_ticket_edit($db, 'WI-001', ticket_input_from_row(row($db, 'WI-001')));
    } catch (InvalidArgumentException) {
        $threw = true;
    }
    check($threw && row($db, 'WI-001')['summary'] === 'Scaffold', 'in-progress ticket was edited');
});

test('deleting a ticket removes its files and dependency links', function (): void {
    $db = memory_db();
    import_work_items($db, sample_work_items());
    $dir = sys_get_temp_dir() . '/ticket-runner-delete-' . getmypid();
    @mkdir($dir, 0700, true);
    $source = $dir . '/source.txt';
    file_put_contents($source, "notes\n");
    try {
        $saved = store_attachment($db, 'WI-003', 'notes.txt', $source, $dir);
        $affected = delete_ticket($db, 'WI-003', $dir);
        check($affected === [], 'a ticket with no dependents was reported: ' . implode(',', $affected));
        $gone = false;
        try {
            row($db, 'WI-003');
        } catch (RuntimeException) {
            $gone = true;
        }
        check($gone, 'deleted ticket remained');
        check(!is_file($dir . '/' . $saved['stored_name']), 'deleted file remained');
        check((int) $db->query('SELECT COUNT(*) FROM attachments')->fetchColumn() === 0, 'attachment row remained');

        $affected = delete_ticket($db, 'WI-001', $dir);
        check($affected === ['WI-002'], 'dependent was not unlinked: ' . implode(',', $affected));
        $left = row($db, 'WI-002');
        check($left['depends_on'] === '', 'dependency column was kept');
        $builds = ticket_spec($left)['context']['builds_on'] ?? [['id' => 'WI-001']];
        check($builds === [] || !in_array('WI-001', array_column($builds, 'id'), true), 'builds-on link was kept');

        claim_next_ticket($db);
        $threw = false;
        try {
            delete_ticket($db, 'WI-002', $dir);
        } catch (InvalidArgumentException) {
            $threw = true;
        }
        check($threw && row($db, 'WI-002')['status'] === 'in_progress', 'in-progress ticket was deleted');
    } finally {
        foreach (glob($dir . '/*') ?: [] as $file) {
            @unlink($file);
        }
        @rmdir($dir);
    }
});

test('reordering to-do tickets changes which one is claimed', function (): void {
    $db = memory_db();
    create_todo_ticket($db, 'First', '');
    create_todo_ticket($db, 'Second', '');
    create_todo_ticket($db, 'Third', '');
    move_ticket($db, 'T-3', 'place', 1);
    move_ticket($db, 'T-2', 'up');
    $keys = array_map(
        fn (array $ticket): string => (string) $ticket['ticket_key'],
        order_column(list_tickets($db), 'todo')
    );
    check($keys === ['T-3', 'T-2', 'T-1'], 'board order ' . implode(',', $keys));
    $claimed = claim_next_ticket($db);
    check(is_array($claimed) && $claimed['ticket_key'] === 'T-3', 'reordered ticket was not claimed');
    check(row($db, 'T-3')['queue_order'] === null, 'claimed ticket kept its position');

    $db->exec("UPDATE tickets SET status = 'done', queue_order = NULL, updated_at = '2026-02-01T00:00:00+00:00' WHERE ticket_key = 'T-1'");
    $db->exec("UPDATE tickets SET status = 'done', queue_order = NULL, updated_at = '2026-03-01T00:00:00+00:00' WHERE ticket_key = 'T-2'");
    move_ticket($db, 'T-1', 'up');
    $done = array_map(
        fn (array $ticket): string => (string) $ticket['ticket_key'],
        order_column(array_values(array_filter(list_tickets($db), fn (array $ticket): bool => $ticket['status'] === 'done')), 'done')
    );
    check($done === ['T-1', 'T-2'], 'done order ' . implode(',', $done));

    $db->exec("UPDATE tickets SET claim_boost = 9, status = 'todo', queue_order = NULL WHERE ticket_key = 'T-2'");
    $db->exec("UPDATE tickets SET status = 'todo' WHERE ticket_key = 'T-1'");
    $threw = false;
    try {
        move_ticket($db, 'T-2', 'down');
    } catch (InvalidArgumentException $e) {
        $threw = str_contains($e->getMessage(), 'Review feedback');
    }
    check($threw, 'review feedback was moved behind the queue');
});

test('an unchanged save keeps every work item in the real backlog', function (): void {
    $db = memory_db();
    $path = dirname(__DIR__) . '/internal-audit-agent-work-items.json';
    import_work_items($db, parse_work_items_json((string) file_get_contents($path)));
    foreach (list_tickets($db) as $before) {
        save_ticket_edit($db, (string) $before['ticket_key'], ticket_input_from_row($before));
        $after = row($db, (string) $before['ticket_key']);
        check($after['spec'] === $before['spec'], $before['ticket_key'] . ' spec changed on an unchanged save');
        check($after['depends_on'] === $before['depends_on'], $before['ticket_key'] . ' dependencies changed');
    }
});

test('a plain ticket prompt names its dependencies', function (): void {
    $text = implode("\n", agent_command([
        'agent_bin' => 'agent',
        'php_binary' => '/usr/local/bin/php',
        'app_root' => '/home/user/ticket-runner',
        'repo_path' => '/home/user/repo',
        'base_branch' => 'main',
        'skill_path' => '/home/user/ticket-runner/docs/skill.md',
        'log_path' => '/home/user/ticket-runner/data/agent.log',
        'project_skill' => '.cursor/skills/internal-audit-agent/SKILL.md',
    ], [
        'ticket_key' => 'T-1',
        'summary' => 's',
        'description' => 'd',
        'depends_on' => 'WI-001,WI-003',
        'help_note' => '',
    ]));
    check(str_contains($text, 'Depends on (done before this ticket starts): WI-001, WI-003.'), 'dependency line missing');
    check(!str_contains($text, 'Acceptance criteria. Each one'), 'plain ticket prompt listed acceptance criteria');
});

test('edit changes the title and details and refuses an in-progress ticket', function (): void {
    $db = memory_db();
    create_todo_ticket($db, 'Old title', 'Old details');
    update_ticket($db, 'T-1', '  New   title', "New details\n");
    $saved = row($db, 'T-1');
    check($saved['summary'] === 'New title', 'title was not updated');
    check($saved['description'] === 'New details', 'details were not updated');
    check($saved['status'] === 'todo', 'edit changed the status');
    claim_next_ticket($db);
    $threw = false;
    try {
        update_ticket($db, 'T-1', 'Nope', '');
    } catch (InvalidArgumentException) {
        $threw = true;
    }
    check($threw, 'in-progress ticket was edited');
    check(row($db, 'T-1')['summary'] === 'New title', 'rejected edit changed the title');
});

test('attachments are stored for an editable ticket and refused while in progress', function (): void {
    $db = memory_db();
    $dir = sys_get_temp_dir() . '/ticket-runner-files-' . getmypid();
    @mkdir($dir, 0700, true);
    $source = $dir . '/source.txt';
    file_put_contents($source, "hello attachment\n");
    try {
        create_todo_ticket($db, 'With a file', '');
        $saved = store_attachment($db, 'T-1', '../notes.txt', $source, $dir);
        check($saved['filename'] === 'notes.txt', 'filename was not cleaned');
        check(is_file($dir . '/' . $saved['stored_name']), 'file was not copied');
        $found = find_attachment($db, $saved['id'], $dir);
        check(is_array($found) && str_contains((string) file_get_contents($found['path']), 'hello attachment'), 'file could not be read back');
        claim_next_ticket($db);
        $threw = false;
        try {
            store_attachment($db, 'T-1', 'other.txt', $source, $dir);
        } catch (InvalidArgumentException) {
            $threw = true;
        }
        check($threw, 'in-progress ticket accepted a file');
        $db->exec("UPDATE tickets SET status = 'todo' WHERE ticket_key = 'T-1'");
        delete_attachment($db, $saved['id'], $dir);
        check(!is_file($dir . '/' . $saved['stored_name']), 'file was left behind');
        check(find_attachment($db, $saved['id'], $dir) === null, 'row was left behind');
    } finally {
        foreach (glob($dir . '/*') ?: [] as $file) {
            @unlink($file);
        }
        @rmdir($dir);
    }
});

test('agent command lists attachment paths', function (): void {
    $config = [
        'agent_bin' => 'agent',
        'php_binary' => '/usr/local/bin/php',
        'app_root' => '/home/user/ticket-runner',
        'repo_path' => '/home/user/repo',
        'base_branch' => 'main',
        'skill_path' => '/home/user/ticket-runner/docs/skill.md',
        'log_path' => '/home/user/ticket-runner/data/agent.log',
    ];
    $ticket = [
        'ticket_key' => 'T-3',
        'summary' => 'Use the mock',
        'description' => 'See the attached screen.',
        'help_note' => '',
        'attachments' => [['filename' => 'screen.png', 'path' => '/tmp/screen.png']],
    ];
    $text = implode("\n", agent_command($config, $ticket));
    check(str_contains($text, 'screen.png') && str_contains($text, '/tmp/screen.png'), 'attachment missing from the prompt');
});

test('the checker and the stuck-ticket check stop when the web server stops', function (): void {
    $root = dirname(__DIR__);
    $base = sys_get_temp_dir() . '/ticket-runner-owner-' . getmypid();
    $paths = [
        'SQLITE_PATH' => $base . '.sqlite',
        'RUNNER_PID_PATH' => $base . '.pid',
        'RUNNER_LOG_PATH' => $base . '.log',
        'RUNNER_STAMP_PATH' => $base . '.stamp',
        'RUNNER_BEAT_PATH' => $base . '.beat',
        'UNSTICK_PID_PATH' => $base . '-unstick.pid',
        'UNSTICK_LOG_PATH' => $base . '-unstick.log',
        'PROJECT_STORAGE' => $base . '-docs',
    ];
    foreach ($paths as $name => $path) {
        @unlink($path);
        putenv($name . '=' . $path);
    }
    putenv('RUNNER_INTERVAL_SECONDS=60');
    putenv('UNSTICK_INTERVAL_SECONDS=60');
    // A stand-in for the web server: the processes are told it started them.
    $server = (int) trim((string) shell_exec('sleep 60 > /dev/null 2>&1 & echo $!'));
    putenv('TICKET_RUNNER_SERVER_PID=' . $server);
    try {
        check($server > 0 && pid_alive($server), 'stand-in server did not start');
        $db = new PDO('sqlite:' . $paths['SQLITE_PATH']);
        $db->setAttribute(PDO::ATTR_ERRMODE, PDO::ERRMODE_EXCEPTION);
        migrate_tickets($db);
        set_project_runner($db, (int) create_project($db, 'Owner', '', 'main', '', 'O')['id'], true);
        unset($db);
        start_runner(PHP_BINARY, $root . '/bin/loop.php', $paths['RUNNER_PID_PATH'], $paths['RUNNER_LOG_PATH']);
        start_unstick(PHP_BINARY, $root . '/bin/unstick.php');
        $loop = (int) trim((string) file_get_contents($paths['RUNNER_PID_PATH']));
        $unstick = (int) trim((string) file_get_contents($paths['UNSTICK_PID_PATH']));
        check(pid_alive($loop) && pid_alive($unstick), 'checker or stuck-ticket check did not start');
        check(trim((string) file_get_contents(owner_path($paths['RUNNER_PID_PATH']))) === (string) $server, 'checker did not record its server');
        exec('kill -TERM ' . $server);
        $deadline = time() + 5;
        while (time() <= $deadline && (pid_alive($loop) || pid_alive($unstick))) {
            usleep(100000);
        }
        check(!pid_alive($loop), 'checker was still alive after the server stopped');
        check(!pid_alive($unstick), 'stuck-ticket check was still alive after the server stopped');
    } finally {
        if (pid_alive($server)) {
            exec('kill -TERM ' . $server);
        }
        foreach (['RUNNER_PID_PATH' => 'loop.php', 'UNSTICK_PID_PATH' => 'unstick.php'] as $name => $script) {
            $pid = is_file($paths[$name]) ? (int) trim((string) file_get_contents($paths[$name])) : 0;
            if (pid_matches($pid, $script)) {
                exec('kill -TERM ' . $pid);
            }
        }
        foreach ($paths as $name => $path) {
            putenv($name);
            if ($name === 'PROJECT_STORAGE') {
                exec('rm -rf ' . escapeshellarg($path));
            } else {
                @unlink($path);
                @unlink(owner_path($path));
            }
        }
        putenv('RUNNER_INTERVAL_SECONDS');
        putenv('UNSTICK_INTERVAL_SECONDS');
        putenv('TICKET_RUNNER_SERVER_PID');
    }
});

test('start runs the checker and stop ends it', function (): void {
    $root = dirname(__DIR__);
    $dbPath = sys_get_temp_dir() . '/ticket-runner-loop-' . getmypid() . '.sqlite';
    $pidPath = sys_get_temp_dir() . '/ticket-runner-loop-' . getmypid() . '.pid';
    $logPath = sys_get_temp_dir() . '/ticket-runner-loop-' . getmypid() . '.log';
    $stampPath = sys_get_temp_dir() . '/ticket-runner-loop-' . getmypid() . '.stamp';
    $beatPath = sys_get_temp_dir() . '/ticket-runner-loop-' . getmypid() . '.beat';
    @unlink($dbPath);
    @unlink($pidPath);
    @unlink($logPath);
    @unlink($stampPath);
    putenv('SQLITE_PATH=' . $dbPath);
    putenv('RUNNER_PID_PATH=' . $pidPath);
    putenv('RUNNER_LOG_PATH=' . $logPath);
    putenv('RUNNER_STAMP_PATH=' . $stampPath);
    putenv('RUNNER_BEAT_PATH=' . $beatPath);
    putenv('RUNNER_INTERVAL_SECONDS=60');
    $storage = sys_get_temp_dir() . '/ticket-runner-loop-docs-' . getmypid();
    putenv('PROJECT_STORAGE=' . $storage);
    try {
        $db = new PDO('sqlite:' . $dbPath);
        $db->setAttribute(PDO::ATTR_ERRMODE, PDO::ERRMODE_EXCEPTION);
        migrate_tickets($db);
        set_project_runner($db, (int) create_project($db, 'Loop', '', 'main', '', 'L')['id'], true);
        unset($db);
        start_runner(PHP_BINARY, $root . '/bin/loop.php', $pidPath, $logPath);
        check(runner_alive($pidPath), 'runner was not alive');
        $deadline = time() + 5;
        $log = '';
        while (time() <= $deadline) {
            $log = is_file($logPath) ? (string) file_get_contents($logPath) : '';
            if (str_contains($log, 'nothing to run')) {
                break;
            }
            usleep(100000);
        }
        check(str_contains($log, 'nothing to run'), 'checker did not report an empty queue: ' . $log);
        $runnerPid = (int) trim((string) file_get_contents($pidPath));
        stop_runner($pidPath);
        $deadline = time() + 3;
        while (time() <= $deadline && pid_alive($runnerPid)) {
            usleep(100000);
        }
        check(!pid_alive($runnerPid), 'runner was still alive after stop');
    } finally {
        if (is_file($pidPath)) {
            stop_runner($pidPath);
        }
        putenv('SQLITE_PATH');
        putenv('RUNNER_PID_PATH');
        putenv('RUNNER_LOG_PATH');
        putenv('RUNNER_STAMP_PATH');
        putenv('RUNNER_BEAT_PATH');
        putenv('RUNNER_INTERVAL_SECONDS');
        putenv('PROJECT_STORAGE');
        @unlink($dbPath);
        @unlink($pidPath);
        @unlink($logPath);
        @unlink($stampPath);
        @unlink($beatPath);
        exec('rm -rf ' . escapeshellarg($storage));
    }
});

function sample_work_items(): array
{
    $ac = fn (string $id): array => ['id' => $id, 'criterion' => 'Given x, when y, then z.', 'verification' => 'unit: tests/x.py', 'threshold' => '100%'];
    return [
        'project' => 'Demo',
        'version' => '1.0',
        'conventions' => ['reference_hardware' => ['REF-CPU' => '8 vCPU']],
        'global_definition_of_done' => ['CI is green.'],
        'glossary' => [['term' => 'Masking / masked', 'definition' => 'Replacing sensitive values with tokens.'], ['term' => 'Unused', 'definition' => 'Not used.']],
        'epics' => [
            ['id' => 'E01', 'name' => 'Foundations', 'description' => 'Base.'],
            ['id' => 'E02', 'name' => 'Privacy', 'description' => ''],
        ],
        'work_items' => [
            ['id' => 'WI-001', 'title' => 'Scaffold', 'epic' => 'E01', 'phase' => 0, 'priority' => 'must', 'estimate_days' => 2,
             'depends_on' => [], 'description' => 'Repo.', 'scope' => ['in' => ['CI'], 'out' => ['Deploy']],
             'deliverables' => ['README'], 'acceptance_criteria' => [$ac('AC-1'), $ac('AC-2')], 'metrics' => [['name' => 'CI', 'target' => '<= 10 min', 'how_measured' => 'timer']],
             'definition_of_done' => ['README checked']],
            ['id' => 'WI-002', 'title' => 'Detectors', 'epic' => 'E02', 'phase' => 0, 'priority' => 'must', 'estimate_days' => 3,
             'depends_on' => ['WI-001'], 'description' => 'L1.',
             'context' => ['short_name' => 'L1 detectors', 'why' => 'First masking layer.', 'provides' => 'Typed spans.',
                           'builds_on' => [['id' => 'WI-001', 'title' => 'Scaffold', 'provides' => 'A repo and CI.']],
                           'needed_by' => [['id' => 'WI-009', 'title' => 'Later thing']], 'terms' => ['Masking / masked']], 'acceptance_criteria' => [$ac('AC-1')], 'definition_of_done' => []],
            ['id' => 'WI-003', 'title' => 'Vault', 'epic' => 'E02', 'phase' => 0, 'priority' => 'must', 'estimate_days' => 1.5,
             'depends_on' => [], 'description' => 'Tokens.', 'acceptance_criteria' => [$ac('AC-1')], 'definition_of_done' => []],
        ],
    ];
}

test('work items import with keys, epics, dependencies and metadata', function (): void {
    $db = memory_db();
    $result = import_work_items($db, sample_work_items());
    check($result['created'] === ['WI-001', 'WI-002', 'WI-003'], 'created ' . json_encode($result['created']));
    $wi2 = row($db, 'WI-002');
    check($wi2['status'] === 'todo' && $wi2['epic'] === 'E02' && $wi2['depends_on'] === 'WI-001', 'work item fields');
    check($wi2['work_item_id'] === 'WI-002' && (int) $wi2['sort_order'] === 1, 'id and order');
    check(ticket_acceptance_ids($wi2) === ['AC-1'], 'acceptance ids');
    check(count(list_epics($db)) === 2 && list_epics($db)['E02']['name'] === 'Privacy', 'epics');
    $meta = work_item_meta($db);
    check($meta['project'] === 'Demo' && str_contains($meta['global_definition_of_done'], 'CI is green.'), 'meta');
});

test('work item re-import is idempotent and leaves in-progress and done items alone', function (): void {
    $db = memory_db();
    import_work_items($db, sample_work_items());
    $again = import_work_items($db, sample_work_items());
    check($again['created'] === [] && $again['updated'] === [] && count($again['unchanged']) === 3, 'second import changed rows');
    check((int) $db->query('SELECT COUNT(*) FROM tickets')->fetchColumn() === 3, 'duplicate rows');
    $db->exec("UPDATE tickets SET status = 'done' WHERE ticket_key = 'WI-001'");
    $db->exec("UPDATE tickets SET status = 'need_help', help_note = 'q' WHERE ticket_key = 'WI-003'");
    $doc = sample_work_items();
    $doc['work_items'][0]['title'] = 'Changed';
    $doc['work_items'][2]['title'] = 'Vault v2';
    unset($doc['work_items'][1]);
    $doc['work_items'] = array_values($doc['work_items']);
    $doc['work_items'][1]['depends_on'] = [];
    $third = import_work_items($db, $doc);
    check($third['skipped'] === ['WI-001' => 'done'], 'done item was not left alone');
    check(row($db, 'WI-001')['summary'] === 'Scaffold', 'done item was changed');
    check($third['updated'] === ['WI-003'] && row($db, 'WI-003')['summary'] === 'Vault v2', 'need_help item was not refreshed');
    check(row($db, 'WI-003')['status'] === 'need_help' && row($db, 'WI-003')['help_note'] === 'q', 'refresh changed the status or note');
    check($third['missing'] === ['WI-002'], 'missing item not reported');
});

test('a bad work items file imports nothing', function (): void {
    $cases = [
        'unknown dependency' => function (array $d): array { $d['work_items'][1]['depends_on'] = ['WI-404']; return $d; },
        'cycle' => function (array $d): array { $d['work_items'][0]['depends_on'] = ['WI-002']; return $d; },
        'context not an object' => function (array $d): array { $d['work_items'][0]['context'] = ['a', 'b']; return $d; },
        'glossary entry without definition' => function (array $d): array { $d['glossary'][] = ['term' => 'X']; return $d; },
        'missing threshold' => function (array $d): array { unset($d['work_items'][0]['acceptance_criteria'][0]['threshold']); return $d; },
        'unknown epic' => function (array $d): array { $d['work_items'][2]['epic'] = 'E99'; return $d; },
        'bad id' => function (array $d): array { $d['work_items'][2]['id'] = 'X-1'; return $d; },
        'no criteria' => function (array $d): array { $d['work_items'][2]['acceptance_criteria'] = []; return $d; },
        'duplicate id' => function (array $d): array { $d['work_items'][2]['id'] = 'WI-001'; return $d; },
    ];
    foreach ($cases as $name => $mutate) {
        $db = memory_db();
        $threw = false;
        try {
            import_work_items($db, $mutate(sample_work_items()));
        } catch (InvalidArgumentException) {
            $threw = true;
        }
        check($threw, $name . ' was accepted');
        check((int) $db->query('SELECT COUNT(*) FROM tickets')->fetchColumn() === 0, $name . ' stored rows');
    }
    $threw = false;
    try {
        parse_work_items_json('{not json');
    } catch (InvalidArgumentException) {
        $threw = true;
    }
    check($threw, 'invalid json was accepted');
});

test('an old database gets the work item columns on open', function (): void {
    $db = new PDO('sqlite::memory:');
    $db->setAttribute(PDO::ATTR_ERRMODE, PDO::ERRMODE_EXCEPTION);
    $db->exec('CREATE TABLE tickets (id INTEGER PRIMARY KEY, ticket_key TEXT NOT NULL UNIQUE, summary TEXT NOT NULL DEFAULT "", description TEXT NOT NULL DEFAULT "", status TEXT NOT NULL DEFAULT "todo", help_note TEXT NOT NULL DEFAULT "", pr_urls TEXT NOT NULL DEFAULT "", evidence TEXT NOT NULL DEFAULT "", created_at TEXT NOT NULL, updated_at TEXT NOT NULL)');
    $db->exec("INSERT INTO tickets (ticket_key, summary, created_at, updated_at) VALUES ('T-1', 'Old', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')");
    migrate_tickets($db);
    migrate_tickets($db);
    $cols = array_column($db->query('PRAGMA table_info(tickets)')->fetchAll(PDO::FETCH_ASSOC), 'name');
    foreach (['work_item_id', 'epic', 'phase', 'priority', 'estimate_days', 'depends_on', 'sort_order', 'queue_order', 'spec', 'pr_comments', 'claim_boost', 'review_epoch'] as $col) {
        check(in_array($col, $cols, true), 'missing column ' . $col);
    }
    check($db->query("SELECT summary FROM tickets WHERE ticket_key = 'T-1'")->fetchColumn() === 'Old', 'old row lost');
});

test('claim waits for dependencies and keeps file order', function (): void {
    $db = memory_db();
    import_work_items($db, sample_work_items());
    $first = claim_next_ticket($db);
    check($first !== null && $first['ticket_key'] === 'WI-001', 'first claim ' . ($first['ticket_key'] ?? 'none'));
    report_ticket($db, 'WI-001', 'need_help', [], 'blocked');
    $second = claim_next_ticket($db);
    check($second !== null && $second['ticket_key'] === 'WI-003', 'WI-002 ran before its dependency was done');
    report_ticket($db, 'WI-003', 'done', ['https://github.com/o/r/pull/3'], '', sample_evidence());
    check(row($db, 'WI-003')['status'] === 'in_review', 'a reported pull request should wait in review');
    check(dependency_blockers(['depends_on' => 'WI-003'], ['WI-003' => 'in_review']) === ['WI-003' => 'in_review'], 'in review counted as done');
    check(claim_next_ticket($db) === null, 'a ticket ran while its dependency was need_help');
    $db->exec("UPDATE tickets SET status = 'done' WHERE ticket_key = 'WI-001'");
    $third = claim_next_ticket($db);
    check($third !== null && $third['ticket_key'] === 'WI-002', 'dependent did not run after its dependency was done');
    check(dependency_blockers(['depends_on' => 'WI-001,WI-009'], ['WI-001' => 'done']) === ['WI-009' => 'missing'], 'missing dependency not reported');
    check(next_ready_ticket([['ticket_key' => 'T-1', 'depends_on' => '']], []) !== null, 'plain ticket was held');
});

test('agent command carries the work item, epic and project skill', function (): void {
    $config = [
        'agent_bin' => 'agent',
        'php_binary' => '/usr/local/bin/php',
        'app_root' => '/home/user/ticket-runner',
        'repo_path' => '/home/user/repo',
        'base_branch' => 'main',
        'skill_path' => '/home/user/ticket-runner/docs/skill.md',
        'log_path' => '/home/user/ticket-runner/data/agent.log',
        'project_skill' => '.cursor/skills/internal-audit-agent/SKILL.md',
        'skill_template' => '/home/user/ticket-runner/templates/project-skill/SKILL.md',
        'plan_path' => '/home/user/ticket-runner/docs/project-plan.md',
    ];
    $db = memory_db();
    import_work_items($db, sample_work_items());
    $ticket = row($db, 'WI-001');
    $ticket['work_item'] = ['spec' => ticket_spec($ticket), 'epic' => list_epics($db)['E01'], 'meta' => work_item_meta($db)];
    $text = implode("\n", agent_command($config, $ticket));
    foreach (['work item WI-001', 'E01 Foundations', 'for reference only', 'AC-1:', 'AC-2:', 'Threshold: 100%', 'Verification: unit: tests/x.py',
              'README checked', 'CI is green.', 'Out of scope', 'Deploy', 'REF-CPU', '## Acceptance criteria',
              '.cursor/skills/internal-audit-agent/SKILL.md', '.cursor/rules/skills.mdc', '~/.cursor/skills/',
              'templates/project-skill/SKILL.md', 'docs/project-plan.md'] as $needle) {
        check(str_contains($text, $needle), 'prompt is missing ' . $needle);
    }
    $ticket2 = row($db, 'WI-002');
    $ticket2['work_item'] = ['spec' => ticket_spec($ticket2), 'epic' => list_epics($db)['E02'], 'meta' => work_item_meta($db)];
    $text2 = implode("\n", agent_command($config + ['big_picture_path' => '/home/user/ticket-runner/docs/big-picture.md'], $ticket2));
    foreach (['Why this item exists: First masking layer.', 'What it must hand to later items: Typed spans.', 'Builds on', 'WI-001 Scaffold: A repo and CI.',
              'Needed by', 'WI-009 Later thing', 'Terms used in this item:', 'Masking / masked: Replacing sensitive values with tokens.', 'docs/big-picture.md'] as $needle) {
        check(str_contains($text2, $needle), 'context prompt is missing ' . $needle);
    }
    check(!str_contains($text2, 'Unused'), 'prompt includes a glossary term the item does not use');
    $plain = implode("\n", agent_command($config, ['ticket_key' => 'T-1', 'summary' => 's', 'description' => '', 'help_note' => '']));
    check(!str_contains($plain, 'Acceptance criteria'), 'plain ticket prompt mentions acceptance criteria');
    check(str_contains($plain, 'SKILL.md'), 'plain ticket prompt is missing the project skill');
});

test('acceptance criteria section and project skill change are checked', function (): void {
    $good = "## Testing\n\n`php tests/run.php`\n\n## Acceptance criteria\n\n- AC-1: unit test. Met.\n- AC-2: eval. Met.\n";
    check(acceptance_body_problems(['AC-1', 'AC-2'], [$good]) === [], 'good body rejected');
    check(acceptance_body_problems([], ['nothing']) === [], 'plain ticket needs no section');
    check(acceptance_body_problems(['AC-1'], ["## Testing\n\nAC-1 done"]) !== [], 'missing heading accepted');
    $missing = acceptance_body_problems(['AC-1', 'AC-2'], ["## Acceptance criteria\n\n- AC-1 ok\n- AC-12 ok\n"]);
    check($missing !== [] && str_contains($missing[0], 'AC-2'), 'AC-12 counted as AC-2, or AC-2 not reported');
    $lookup = fn (string $url): array => ['state' => 'OPEN', 'body' => "## Testing\n\n`php tests/run.php`\n"];
    check(pull_request_problems(['https://github.com/o/r/pull/1'], 'php tests/run.php', $lookup, ['AC-1']) !== [], 'pr without criteria section accepted');
    check(pull_request_problems(['https://github.com/o/r/pull/1'], 'php tests/run.php', $lookup) === [], 'plain pr rejected');
    $skill = '.cursor/skills/internal-audit-agent/SKILL.md';
    check(project_skill_problems(['src/a.py', $skill], $skill) === [], 'skill change rejected');
    check(project_skill_problems(['src/a.py'], $skill) !== [], 'missing skill change accepted');
    check(project_skill_problems(null, $skill) !== [], 'unknown diff accepted');
    check(project_skill_problems(['src/a.py'], '') === [], 'check not turned off');
});

test('branch_changed_files reads a real git branch', function (): void {
    $repo = sys_get_temp_dir() . '/ticket-runner-git-' . getmypid();
    exec('rm -rf ' . escapeshellarg($repo));
    mkdir($repo, 0700, true);
    $git = fn (string $args) => exec('git -C ' . escapeshellarg($repo) . ' -c user.email=t@example.invalid -c user.name=t ' . $args . ' 2>&1', $o, $c);
    try {
        $git('init -q -b main');
        file_put_contents($repo . '/README.md', "x\n");
        $git('add README.md');
        $git('commit -q -m base');
        $git('checkout -q -b WI-001');
        mkdir($repo . '/.cursor/skills/internal-audit-agent', 0700, true);
        file_put_contents($repo . '/.cursor/skills/internal-audit-agent/SKILL.md', "skill\n");
        file_put_contents($repo . '/app.py', "print(1)\n");
        $git('add -A');
        $git('commit -q -m work');
        $changed = branch_changed_files($repo, 'main');
        check(is_array($changed) && in_array('.cursor/skills/internal-audit-agent/SKILL.md', $changed, true) && in_array('app.py', $changed, true), 'changed files ' . json_encode($changed));
        check(!in_array('README.md', $changed, true), 'base file listed as changed');
        check(branch_changed_files($repo, 'main; rm -rf /') === null, 'unsafe base accepted');
    } finally {
        exec('rm -rf ' . escapeshellarg($repo));
    }
});

test('bin/import.php checks and imports the real backlog file', function (): void {
    $root = dirname(__DIR__);
    $file = $root . '/internal-audit-agent-work-items.json';
    if (!is_file($file)) {
        throw new RuntimeException('backlog file missing at ' . $file);
    }
    $dbPath = sys_get_temp_dir() . '/ticket-runner-import-' . getmypid() . '.sqlite';
    @unlink($dbPath);
    try {
        $env = 'SQLITE_PATH=' . escapeshellarg($dbPath) . ' ';
        $php = escapeshellarg(PHP_BINARY) . ' ' . escapeshellarg($root . '/bin/import.php') . ' --file ' . escapeshellarg($file);
        exec($env . $php . ' --check 2>&1', $out, $code);
        check($code === 0 && str_contains(implode("\n", $out), 'Nothing imported'), 'check failed: ' . implode("\n", $out));
        check(!is_file($dbPath) || (int) (new PDO('sqlite:' . $dbPath))->query('SELECT COUNT(*) FROM tickets')->fetchColumn() === 0, 'check stored rows');
        $out = [];
        exec($env . $php . ' 2>&1', $out, $code);
        $doc = json_decode((string) file_get_contents($file), true);
        $n = count($doc['work_items']);
        check($code === 0 && str_contains(implode("\n", $out), $n . ' created'), 'import failed: ' . implode("\n", $out));
        $db = new PDO('sqlite:' . $dbPath);
        check((int) $db->query('SELECT COUNT(*) FROM tickets WHERE work_item_id != ""')->fetchColumn() === $n, 'not every item stored');
        check((int) $db->query('SELECT COUNT(*) FROM epics')->fetchColumn() === count($doc['epics']), 'epics not stored');
        $out = [];
        exec($env . $php . ' 2>&1', $out, $code);
        check($code === 0 && str_contains(implode("\n", $out), $n . ' unchanged'), 're-import was not idempotent: ' . implode("\n", $out));
    } finally {
        @unlink($dbPath);
    }
});

test('report.php refuses done until the branch updates the project skill', function (): void {
    $root = dirname(__DIR__);
    $repo = sys_get_temp_dir() . '/ticket-runner-skill-' . getmypid();
    $dbPath = sys_get_temp_dir() . '/ticket-runner-skill-' . getmypid() . '.sqlite';
    exec('rm -rf ' . escapeshellarg($repo));
    @unlink($dbPath);
    mkdir($repo, 0700, true);
    $git = fn (string $args) => exec('git -C ' . escapeshellarg($repo) . ' -c user.email=t@example.invalid -c user.name=t ' . $args . ' 2>&1', $o, $c);
    try {
        $git('init -q -b main');
        file_put_contents($repo . '/ok.php', "<?php echo \"fine\\n\";\n");
        $git('add -A');
        $git('commit -q -m base');
        $git('checkout -q -b T-1');
        file_put_contents($repo . '/feature.php', "<?php\n");
        $git('add -A');
        $git('commit -q -m feature');
        $db = new PDO('sqlite:' . $dbPath);
        $db->setAttribute(PDO::ATTR_ERRMODE, PDO::ERRMODE_EXCEPTION);
        migrate_tickets($db);
        create_todo_ticket($db, 'Feature', '');
        claim_next_ticket($db);
        $report = fn (): array => (function () use ($root, $repo, $dbPath): array {
            $cmd = 'SKIP_PR_VERIFY=1 BASE_BRANCH=main PROJECT_SKILL_PATH=.cursor/skills/internal-audit-agent/SKILL.md REPO_PATH=' . escapeshellarg($repo)
                . ' SQLITE_PATH=' . escapeshellarg($dbPath) . ' ' . escapeshellarg(PHP_BINARY) . ' ' . escapeshellarg($root . '/bin/report.php')
                . ' --key T-1 --status done --pr https://github.com/o/r/pull/1 --test-cmd ' . escapeshellarg(PHP_BINARY . ' ok.php') . ' 2>&1';
            exec($cmd, $out, $code);
            return ['code' => $code, 'out' => implode("\n", $out)];
        })();
        $first = $report();
        check($first['code'] !== 0 && str_contains($first['out'], 'does not update'), 'done accepted without a skill change: ' . $first['out']);
        check(row($db, 'T-1')['status'] === 'in_progress', 'refused report changed the row');
        mkdir($repo . '/.cursor/skills/internal-audit-agent', 0700, true);
        file_put_contents($repo . '/.cursor/skills/internal-audit-agent/SKILL.md', "skill\n");
        $git('add -A');
        $git('commit -q -m skill');
        $second = $report();
        check($second['code'] === 0 && str_contains($second['out'], 'T-1 in_review'), 'review refused after the skill change: ' . $second['out']);
    } finally {
        exec('rm -rf ' . escapeshellarg($repo));
        @unlink($dbPath);
    }
});

test('critical path follows the longest chain by estimate', function (): void {
    $items = [
        'A' => ['d' => 2.0, 'dep' => []],
        'B' => ['d' => 5.0, 'dep' => ['A']],
        'C' => ['d' => 1.0, 'dep' => ['A']],
        'D' => ['d' => 1.5, 'dep' => ['B', 'C']],
        'E' => ['d' => 3.0, 'dep' => []],
    ];
    $cp = critical_path($items);
    check($cp['path'] === ['A', 'B', 'D'] && abs($cp['days'] - 8.5) < 0.001, 'critical path ' . json_encode($cp));
    check(critical_path([])['path'] === [], 'empty backlog');
    check(days_label(4.0) === '4' && days_label(1.5) === '1.5', 'day labels');
});

test('map data carries overview, live statuses, reverse dependencies and glossary', function (): void {
    $db = memory_db();
    $doc = sample_work_items();
    $doc['overview'] = ['summary' => 'What it is.', 'phases' => [['phase' => 0, 'title' => 'Start', 'text' => 'First.']]];
    import_work_items($db, $doc);
    create_todo_ticket($db, 'Manual ticket', '');
    $db->exec("UPDATE tickets SET status = 'done' WHERE ticket_key = 'WI-001'");
    $data = map_view_data($db);
    check(count($data['items']) === 3, 'manual ticket leaked into the map or items missing');
    $byId = array_column($data['items'], null, 'id');
    check($byId['WI-001']['st'] === 'done' && $byId['WI-002']['st'] === 'todo', 'statuses');
    check($byId['WI-001']['nb'] === ['WI-002'] && $byId['WI-002']['dep'] === ['WI-001'], 'reverse dependencies');
    check($byId['WI-002']['why'] === 'First masking layer.' && $byId['WI-002']['s'] === 'L1 detectors', 'context');
    check($data['overview']['summary'] === 'What it is.', 'overview');
    check(count($data['glossary']) === 2 && $data['epics']['E02'] === 'Privacy', 'glossary and epics');
    check($data['critical'] === ['WI-001', 'WI-002'] && abs($data['critical_days'] - 5.0) < 0.001, 'critical path ' . json_encode($data['critical']));
    $bad = sample_work_items();
    $bad['overview'] = ['a', 'b'];
    $threw = false;
    try { import_work_items(memory_db(), $bad); } catch (InvalidArgumentException) { $threw = true; }
    check($threw, 'a list overview was accepted');
});

test('map page requires the login and renders the backlog when signed in', function (): void {
    $root = dirname(__DIR__);
    $dbPath = sys_get_temp_dir() . '/ticket-runner-map-' . getmypid() . '.sqlite';
    $storage = sys_get_temp_dir() . '/ticket-runner-map-docs-' . getmypid();
    @unlink($dbPath);
    $db = new PDO('sqlite:' . $dbPath);
    $db->setAttribute(PDO::ATTR_ERRMODE, PDO::ERRMODE_EXCEPTION);
    migrate_tickets($db);
    $doc = sample_work_items();
    $doc['overview'] = ['summary' => 'Summary <b>escaped</b>.', 'session_flow' => [['title' => 'Step one', 'text' => 'Do it.', 'refs' => ['WI-001']]]];
    import_work_items($db, $doc);
    $db->exec("UPDATE tickets SET status = 'in_progress' WHERE ticket_key = 'WI-001'");
    unset($db);
    $port = 18000 + (getmypid() % 1000);
    $env = 'APP_USERNAME=u APP_PASSWORD=p PROJECT_STORAGE=' . escapeshellarg($storage)
        . ' SQLITE_PATH=' . escapeshellarg($dbPath)
        . ' RUNNER_PID_PATH=' . escapeshellarg(sys_get_temp_dir() . '/ticket-runner-map-' . getmypid() . '.pid')
        . ' RUNNER_LOG_PATH=' . escapeshellarg(sys_get_temp_dir() . '/ticket-runner-map-' . getmypid() . '.log')
        . ' RUNNER_STAMP_PATH=' . escapeshellarg(sys_get_temp_dir() . '/ticket-runner-map-' . getmypid() . '.stamp')
        . ' UNSTICK_PID_PATH=' . escapeshellarg(sys_get_temp_dir() . '/ticket-runner-map-' . getmypid() . '.unstick.pid')
        . ' UNSTICK_LOG_PATH=' . escapeshellarg(sys_get_temp_dir() . '/ticket-runner-map-' . getmypid() . '.unstick.log')
        . ' SERVER_SESSION_PATH=' . escapeshellarg(sys_get_temp_dir() . '/ticket-runner-map-' . getmypid() . '.server') . ' ';
    $pid = (int) shell_exec($env . 'nohup ' . escapeshellarg(PHP_BINARY) . ' -S 127.0.0.1:' . $port . ' -t ' . escapeshellarg($root . '/public') . ' > /dev/null 2>&1 & echo $!');
    file_put_contents(sys_get_temp_dir() . '/ticket-runner-map-' . getmypid() . '.server', (string) $pid);
    $jar = sys_get_temp_dir() . '/ticket-runner-map-' . getmypid() . '.jar';
    @unlink($jar);
    try {
        $base = 'http://127.0.0.1:' . $port . '/';
        $curl = fn (string $args): string => (string) shell_exec('curl -s -c ' . escapeshellarg($jar) . ' -b ' . escapeshellarg($jar) . ' ' . $args);
        $up = false;
        for ($i = 0; $i < 50 && !$up; $i++) { usleep(100000); $up = $curl('-o /dev/null -w "%{http_code}" ' . escapeshellarg($base . 'index.php')) === '200'; }
        check($up, 'server did not start');
        $anon = $curl('-o /dev/null -w "%{http_code} %{redirect_url}" ' . escapeshellarg($base . 'map.php'));
        check(str_starts_with($anon, '302') && str_contains($anon, 'index.php'), 'map was served without login: ' . $anon);
        preg_match('/name="csrf" value="([^"]+)"/', $curl(escapeshellarg($base . 'index.php')), $m);
        $curl('-o /dev/null --data ' . escapeshellarg('csrf=' . ($m[1] ?? '') . '&action=login&username=u&password=p') . ' ' . escapeshellarg($base . 'index.php'));
        $page = $curl(escapeshellarg($base . 'map.php'));
        foreach (['Demo', 'Summary &lt;b&gt;escaped&lt;/b&gt;.', 'Step one', 'data-id="WI-001"', 'Explore the backlog', 'Glossary', 'Masking / masked', 'map.js', 'Critical path'] as $needle) {
            check(str_contains($page, $needle), 'map page is missing ' . $needle);
        }
        check(!str_contains($page, '<b>escaped</b>'), 'overview text was not escaped');
        check(preg_match('/<(?:div|span|p|a)[^>]* style=/', $page) !== 1, 'inline style attribute breaks the CSP');
        check(!preg_match('/(Warning|Notice|Deprecated|Fatal error):/', $page), 'PHP error on the page');
        $board = $curl(escapeshellarg($base . 'index.php'));
        check(str_contains($board, 'href="map.php') && str_contains($board, 'id="card-WI-001"'), 'board does not link the map or anchor cards');
        check(str_contains($board, 'In review'), 'board is missing the in review column');
        check(str_contains($board, 'data-stop-key="WI-001"') && str_contains($board, 'Stop this ticket?'), 'stop warning missing');
        check(str_contains($board, 'The agent stops now'), 'stop warning does not say what happens');
    } finally {
        if ($pid > 0) { exec('kill ' . $pid . ' 2>/dev/null'); }
        @unlink($dbPath);
        @unlink($jar);
        @unlink(sys_get_temp_dir() . '/ticket-runner-map-' . getmypid() . '.pid');
        @unlink(sys_get_temp_dir() . '/ticket-runner-map-' . getmypid() . '.log');
        @unlink(sys_get_temp_dir() . '/ticket-runner-map-' . getmypid() . '.stamp');
        $unstickPidFile = sys_get_temp_dir() . '/ticket-runner-map-' . getmypid() . '.unstick.pid';
        if (is_file($unstickPidFile)) {
            $unstickPid = (int) trim((string) file_get_contents($unstickPidFile));
            if ($unstickPid > 0) {
                exec('kill ' . $unstickPid . ' 2>/dev/null');
            }
            @unlink($unstickPidFile);
        }
        @unlink(sys_get_temp_dir() . '/ticket-runner-map-' . getmypid() . '.unstick.log');
        @unlink(sys_get_temp_dir() . '/ticket-runner-map-' . getmypid() . '.server');
        @unlink(sys_get_temp_dir() . '/ticket-runner-map-' . getmypid() . '.server.lock');
        exec('rm -rf ' . escapeshellarg($storage));
    }
});

test('in review does not block the next ticket, and a review comment goes to the front', function (): void {
    $db = memory_db();
    create_todo_ticket($db, 'Waiting', '');
    create_todo_ticket($db, 'Opened a pull request', '');
    $db->exec("UPDATE tickets SET status = 'in_progress' WHERE ticket_key = 'T-2'");
    report_ticket($db, 'T-2', 'done', ['https://github.com/org/repo/pull/2'], '', sample_evidence());
    check(claim_next_ticket($db)['ticket_key'] === 'T-1', 'in review blocked the queue');
    $db->exec("UPDATE tickets SET status = 'todo' WHERE ticket_key = 'T-1'");
    $epoch = row($db, 'T-2')['review_epoch'];
    $early = gmdate('c', review_time_unix($epoch) - 60);
    $later = gmdate('c', review_time_unix($epoch) + 60);
    $comment = static function (string $id, string $body, string $at, string $state = ''): array {
        return [
            'id' => $id,
            'author' => 'ada',
            'body' => $body,
            'created_at' => $at,
            'url' => 'https://github.com/org/repo/pull/2#issuecomment-' . $id,
            'kind' => 'comment',
            'state' => $state,
        ];
    };
    $open = static function (array $comments, string $decision = 'REVIEW_REQUIRED'): array {
        return ['state' => 'OPEN', 'review_decision' => $decision, 'comments' => $comments];
    };
    $savedEarly = review_once($db, fn (string $url): array => $open([$comment('old', 'Already on the pull request', $early)]));
    check($savedEarly === 'T-2 comments saved', 'existing comment was treated as new: ' . $savedEarly);
    check(row($db, 'T-2')['status'] === 'in_review', 'an old comment left review');
    check(str_contains(row($db, 'T-2')['pr_comments'], 'Already on the pull request'), 'old comment was not stored');

    $sentBack = review_once($db, fn (string $url): array => $open([
        $comment('old', 'Already on the pull request', $early),
        $comment('new', 'Please rename the helper.', $later),
    ]));
    check($sentBack === 'T-2 to-do', 'new comment did not send the ticket back: ' . $sentBack);
    $saved = row($db, 'T-2');
    check($saved['status'] === 'todo' && (int) $saved['claim_boost'] > 0, 'review feedback was not put first');
    check($saved['pr_urls'] === 'https://github.com/org/repo/pull/2' && str_contains($saved['pr_comments'], 'Please rename the helper.'), 'comment or pull request was dropped');
    $claimed = claim_next_ticket($db);
    check(is_array($claimed) && $claimed['ticket_key'] === 'T-2', 'older to-do ticket ran before the review feedback');
    $prompt = implode("\n", agent_command([
        'agent_bin' => 'agent',
        'php_binary' => '/usr/local/bin/php',
        'app_root' => '/home/user/ticket-runner',
        'repo_path' => '/home/user/repo',
        'base_branch' => 'main',
        'skill_path' => '/home/user/ticket-runner/docs/skill.md',
        'log_path' => '/tmp/agent.log',
    ], $claimed));
    check(str_contains($prompt, 'Please rename the helper.') && str_contains($prompt, 'https://github.com/org/repo/pull/2'), 'prompt is missing the saved review');
});

test('approval marks the ticket done, a bot comment does not, and a closed pull request needs help', function (): void {
    $db = memory_db();
    create_todo_ticket($db, 'Feature', '');
    claim_next_ticket($db);
    report_ticket($db, 'T-1', 'done', ['https://github.com/org/repo/pull/8'], '', sample_evidence());
    $epoch = row($db, 'T-1')['review_epoch'];
    $later = gmdate('c', review_time_unix($epoch) + 120);
    $bot = review_once($db, fn (string $url): array => [
        'state' => 'OPEN',
        'review_decision' => '',
        'comments' => [[
            'id' => 'bot',
            'author' => 'dependabot[bot]',
            'body' => 'Bump the lockfile',
            'created_at' => $later,
            'url' => 'https://github.com/org/repo/pull/8#issuecomment-bot',
            'kind' => 'comment',
            'state' => '',
            'bot' => true,
        ]],
    ]);
    check($bot === '', 'a bot comment changed the ticket: ' . $bot);
    check(row($db, 'T-1')['status'] === 'in_review' && row($db, 'T-1')['pr_comments'] === '', 'bot comment was stored');

    $approved = review_once($db, fn (string $url): array => [
        'state' => 'OPEN',
        'review_decision' => 'APPROVED',
        'comments' => [[
            'id' => 'ok',
            'author' => 'ada',
            'body' => 'Ship it',
            'created_at' => $later,
            'url' => 'https://github.com/org/repo/pull/8#pullrequestreview-1',
            'kind' => 'review',
            'state' => 'APPROVED',
        ]],
    ]);
    check($approved === 'T-1 done', 'approval did not finish the ticket: ' . $approved);
    $done = row($db, 'T-1');
    check($done['status'] === 'done' && (int) $done['claim_boost'] === 0, 'approved ticket was not done');
    check(str_contains($done['pr_comments'], 'Ship it') && $done['pr_urls'] === 'https://github.com/org/repo/pull/8', 'approval comment was not kept');

    $db->exec("UPDATE tickets SET status = 'in_review', claim_boost = 0 WHERE ticket_key = 'T-1'");
    $closed = review_once($db, fn (string $url): array => ['state' => 'CLOSED', 'review_decision' => '', 'comments' => []]);
    check($closed === 'T-1 need_help', 'closed pull request stayed in review: ' . $closed);
    $blocked = row($db, 'T-1');
    check($blocked['status'] === 'need_help' && str_contains($blocked['help_note'], 'closed without being merged'), 'closed note missing');
    check($blocked['pr_urls'] === 'https://github.com/org/repo/pull/8', 'closed pull request link was cleared');
});

test('a comment after approval does not win, and an unreadable pull request is left alone', function (): void {
    $db = memory_db();
    create_todo_ticket($db, 'Feature', '');
    $db->exec("UPDATE tickets SET status = 'in_review', pr_urls = 'https://github.com/org/repo/pull/4', review_epoch = '2026-11-27T12:00:00+00:00' WHERE ticket_key = 'T-1'");
    $line = review_once($db, fn (string $url): array => [
        'state' => 'MERGED',
        'review_decision' => '',
        'comments' => [[
            'id' => 'late',
            'author' => 'ada',
            'body' => 'Too late',
            'created_at' => '2026-11-27T13:00:00Z',
            'url' => 'https://github.com/org/repo/pull/4#issuecomment-9',
            'kind' => 'comment',
            'state' => '',
        ]],
    ]);
    check($line === 'T-1 done' && row($db, 'T-1')['status'] === 'done', 'a merged pull request with a comment stayed open: ' . $line);

    $db->exec("UPDATE tickets SET status = 'in_review', review_epoch = '2026-11-27T12:00:00+00:00' WHERE ticket_key = 'T-1'");
    $unread = review_once($db, fn (string $url): ?array => null);
    check($unread === 'T-1 unreadable', 'an unreadable pull request was not reported: ' . $unread);
    check(row($db, 'T-1')['status'] === 'in_review', 'an unreadable pull request changed the ticket');
});

test('pull request checks use GH_TOKEN and leave the ticket alone when it is missing', function (): void {
    $previous = getenv('GH_TOKEN');
    $restore = static function () use ($previous): void {
        if ($previous === false) {
            putenv('GH_TOKEN');
        } else {
            putenv('GH_TOKEN=' . $previous);
        }
    };
    try {
        putenv('GH_TOKEN');
        check(gh_token() === '', 'an unset token was accepted');
        putenv('GH_TOKEN=   ');
        check(gh_token() === '', 'a blank token was accepted');
        putenv("GH_TOKEN=ghp_bad\ntoken");
        check(gh_token() === '', 'a token with a newline was accepted');
        putenv('GH_TOKEN=  ghp_exampletoken  ');
        check(gh_token() === 'ghp_exampletoken', 'token was not trimmed');

        putenv('GH_TOKEN=');
        $blank = gh_run('', [PHP_BINARY, '-r', 'echo getenv("GH_TOKEN") === false ? "unset" : "set";']);
        check($blank['code'] === 0 && $blank['stdout'] === 'unset', 'blank token was forwarded: ' . $blank['stdout'] . ' ' . $blank['stderr']);

        putenv('GH_TOKEN=ghp_exampletoken');
        $set = gh_run('', [PHP_BINARY, '-r', 'echo getenv("GH_TOKEN");']);
        check($set['code'] === 0 && $set['stdout'] === 'ghp_exampletoken', 'token was not passed to gh');
        $leaked = false;
        try {
            gh_fail(['code' => 1, 'stdout' => '', 'stderr' => 'denied ghp_exampletoken'], 'Could not read the pull request');
        } catch (RuntimeException $e) {
            $leaked = str_contains($e->getMessage(), 'ghp_exampletoken');
            check(str_contains($e->getMessage(), 'Could not read the pull request'), 'error lost its reason');
        }
        check($leaked === false, 'token leaked in the error');

        $db = memory_db();
        create_todo_ticket($db, 'Feature', '');
        $db->exec("UPDATE tickets SET status = 'in_review', pr_urls = 'https://github.com/org/repo/pull/4', review_epoch = '2026-11-27T12:00:00+00:00' WHERE ticket_key = 'T-1'");
        putenv('GH_TOKEN');
        $missing = review_once($db);
        check($missing === 'T-1 unreadable', 'missing token was not reported: ' . $missing);
        check(row($db, 'T-1')['status'] === 'in_review', 'a missing token changed the ticket');

        $shell = agent_shell([
            'agent_bin' => 'agent',
            'php_binary' => '/usr/local/bin/php',
            'app_root' => '/home/user/ticket-runner',
            'repo_path' => '/home/user/repo',
            'base_branch' => 'main',
            'skill_path' => '/home/user/ticket-runner/docs/skill.md',
            'log_path' => '/home/user/ticket-runner/data/agent.log',
            'project_skill' => '',
        ], ['ticket_key' => 'T-1', 'summary' => 's', 'description' => '', 'help_note' => '']);
        check(str_contains($shell, 'env -u GH_TOKEN'), 'agent shell still receives GH_TOKEN');
        check(!str_contains($shell, 'ghp_exampletoken'), 'token was written into the agent command');
    } finally {
        $restore();
    }
});

test('github review payload keeps human comments and drops bots', function (): void {
    $snapshot = review_snapshot_from_github([
        'state' => 'open',
        'reviewDecision' => 'CHANGES_REQUESTED',
        'comments' => [
            [
                'id' => 'IC1',
                'author' => ['login' => 'ada'],
                'body' => 'rename it',
                'createdAt' => '2026-11-27T18:00:00Z',
                'url' => 'https://github.com/org/repo/pull/1#issuecomment-1',
            ],
            [
                'id' => 'IC2',
                'author' => ['login' => 'dependabot[bot]', 'type' => 'Bot'],
                'body' => 'bump',
                'createdAt' => '2026-11-27T18:01:00Z',
                'url' => 'https://github.com/org/repo/pull/1#issuecomment-2',
            ],
        ],
        'reviews' => [[
            'id' => 'R1',
            'author' => ['login' => 'ada'],
            'body' => '',
            'submittedAt' => '2026-11-27T18:02:00Z',
            'state' => 'CHANGES_REQUESTED',
        ]],
    ], [[
        'id' => 9,
        'user' => ['login' => 'ada', 'type' => 'User'],
        'body' => 'this line',
        'created_at' => '2026-11-27T18:03:00Z',
        'html_url' => 'https://github.com/org/repo/pull/1#discussion_r9',
    ]]);
    $ids = array_column($snapshot['comments'], 'id');
    check($snapshot['state'] === 'OPEN' && $snapshot['review_decision'] === 'CHANGES_REQUESTED', 'snapshot state');
    check($ids === ['IC1', 'R1', 'inline:9'], 'comments were ' . implode(',', $ids));
    check($snapshot['comments'][1]['body'] === 'Changes requested.', 'empty change request was dropped');
    check(gh_pr_inline_comments_command('gh', 'https://github.com/org/repo/pull/4') === ['gh', 'api', '--paginate', 'repos/org/repo/pulls/4/comments'], 'inline comment command');
});

test('import leaves an in-review work item alone', function (): void {
    $db = memory_db();
    import_work_items($db, sample_work_items());
    $db->exec("UPDATE tickets SET status = 'in_review', pr_comments = '[{\"id\":\"c\"}]' WHERE ticket_key = 'WI-001'");
    $again = import_work_items($db, sample_work_items());
    check(($again['skipped']['WI-001'] ?? '') === 'in_review', 'in review item was not left alone');
    check(row($db, 'WI-001')['pr_comments'] === '[{"id":"c"}]', 'import cleared saved comments');
});

test('a project has its own board, skills, and knowledge hub', function (): void {
    $db = memory_db();
    $dir = sys_get_temp_dir() . '/ticket-runner-project-' . getmypid();
    $storage = sys_get_temp_dir() . '/ticket-runner-project-docs-' . getmypid();
    mkdir($dir, 0700, true);
    $dir = realpath($dir);
    putenv('PROJECT_STORAGE=' . $storage);
    try {
        $project = create_project($db, 'Audit', $dir, 'main', '.cursor/skills/audit/SKILL.md', 'A');
        $id = (int) $project['id'];
        check($project['directory'] === $dir && $project['key_prefix'] === 'A', 'project fields');
        $docs = list_project_documents($db, $id);
        $roles = array_column($docs, 'role');
        check(in_array('skill', $roles, true) && in_array('knowledge', $roles, true), 'starter documents missing');
        save_project_document($db, $id, 0, 'knowledge', 'Architecture', "The sandbox is the trust boundary.\n");
        $files = materialize_project_documents($db, $id);
        $arch = '';
        foreach ($files as $file) {
            if ($file['title'] === 'Architecture') {
                $arch = $file['path'];
            }
        }
        check($arch !== '' && is_file($arch) && str_contains((string) file_get_contents($arch), 'trust boundary'), 'knowledge file was not written');
        create_todo_ticket($db, 'On the project', '', 'A', $id);
        create_todo_ticket($db, 'Outside', '');
        $keys = array_map(fn (array $row): string => (string) $row['ticket_key'], list_tickets($db, $id));
        check($keys === ['A-1'], 'board was not limited to the project: ' . implode(',', $keys));
        $text = implode("\n", agent_command(agent_config_for_project($db, project_by_id($db, $id)), [
            'ticket_key' => 'A-1',
            'summary' => 'On the project',
            'description' => '',
            'help_note' => '',
        ]));
        check(str_contains($text, 'Knowledge hub') && str_contains($text, 'Architecture') && str_contains($text, $dir), 'agent prompt is missing the project');
        check(str_contains($text, '.cursor/skills/audit/SKILL.md'), 'checkout skill missing');
        $second = create_project($db, 'Other', $dir, 'develop', '', 'B');
        import_work_items($db, sample_work_items(), (int) $second['id']);
        check(list_epics($db, (int) $second['id'])['E01']['name'] === 'Foundations', 'import did not stay on the project');
        check(list_epics($db, $id) === [], 'import leaked epics onto the other project');
    } finally {
        putenv('PROJECT_STORAGE');
        exec('rm -rf ' . escapeshellarg($storage));
        exec('rm -rf ' . escapeshellarg($dir));
    }
});

test('cypress: a project stores an outside Cypress directory, and an edit without it keeps it', function (): void {
    $db = memory_db();
    $base = sys_get_temp_dir() . '/ticket-runner-cy-' . getmypid();
    $storage = $base . '-docs';
    mkdir($base . '/app/inner', 0700, true);
    mkdir($base . '/app-cypress', 0700, true);
    $app = realpath($base . '/app');
    $cy = realpath($base . '/app-cypress');
    putenv('PROJECT_STORAGE=' . $storage);
    try {
        $project = create_project($db, 'App', $app, 'main', '', 'C', false, $cy . '/');
        check($project['cypress_directory'] === $cy, 'cypress directory not stored: ' . $project['cypress_directory']);
        update_project($db, (int) $project['id'], 'App', $app, 'main', '', 'C');
        check(project_by_id($db, (int) $project['id'])['cypress_directory'] === $cy, 'edit without the field cleared it');
        update_project($db, (int) $project['id'], 'App', $app, 'main', '', 'C', '');
        check(project_by_id($db, (int) $project['id'])['cypress_directory'] === '', 'empty field did not turn Cypress off');
        foreach ([$base . '/missing', $app . '/inner', $app] as $bad) {
            try {
                update_project($db, (int) $project['id'], 'App', $app, 'main', '', 'C', $bad);
                throw new RuntimeException('accepted ' . $bad);
            } catch (InvalidArgumentException) {
            }
        }
        update_project($db, (int) $project['id'], 'App', $app, 'main', '', 'C', $cy);
        $config = agent_config_for_project($db, project_by_id($db, (int) $project['id']));
        $argv = agent_command($config, ['ticket_key' => 'C-1', 'summary' => 'Filter', 'description' => '', 'help_note' => '']);
        $text = implode("\n", $argv);
        $i = array_search($cy, $argv, true);
        check($i !== false && $argv[$i - 1] === '--add-dir' && $i < array_search('-p', $argv, true), 'cypress dir not added before the prompt');
        check(str_contains($text, 'Before you change application code, write Cypress specs from the ticket'), 'requirements-first rule missing');
        check(str_contains($text, 'They must fail for the new behaviour'), 'must-fail-first rule missing');
        check(str_contains($text, '--cypress-cmd') && str_contains($text, '--cypress-skip'), 'cypress report lines missing');
        update_project($db, (int) $project['id'], 'App', $app, 'main', '', 'C', '');
        $off = implode("\n", agent_command(agent_config_for_project($db, project_by_id($db, (int) $project['id'])), ['ticket_key' => 'C-1', 'summary' => 'Filter', 'description' => '', 'help_note' => '']));
        check(!str_contains($off, 'Cypress') && !str_contains($off, '--cypress'), 'cypress text present while off');
    } finally {
        putenv('PROJECT_STORAGE');
        exec('rm -rf ' . escapeshellarg($base) . ' ' . escapeshellarg($storage));
    }
});

test('cypress: report arguments are checked against the project', function (): void {
    $pr = 'https://github.com/o/app-cypress/pull/3';
    check(cypress_report_problems('', '', '', '') === [], 'no cypress project should need nothing');
    check(count(cypress_report_problems('', 'npx cypress run', '', $pr)) === 1, 'cypress args accepted without a cypress directory');
    check(count(cypress_report_problems('/cy', '', '', '')) === 1, 'missing cypress outcome accepted');
    check(count(cypress_report_problems('/cy', 'npx cypress run', 'no ui here at all', '')) === 1, 'both cmd and skip accepted');
    check(count(cypress_report_problems('/cy', 'npx cypress run', '', '')) === 1, 'cmd without cypress pr accepted');
    check(count(cypress_report_problems('/cy', 'echo ok', '', $pr)) === 1, 'fake command accepted');
    check(count(cypress_report_problems('/cy', 'npx cypress run', '', 'https://gitlab.com/x/y/-/merge_requests/1')) === 1, 'unknown host pr accepted');
    check(cypress_report_problems('/cy', 'npx cypress run', '', 'https://bitbucket.org/x/y/pull-requests/1') === [], 'bitbucket cypress pr rejected');
    check(count(cypress_report_problems('/cy', '', 'no', '')) === 1, 'reason too short accepted');
    check(count(cypress_report_problems('/cy', '', 'Only changes an email template.', $pr)) === 1, 'skip with a pr accepted');
    check(cypress_report_problems('/cy', '', 'Only changes an email template.', '') === [], 'valid skip rejected');
    check(cypress_report_problems('/cy', 'npx cypress run', '', $pr, fn (string $u): array => ['state' => 'OPEN']) === [], 'valid run rejected');
    check(count(cypress_report_problems('/cy', 'npx cypress run', '', $pr, fn (string $u): array => ['state' => 'CLOSED'])) === 1, 'closed pr accepted');
    check(count(cypress_report_problems('/cy', 'npx cypress run', '', $pr, fn (string $u): ?array => null)) === 1, 'unknown pr accepted');
    $args = parse_report_args(['report.php', '--key', 'C-1', '--status', 'done', '--pr', 'https://github.com/o/app/pull/1',
        '--test-cmd', 'php tests/run.php', '--cypress-cmd', 'npx cypress run', '--cypress-pr', $pr]);
    check($args['cypress_cmd'] === 'npx cypress run' && $args['cypress_pr'] === $pr && $args['cypress_skip'] === '', 'cypress args not parsed');
});

test('cypress: a passing run and a skip are stored in the evidence, a failing run is not done', function (): void {
    $dir = sys_get_temp_dir() . '/ticket-runner-cy-run-' . getmypid();
    mkdir($dir, 0700, true);
    try {
        $ok = finish_evidence('php -r "echo 3;"', capture_command($dir, 'php -r "echo 3;"', 30));
        $text = cypress_run_evidence($dir, $ok);
        check(str_starts_with($text, 'Cypress (' . $dir . ')') && str_contains($text, 'Result: exit 0'), 'run evidence wrong');
        try {
            finish_evidence('php -r "exit(2);"', capture_command($dir, 'php -r "exit(2);"', 30));
            throw new RuntimeException('failing cypress run accepted');
        } catch (RuntimeException $e) {
            check(str_starts_with($e->getMessage(), 'Tests failed.'), 'unexpected failure: ' . $e->getMessage());
        }
        check(cypress_skip_evidence(' Only an email. ') === "Cypress: skipped\nReason: Only an email.", 'skip evidence wrong');
    } finally {
        exec('rm -rf ' . escapeshellarg($dir));
    }
});

function sample_with_requirements(): array
{
    $doc = sample_work_items();
    $doc['requirements'] = [
        'FR-REG-04' => ['text' => 'One shared behaviour per legacy difference.', 'kind' => 'functional', 'priority' => 'must'],
        'NFR-SEC-01' => ['text' => 'Passwords are hashed with argon2id.', 'kind' => 'non-functional'],
        'TR-01' => ['text' => 'Every legacy action has a decision.', 'kind' => 'transition'],
    ];
    $doc['work_items'][0]['requirements'] = ['FR-REG-04', 'NFR-SEC-01'];
    $doc['work_items'][0]['acceptance_criteria'][0]['covers'] = ['FR-REG-04'];
    $doc['work_items'][1]['requirements'] = ['FR-REG-04'];
    $doc['work_items'][1]['acceptance_criteria'][0]['covers'] = ['FR-REG-04'];
    return $doc;
}

test('requirements: ids are checked against the catalogue and the item', function (): void {
    check(work_items_problems(sample_with_requirements()) === [], 'valid document rejected: ' . implode(' ', work_items_problems(sample_with_requirements())));
    $doc = sample_with_requirements();
    $doc['work_items'][0]['requirements'][] = 'FR-XXX-99';
    check(str_contains(implode(' ', work_items_problems($doc)), 'FR-XXX-99, which is not in the requirements list'), 'unknown requirement accepted');
    $doc = sample_with_requirements();
    $doc['work_items'][1]['acceptance_criteria'][0]['covers'] = ['NFR-SEC-01'];
    check(str_contains(implode(' ', work_items_problems($doc)), "covers NFR-SEC-01, which is not one of the item's requirements"), 'cover outside the item accepted');
    $doc = sample_with_requirements();
    $doc['requirements']['bad id'] = ['text' => 'x'];
    check(work_items_problems($doc) !== [], 'bad catalogue id accepted');
    check(work_items_problems(sample_work_items()) === [], 'a document without requirements must still import');
});

test('requirements: the agent sees them, the criteria name them, and the pull request must cover them', function (): void {
    $db = memory_db();
    import_work_items($db, sample_with_requirements());
    $ticket = row($db, 'WI-001');
    $block = work_item_prompt_block(ticket_spec($ticket), null, work_item_meta($db));
    check(str_contains($block, '- FR-REG-04: One shared behaviour per legacy difference.'), 'requirement text missing from prompt');
    check(str_contains($block, '- NFR-SEC-01: Passwords are hashed with argon2id.'), 'second requirement missing');
    check(str_contains($block, '- AC-1 (proves FR-REG-04): '), 'criterion link missing');
    check(str_contains($block, '`## Requirements`'), 'PR section rule missing');
    check(ticket_requirement_ids($ticket) === ['FR-REG-04', 'NFR-SEC-01'], 'ticket requirement ids');
    $ok = "## Requirements\n- FR-REG-04: done via settings, AC-1\n- NFR-SEC-01: argon2id, AC-2\n\n## Testing\nphp t";
    check(requirement_body_problems(['FR-REG-04', 'NFR-SEC-01'], [$ok]) === [], 'complete section rejected');
    $outside = "## Requirements\n- FR-REG-04\n\n## Testing\nNFR-SEC-01 mentioned elsewhere";
    check(str_contains(implode(' ', requirement_body_problems(['FR-REG-04', 'NFR-SEC-01'], [$outside])), 'Missing: NFR-SEC-01'), 'id outside the section counted');
    check(requirement_body_problems(['FR-REG-04'], ['no section']) !== [], 'missing section accepted');
    check(requirement_body_problems([], ['anything']) === [], 'ticket without requirements must pass');
    $lookup = fn (string $u): array => ['state' => 'OPEN', 'body' => "## Testing\nphp tests/run.php\n\n## Acceptance criteria\nAC-1 AC-2\n"];
    check(str_contains(implode(' ', pull_request_problems(['https://github.com/o/r/pull/1'], 'php tests/run.php', $lookup, ['AC-1', 'AC-2'], ['FR-REG-04'])), '## Requirements'), 'report check ignores requirements');
});

test('requirements: coverage rolls tickets up per requirement', function (): void {
    $db = memory_db();
    $doc = sample_with_requirements();
    import_work_items($db, $doc);
    $tickets = $db->query('SELECT ticket_key, status, spec FROM tickets')->fetchAll(PDO::FETCH_ASSOC);
    $cov = requirement_coverage(json_decode(work_item_meta($db)['requirements'], true), $tickets);
    check($cov['TR-01']['state'] === 'none' && $cov['TR-01']['tickets'] === [], 'uncovered requirement wrong');
    check($cov['FR-REG-04']['state'] === 'todo' && count($cov['FR-REG-04']['tickets']) === 2, 'todo rollup wrong');
    check($cov['NFR-SEC-01']['tickets'][0]['criteria'] === [], 'unproved requirement should have no criteria');
    $db->exec("UPDATE tickets SET status = 'done' WHERE ticket_key = 'WI-001'");
    $tickets = $db->query('SELECT ticket_key, status, spec FROM tickets')->fetchAll(PDO::FETCH_ASSOC);
    $cov = requirement_coverage(json_decode(work_item_meta($db)['requirements'], true), $tickets);
    check($cov['NFR-SEC-01']['state'] === 'done', 'single done ticket should finish the requirement');
    check($cov['FR-REG-04']['state'] === 'in_progress', 'half done should be in progress: ' . $cov['FR-REG-04']['state']);
    $db->exec("UPDATE tickets SET status = 'in_review' WHERE ticket_key = 'WI-002'");
    $tickets = $db->query('SELECT ticket_key, status, spec FROM tickets')->fetchAll(PDO::FETCH_ASSOC);
    $cov = requirement_coverage(json_decode(work_item_meta($db)['requirements'], true), $tickets);
    check($cov['FR-REG-04']['state'] === 'in_progress', 'done plus review is still in progress');
});

function forge_temp_checkout(string $name, string $origin): string
{
    $dir = sys_get_temp_dir() . '/ticket-runner-forge-' . getmypid() . '-' . $name;
    exec('rm -rf ' . escapeshellarg($dir) . ' && mkdir -p ' . escapeshellarg($dir) . ' && git -C ' . escapeshellarg($dir) . ' init -q && git -C ' . escapeshellarg($dir) . ' remote add origin ' . escapeshellarg($origin));
    return $dir;
}

test('forge: the host and the credentials come from each origin URL', function (): void {
    check(forge_kind('https://x-token-auth:abc@bitbucket.org/smg/app.git') === 'bitbucket', 'bitbucket remote');
    check(forge_kind('git@github.com:o/r.git') === 'github', 'github ssh remote');
    check(forge_kind('https://bitbucket.org/smg/app/pull-requests/7') === 'bitbucket', 'bitbucket pr');
    check(forge_kind('https://gitlab.com/o/r.git') === '', 'unknown host');
    check(bb_auth_from_remote('https://x-token-auth:tok%2Fen@bitbucket.org/smg/app.git') === 'Bearer tok/en', 'access token');
    check(bb_auth_from_remote('https://ali:app-pass@bitbucket.org/smg/app.git') === 'Basic ' . base64_encode('ali:app-pass'), 'app password');
    check(bb_auth_from_remote('https://ali@bitbucket.org/smg/app.git') === null && bb_auth_from_remote('git@bitbucket.org:smg/app.git') === null, 'no credentials');
    check(forge_github_token('https://x-access-token:ghs_1@github.com/o/r.git') === 'ghs_1', 'github x-access-token');
    check(forge_github_token('https://ghp_2@github.com/o/r.git') === 'ghp_2', 'github token as user');
    check(forge_github_token('git@github.com:o/r.git') === '', 'ssh has no token');
    check(forge_redact('fatal: https://x-token-auth:SECRET@bitbucket.org/smg/app.git denied') === 'fatal: https://bitbucket.org/smg/app.git denied', 'token not redacted');
    check(bb_parse_pr_url('https://bitbucket.org/smg/app/pull-requests/12/overview') === ['smg', 'app', 12], 'bitbucket pr with suffix');
    check(forge_pr_number('https://bitbucket.org/smg/app/pull-requests/12') === 12 && forge_pr_number('https://github.com/o/r/pull/3') === 3, 'pr numbers');
});

test('forge: a token in a GitHub origin is used for gh, then GH_TOKEN again', function (): void {
    $previous = getenv('GH_TOKEN');
    putenv('GH_TOKEN=ghp_env');
    try {
        $inside = forge_with_github_token('https://x-access-token:ghs_repo@github.com/o/r.git', fn (): string => gh_token());
        check($inside === 'ghs_repo', 'origin token not used: ' . $inside);
        check(gh_token() === 'ghp_env', 'token override leaked out');
        check(forge_with_github_token('git@github.com:o/r.git', fn (): string => gh_token()) === 'ghp_env', 'GH_TOKEN fallback missing');
    } finally {
        $previous === false ? putenv('GH_TOKEN') : putenv('GH_TOKEN=' . $previous);
    }
});

test('forge: each pull request is read with the checkout it belongs to', function (): void {
    $app = forge_temp_checkout('app', 'https://x-token-auth:APPTOKEN@bitbucket.org/smg/app.git');
    $cy = forge_temp_checkout('cy', 'https://x-token-auth:CYTOKEN@bitbucket.org/smg/app-cypress.git');
    $bare = forge_temp_checkout('bare', 'https://bitbucket.org/smg/other.git');
    try {
        check(forge_checkout_for_pr('https://bitbucket.org/SMG/App-Cypress/pull-requests/2', [$app, $cy]) === $cy, 'cypress checkout not matched');
        check(forge_checkout_for_pr('https://github.com/smg/app/pull/2', [$app, $cy]) === null, 'other host matched');
        check(forge_checkout_problem($app) === '', 'good checkout flagged');
        check(str_contains(forge_checkout_problem($bare), 'without a token'), 'missing token not flagged');
        $seen = [];
        $http = function (string $method, string $url, string $auth, ?array $payload) use (&$seen): array {
            $seen[] = $method . ' ' . $url . ' ' . $auth;
            return [200, ['state' => 'OPEN', 'description' => "## Testing\nnpx cypress run"]];
        };
        $found = forge_pr_lookup('https://bitbucket.org/smg/app-cypress/pull-requests/2', [$app, $cy], $http);
        check($found === ['state' => 'OPEN', 'body' => "## Testing\nnpx cypress run"], 'lookup result wrong');
        check($seen === ['GET https://api.bitbucket.org/2.0/repositories/smg/app-cypress/pullrequests/2 Bearer CYTOKEN'], 'wrong request or token: ' . implode(' | ', $seen));
        check(forge_pr_lookup('https://bitbucket.org/smg/other/pull-requests/1', [$bare], $http) === null, 'read without a token');
    } finally {
        exec('rm -rf ' . escapeshellarg($app) . ' ' . escapeshellarg($cy) . ' ' . escapeshellarg($bare));
    }
});

test('forge: a Bitbucket review becomes the same snapshot as a GitHub one', function (): void {
    $pages = [
        '/pullrequests/5' => [200, ['state' => 'OPEN', 'participants' => [
            ['role' => 'REVIEWER', 'approved' => true, 'state' => 'approved', 'user' => ['display_name' => 'Sara', 'account_id' => 'a1']],
        ]]],
        '/pullrequests/5/comments?pagelen=100' => [200, ['values' => [
            ['id' => 11, 'content' => ['raw' => 'Rename this column.'], 'created_on' => '2026-12-09T10:00:00+00:00', 'user' => ['display_name' => 'Sara', 'type' => 'user'], 'inline' => ['path' => 'app/x.py'], 'links' => ['html' => ['href' => 'https://bitbucket.org/smg/app/pull-requests/5#comment-11']]],
            ['id' => 12, 'content' => ['raw' => 'Build passed'], 'created_on' => '2026-12-09T10:01:00+00:00', 'user' => ['display_name' => 'CI', 'type' => 'app_user']],
            ['id' => 13, 'content' => ['raw' => 'gone'], 'deleted' => true, 'created_on' => '2026-12-09T10:02:00+00:00', 'user' => ['display_name' => 'Sara']],
        ], 'next' => 'https://api.bitbucket.org/2.0/repositories/smg/app/pullrequests/5/comments?page=2']],
        '/pullrequests/5/comments?page=2' => [200, ['values' => [
            ['id' => 14, 'content' => ['raw' => 'And add a test.'], 'created_on' => '2026-12-09T10:03:00+00:00', 'user' => ['display_name' => 'Omar']],
        ]]],
    ];
    $http = function (string $method, string $url, string $auth, ?array $payload) use (&$pages): array {
        $key = substr($url, strlen('https://api.bitbucket.org/2.0/repositories/smg/app'));
        return $pages[$key] ?? [404, null];
    };
    $client = bb_client('Bearer t', $http);
    $snap = bb_review_snapshot($client, 'https://bitbucket.org/smg/app/pull-requests/5');
    check($snap['state'] === 'OPEN' && $snap['review_decision'] === 'APPROVED', 'approval not read');
    check(array_column($snap['comments'], 'id') === ['inline:11', '14'], 'comments wrong: ' . json_encode(array_column($snap['comments'], 'id')));
    check($snap['comments'][0]['kind'] === 'inline' && $snap['comments'][0]['author'] === 'Sara', 'inline comment shape');
    check(review_pull_accepted($snap), 'approved bitbucket pr not accepted');

    $pages['/pullrequests/5'] = [200, ['state' => 'OPEN', 'participants' => [
        ['approved' => true, 'state' => 'approved', 'user' => ['display_name' => 'Sara']],
        ['approved' => false, 'state' => 'changes_requested', 'participated_on' => '2026-12-09T11:00:00+00:00', 'user' => ['display_name' => 'Omar', 'account_id' => 'o2']],
    ]]];
    $snap = bb_review_snapshot($client, 'https://bitbucket.org/smg/app/pull-requests/5');
    check($snap['review_decision'] === 'CHANGES_REQUESTED' && !review_pull_accepted($snap), 'changes requested still accepted');
    $verdict = review_verdict('2026-12-09T09:00:00+00:00', [], [$snap]);
    check($verdict['action'] === 'todo', 'changes requested did not send the ticket back: ' . $verdict['action']);
    $pages['/pullrequests/5'] = [200, ['state' => 'DECLINED']];
    check(bb_review_snapshot($client, 'https://bitbucket.org/smg/app/pull-requests/5')['state'] === 'CLOSED', 'declined is not closed');
    try {
        $client('GET', 'https://evil.example/steal');
        throw new RuntimeException('credentials sent to another host');
    } catch (RuntimeException $e) {
        check(str_contains($e->getMessage(), 'another host'), $e->getMessage());
    }
});

test('forge: pr.php refuses a checkout whose origin has no token, without printing the URL', function (): void {
    $dir = forge_temp_checkout('pr', 'https://ali@bitbucket.org/smg/app.git');
    try {
        $out = [];
        exec('cd ' . escapeshellarg($dir) . ' && ' . escapeshellarg(PHP_BINARY) . ' ' . escapeshellarg(dirname(__DIR__) . '/bin/pr.php') . ' list --base main --head T-1 2>&1', $out, $code);
        $text = implode("\n", $out);
        check($code === 1 && str_contains($text, 'Bitbucket origin without a token'), 'unexpected: ' . $text);
    } finally {
        exec('rm -rf ' . escapeshellarg($dir));
    }
});

test('style page: optional, stored per project, written out and named in the prompt', function (): void {
    $db = memory_db();
    $dir = sys_get_temp_dir() . '/ticket-runner-style-' . getmypid();
    $storage = sys_get_temp_dir() . '/ticket-runner-style-docs-' . getmypid();
    mkdir($dir, 0700, true);
    $dir = realpath($dir);
    putenv('PROJECT_STORAGE=' . $storage);
    try {
        $id = (int) create_project($db, 'Shop', $dir, 'main', '', 'S')['id'];
        $ticket = ['ticket_key' => 'S-1', 'summary' => 'A screen', 'description' => '', 'help_note' => ''];
        $config = agent_config_for_project($db, project_by_id($db, $id));
        check($config['style_path'] === '', 'a project without a style page got one');
        check(!str_contains(implode("\n", agent_command($config, $ticket)), 'Style page:'), 'prompt names a missing style page');
        save_project_style($db, $id, "<!DOCTYPE html><p>Buttons are green.</p>\r\n");
        $config = agent_config_for_project($db, project_by_id($db, $id));
        check($config['style_path'] === project_style_path($id) && str_contains((string) file_get_contents($config['style_path']), 'Buttons are green.'), 'style page not written');
        $text = implode("\n", agent_command($config, $ticket));
        check(str_contains($text, 'Style page: ' . project_style_path($id)) && str_contains($text, 'need_help') && str_contains($text, 'are shared'), 'prompt is missing the style page');
        save_project_style($db, $id, "  \n");
        check(project_style($db, $id) === '' && !is_file(project_style_path($id)), 'empty save did not remove the style page');
    } finally {
        putenv('PROJECT_STORAGE');
        exec('rm -rf ' . escapeshellarg($dir) . ' ' . escapeshellarg($storage));
    }
});

test('add ticket: the full form saves requirements and what each criterion proves, and edits keep them', function (): void {
    $db = memory_db();
    $dir = sys_get_temp_dir() . '/ticket-runner-addform-' . getmypid();
    mkdir($dir, 0700, true);
    try {
        $id = (int) create_project($db, 'Shop', (string) realpath($dir), 'main', '', 'S')['id'];
        $db->prepare('INSERT INTO work_item_meta (project_id, meta_key, value) VALUES (:p, "requirements", :v)')->execute([
            'p' => $id,
            'v' => json_encode(['FR-REG-04' => ['text' => 'Register a customer'], 'NFR-SEC-01' => ['text' => 'Encrypt at rest']]),
        ]);
        $post = [
            'summary' => 'Customer form', 'description' => 'Build it.', 'requirements' => "fr-reg-04\nNFR-SEC-01",
            'ac_id' => ['AC-1', ''], 'ac_criterion' => ['Saves a customer', ''], 'ac_verification' => ['Cypress', ''],
            'ac_threshold' => ['passes', ''], 'ac_covers' => ['FR-REG-04', ''],
        ];
        $key = create_ticket_from_form($db, ticket_input_from_post($post), 'S', $id);
        $row = load_ticket($db, $key);
        $spec = ticket_spec($row);
        check($row['status'] === 'todo' && $row['summary'] === 'Customer form', 'ticket not created');
        check(item_requirement_ids($spec) === ['FR-REG-04', 'NFR-SEC-01'], 'requirements not saved');
        check(criterion_covers($spec['acceptance_criteria'][0]) === ['FR-REG-04'], 'covers not saved');
        $input = ticket_input_from_row($row);
        check($input['criteria'][0]['covers'] === 'FR-REG-04', 'covers not shown in the editor');
        save_ticket_edit($db, $key, $input);
        check(criterion_covers(ticket_spec(load_ticket($db, $key))['acceptance_criteria'][0]) === ['FR-REG-04'], 'editing dropped covers');
        $count = (int) $db->query('SELECT COUNT(*) FROM tickets')->fetchColumn();
        foreach ([['requirements' => 'FR-NOPE-01'], ['ac_covers' => ['NFR-OPS-09', '']]] as $bad) {
            try {
                create_ticket_from_form($db, ticket_input_from_post(array_merge($post, $bad)), 'S', $id);
                check(false, 'bad input was accepted');
            } catch (InvalidArgumentException) {
            }
        }
        check((int) $db->query('SELECT COUNT(*) FROM tickets')->fetchColumn() === $count, 'a refused form left a ticket behind');
    } finally {
        exec('rm -rf ' . escapeshellarg($dir));
    }
});


/** A project with the sample backlog and requirements, its storage and drafts in a temp folder. */
function draft_fixture(string $name): array
{
    $base = sys_get_temp_dir() . '/ticket-runner-' . $name . '-' . getmypid();
    exec('rm -rf ' . escapeshellarg($base));
    mkdir($base . '/repo', 0700, true);
    putenv('PROJECT_STORAGE=' . $base . '/storage');
    putenv('DRAFTS_DIR=' . $base . '/drafts');
    $db = memory_db();
    $id = (int) create_project($db, 'Shop', (string) realpath($base . '/repo'), 'main', '', 'S')['id'];
    import_work_items($db, sample_with_requirements(), $id);
    return [$db, $id, $base];
}

function draft_fixture_end(string $base): void
{
    putenv('PROJECT_STORAGE');
    putenv('DRAFTS_DIR');
    putenv('AGENT_BIN');
    putenv('FAKE_DRAFT_ANSWER');
    exec('rm -rf ' . escapeshellarg($base));
}

function sample_draft_answer(): array
{
    return [
        'summary' => 'TR-01 fits Scaffold; NFR-OPS-01 needs its own ticket.',
        'links' => [[
            'ticket' => 'WI-001',
            'requirements' => ['TR-01'],
            'criteria' => [['id' => 'AC-2', 'covers' => ['TR-01']]],
            'reason' => 'The scaffold already lists every legacy action.',
        ]],
        'tickets' => [[
            'title' => 'Uptime alerting',
            'description' => 'Alert when the service is down.',
            'epic' => 'E01', 'phase' => 1, 'priority' => 'should', 'estimate_days' => 2,
            'depends_on' => ['WI-001'],
            'goal' => 'Someone hears within a minute.',
            'context' => ['short_name' => 'Alerts', 'why' => 'Outages go unseen.', 'provides' => 'A pager hook.', 'terms' => []],
            'scope' => ['in' => ['Health check', 'Pager'], 'out' => ['Dashboards']],
            'deliverables' => ['alerting.yml'],
            'decisions' => ['Use the existing health route.'],
            'done_looks_like' => ['A stopped service pages.'],
            'human_checks' => [],
            'requirements' => ['NFR-OPS-01'],
            'acceptance_criteria' => [['id' => 'AC-1', 'criterion' => 'Given the service stops, a page is sent.', 'verification' => 'integration', 'threshold' => 'within 60 s', 'covers' => ['NFR-OPS-01']]],
        ]],
    ];
}

test('requirement catalogue: add with a generated or typed id, edit, and delete only when unused', function (): void {
    [$db, $id, $base] = draft_fixture('reqcat');
    try {
        $first = add_requirement($db, $id, ['kind' => 'functional', 'area' => 'rsk', 'text' => 'Score a risk.', 'priority' => 'must']);
        $second = add_requirement($db, $id, ['kind' => 'functional', 'area' => 'RSK', 'text' => 'Review a risk.']);
        $nfr = add_requirement($db, $id, ['kind' => 'non-functional', 'text' => 'Fast.']);
        check([$first, $second, $nfr] === ['FR-RSK-01', 'FR-RSK-02', 'NFR-01'], 'generated ids: ' . implode(' ', [$first, $second, $nfr]));
        check(add_requirement($db, $id, ['id' => 'con-law-03', 'kind' => 'constraint', 'text' => 'Ontario OHSA.']) === 'CON-LAW-03', 'typed id not upper-cased');
        $catalogue = requirement_catalogue($db, $id);
        check($catalogue['FR-RSK-01']['kind'] === 'functional' && $catalogue['FR-RSK-01']['priority'] === 'must' && $catalogue['FR-RSK-01']['origin'] === 'board', 'fields not stored');
        foreach ([
            ['id' => 'FR-REG-04', 'kind' => 'functional', 'text' => 'dup'],
            ['kind' => 'wish', 'text' => 'x'],
            ['kind' => 'functional', 'text' => ''],
            ['id' => 'bad id', 'kind' => 'functional', 'text' => 'x'],
            ['kind' => 'functional', 'text' => 'x', 'priority' => 'urgent'],
        ] as $bad) {
            try {
                add_requirement($db, $id, $bad);
                check(false, 'bad requirement accepted: ' . json_encode($bad));
            } catch (InvalidArgumentException) {
            }
        }
        update_requirement($db, $id, 'FR-RSK-01', ['kind' => 'business', 'text' => 'Score every risk.', 'priority' => 'should', 'source' => 'Client call']);
        $req = requirement_catalogue($db, $id)['FR-RSK-01'];
        check($req['kind'] === 'business' && $req['text'] === 'Score every risk.' && $req['source'] === 'Client call' && $req['origin'] === 'board', 'edit not stored');
        update_requirement($db, $id, 'NFR-SEC-01', ['kind' => 'non-functional', 'text' => 'Argon2id.']);
        try {
            delete_requirement($db, $id, 'FR-REG-04');
            check(false, 'deleted a requirement a ticket delivers');
        } catch (InvalidArgumentException $e) {
            check(str_contains($e->getMessage(), 'WI-001'), 'refusal does not name the ticket');
        }
        delete_requirement($db, $id, 'NFR-01');
        check(!isset(requirement_catalogue($db, $id)['NFR-01']), 'delete did nothing');
        queue_draft($db, $id, ['FR-RSK-02'], '');
        try {
            delete_requirement($db, $id, 'FR-RSK-02');
            check(false, 'deleted a requirement in an open draft');
        } catch (InvalidArgumentException) {
        }
        import_work_items($db, sample_with_requirements(), $id);
        $after = requirement_catalogue($db, $id);
        check(isset($after['FR-RSK-01'], $after['CON-LAW-03'], $after['FR-REG-04']), 're-import dropped board requirements');
        check($after['NFR-SEC-01']['text'] === 'Passwords are hashed with argon2id.', 'the file did not win for its own requirement');
    } finally {
        draft_fixture_end($base);
    }
});

test('drafts: the answer is read from the CLI envelope and checked against the project', function (): void {
    [$db, $id, $base] = draft_fixture('draftplan');
    try {
        add_requirement($db, $id, ['id' => 'NFR-OPS-01', 'kind' => 'non-functional', 'text' => 'Alert on outage.']);
        $answer = sample_draft_answer();
        $fenced = "Plan below.\n\n```json\n" . json_encode($answer) . "\n```\n";
        check(extract_draft_json(json_encode(['type' => 'result', 'is_error' => false, 'result' => $fenced])) === $answer, 'envelope with a fenced block not read');
        check(extract_draft_json('Sure. ' . json_encode($answer) . ' Done.') === $answer, 'bare object not read');
        check(extract_draft_json(json_encode($answer)) === $answer, 'plain object not read');
        try {
            extract_draft_json(json_encode(['result' => 'I could not do it.']));
            check(false, 'an answer without JSON was accepted');
        } catch (RuntimeException) {
        }
        $plan = plan_draft($db, $id, $answer, ['TR-01', 'NFR-OPS-01']);
        check(count($plan['links']) === 1 && count($plan['tickets']) === 1, 'plan shape');
        $problems = function (array $a, array $asked) use ($db, $id): string {
            try {
                plan_draft($db, $id, $a, $asked);
                return '';
            } catch (InvalidArgumentException $e) {
                return $e->getMessage();
            }
        };
        check(str_contains($problems($answer, ['TR-01', 'NFR-OPS-01', 'FR-REG-04']), 'FR-REG-04 is in no link'), 'an uncovered requirement passed');
        $a = $answer;
        $a['tickets'][0]['acceptance_criteria'][0]['covers'] = [];
        check(str_contains($problems($a, ['TR-01', 'NFR-OPS-01']), 'No acceptance criterion proves NFR-OPS-01'), 'an unproved requirement passed');
        $a = $answer;
        $a['links'][0]['ticket'] = 'WI-999';
        check(str_contains($problems($a, ['TR-01', 'NFR-OPS-01']), 'WI-999'), 'a link to a missing ticket passed');
        $a = $answer;
        $a['tickets'][0]['requirements'] = ['NFR-OPS-01', 'FR-NOPE-01'];
        check($problems($a, ['TR-01', 'NFR-OPS-01']) !== '', 'an unknown requirement passed');
        $a = $answer;
        $a['links'][0]['criteria'] = [['id' => 'AC-9', 'covers' => ['TR-01']]];
        check(str_contains($problems($a, ['TR-01', 'NFR-OPS-01']), 'AC-9 needs a criterion'), 'a new criterion without text passed');
        $db->exec('UPDATE tickets SET status = "in_progress" WHERE ticket_key = "WI-001"');
        check(str_contains($problems($answer, ['TR-01', 'NFR-OPS-01']), 'in progress'), 'a link to an in-progress ticket passed');
    } finally {
        draft_fixture_end($base);
    }
});

test('drafts: accepting links existing tickets and adds new ones as to do, all or nothing', function (): void {
    [$db, $id, $base] = draft_fixture('draftaccept');
    try {
        add_requirement($db, $id, ['id' => 'NFR-OPS-01', 'kind' => 'non-functional', 'text' => 'Alert on outage.']);
        $draft = queue_draft($db, $id, ['TR-01', 'nfr-ops-01'], 'Keep it small.');
        try {
            accept_draft($db, $draft, $id);
            check(false, 'a queued draft was accepted');
        } catch (InvalidArgumentException) {
        }
        set_draft_status($db, $draft, 'ready', ['result' => json_encode(['answer' => sample_draft_answer()])]);
        $db->exec('UPDATE tickets SET status = "in_progress" WHERE ticket_key = "WI-001"');
        $before = (int) $db->query('SELECT COUNT(*) FROM tickets')->fetchColumn();
        try {
            accept_draft($db, $draft, $id);
            check(false, 'accepted while the linked ticket is in progress');
        } catch (InvalidArgumentException) {
        }
        check((int) $db->query('SELECT COUNT(*) FROM tickets')->fetchColumn() === $before, 'a refused accept left a ticket behind');
        $db->exec('UPDATE tickets SET status = "todo" WHERE ticket_key = "WI-001"');
        $created = accept_draft($db, $draft, $id);
        check(count($created) === 1 && str_starts_with($created[0], 'S-'), 'new ticket key: ' . implode(',', $created));
        $new = load_ticket($db, $created[0]);
        $spec = ticket_spec($new);
        check($new['status'] === 'todo' && $new['summary'] === 'Uptime alerting' && $new['epic'] === 'E01' && $new['priority'] === 'should', 'new ticket fields');
        check(item_requirement_ids($spec) === ['NFR-OPS-01'] && criterion_covers($spec['acceptance_criteria'][0]) === ['NFR-OPS-01'], 'new ticket requirements');
        check(ticket_dependencies($new) === ['WI-001'], 'new ticket dependencies');
        $linked = ticket_spec(load_ticket($db, 'WI-001'));
        check(in_array('TR-01', item_requirement_ids($linked), true), 'link did not add the requirement');
        $ac2 = array_values(array_filter($linked['acceptance_criteria'], fn ($ac) => $ac['id'] === 'AC-2'))[0];
        check(criterion_covers($ac2) === ['TR-01'] && $ac2['criterion'] === 'Given x, when y, then z.', 'link did not extend AC-2: ' . json_encode($ac2));
        $row = load_draft($db, $draft, $id);
        check($row['status'] === 'accepted' && str_contains($row['created_keys'], $created[0]), 'draft not marked accepted');
        $coverage = requirement_coverage(requirement_catalogue($db, $id), $db->query('SELECT ticket_key, status, spec FROM tickets')->fetchAll(PDO::FETCH_ASSOC));
        check($coverage['TR-01']['state'] === 'todo' && $coverage['NFR-OPS-01']['state'] === 'todo', 'coverage did not pick up the draft');
        try {
            discard_draft($db, $draft, $id);
            check(false, 'an accepted draft was discarded');
        } catch (InvalidArgumentException) {
        }
        foreach ([[[], ''], [['FR-NOPE-01'], '']] as [$ids, $note]) {
            try {
                queue_draft($db, $id, $ids, $note);
                check(false, 'bad draft request accepted');
            } catch (InvalidArgumentException) {
            }
        }
    } finally {
        draft_fixture_end($base);
    }
});

test('drafts: the agent runs read-only and the runner drafts while a ticket agent works', function (): void {
    [$db, $id, $base] = draft_fixture('draftrun');
    try {
        $argv = draft_command(['agent_bin' => 'agent', 'repo_path' => '/repo'], '/d/7/context.md', '');
        $joined = implode(' ', $argv);
        check(str_contains($joined, '--mode plan') && str_contains($joined, '--workspace /repo') && str_contains($joined, '--add-dir /d/7'), 'draft command: ' . $joined);
        check(!in_array('--force', $argv, true) && !in_array('--sandbox', $argv, true), 'draft agent may write: ' . $joined);
        add_requirement($db, $id, ['id' => 'NFR-OPS-01', 'kind' => 'non-functional', 'text' => 'Alert on outage.']);
        file_put_contents($base . '/answer.json', json_encode(['type' => 'result', 'result' => "```json\n" . json_encode(sample_draft_answer()) . "\n```"]));
        file_put_contents($base . '/fake-agent', "#!/bin/sh\nprintf '%s\\n' \"\$@\" > \"\$FAKE_DRAFT_ANSWER.args\"\ncat \"\$FAKE_DRAFT_ANSWER\"\n");
        chmod($base . '/fake-agent', 0700);
        putenv('AGENT_BIN=' . $base . '/fake-agent');
        putenv('FAKE_DRAFT_ANSWER=' . $base . '/answer.json');
        $db->exec('UPDATE tickets SET status = "in_progress" WHERE ticket_key = "WI-003"');
        $draft = queue_draft($db, $id, ['TR-01', 'NFR-OPS-01'], 'Group them.');
        check(str_contains(draft_once($db), 'started'), 'queued draft not started');
        check(load_draft($db, $draft, $id)['status'] === 'running', 'draft not running');
        $context = (string) file_get_contents($base . '/drafts/' . $draft . '/context.md');
        check(str_contains($context, 'NFR-OPS-01') && str_contains($context, 'Group them.') && str_contains($context, 'WI-003 | in_progress') && str_contains($context, 'Answer format'), 'context file incomplete');
        $deadline = time() + 5;
        $status = 'running';
        while (time() <= $deadline && $status === 'running') {
            usleep(100000);
            draft_once($db);
            $status = (string) load_draft($db, $draft, $id)['status'];
        }
        $row = load_draft($db, $draft, $id);
        check($status === 'ready', 'draft ended ' . $status . ': ' . $row['error']);
        check(str_contains((string) file_get_contents($base . '/answer.json.args'), 'plan'), 'fake agent not given plan mode');
        check(load_ticket($db, 'WI-003')['status'] === 'in_progress', 'the ticket agent row was touched');
        check(count(list_tickets($db, $id)) === 3, 'a draft added tickets before it was accepted');
        file_put_contents($base . '/answer.json', json_encode(['type' => 'result', 'result' => 'No JSON here.']));
        $second = queue_draft($db, $id, ['FR-REG-04'], '');
        draft_once($db);
        $deadline = time() + 5;
        while (time() <= $deadline && load_draft($db, $second, $id)['status'] === 'running') {
            usleep(100000);
            draft_once($db);
        }
        check(load_draft($db, $second, $id)['status'] === 'failed', 'a bad answer did not fail the draft');
        retry_draft($db, $second, $id);
        check(load_draft($db, $second, $id)['status'] === 'queued', 'retry did not queue');
        discard_draft($db, $second, $id);
        check(load_draft($db, $second, $id)['status'] === 'discarded', 'discard');
    } finally {
        draft_fixture_end($base);
    }
});

test('requirements page: add, edit, queue a draft and accept it, signed in only', function (): void {
    $root = dirname(__DIR__);
    $tmp = sys_get_temp_dir() . '/ticket-runner-reqpage-' . getmypid();
    exec('rm -rf ' . escapeshellarg($tmp));
    mkdir($tmp . '/repo', 0700, true);
    $dbPath = $tmp . '/db.sqlite';
    $db = new PDO('sqlite:' . $dbPath);
    $db->setAttribute(PDO::ATTR_ERRMODE, PDO::ERRMODE_EXCEPTION);
    migrate_tickets($db);
    putenv('PROJECT_STORAGE=' . $tmp . '/storage');
    $projectId = (int) create_project($db, 'Shop', (string) realpath($tmp . '/repo'), 'main', '', 'S')['id'];
    import_work_items($db, sample_with_requirements(), $projectId);
    putenv('PROJECT_STORAGE');
    $port = 19000 + (getmypid() % 1000);
    $env = 'APP_USERNAME=u APP_PASSWORD=p PROJECT_STORAGE=' . escapeshellarg($tmp . '/storage')
        . ' DRAFTS_DIR=' . escapeshellarg($tmp . '/drafts')
        . ' SQLITE_PATH=' . escapeshellarg($dbPath)
        . ' RUNNER_PID_PATH=' . escapeshellarg($tmp . '/runner.pid')
        . ' RUNNER_LOG_PATH=' . escapeshellarg($tmp . '/runner.log')
        . ' RUNNER_STAMP_PATH=' . escapeshellarg($tmp . '/runner.stamp')
        . ' UNSTICK_PID_PATH=' . escapeshellarg($tmp . '/unstick.pid')
        . ' UNSTICK_LOG_PATH=' . escapeshellarg($tmp . '/unstick.log') . ' ';
    $pid = (int) shell_exec($env . 'nohup ' . escapeshellarg(PHP_BINARY) . ' -S 127.0.0.1:' . $port . ' -t ' . escapeshellarg($root . '/public') . ' > /dev/null 2>&1 & echo $!');
    $jar = $tmp . '/jar';
    try {
        $base = 'http://127.0.0.1:' . $port . '/';
        $page = $base . 'requirements.php?project=' . $projectId;
        $curl = fn (string $args): string => (string) shell_exec('curl -s -c ' . escapeshellarg($jar) . ' -b ' . escapeshellarg($jar) . ' ' . $args);
        $up = false;
        for ($i = 0; $i < 50 && !$up; $i++) { usleep(100000); $up = $curl('-o /dev/null -w "%{http_code}" ' . escapeshellarg($base . 'index.php')) === '200'; }
        check($up, 'server did not start');
        check(str_starts_with($curl('-o /dev/null -w "%{http_code}" ' . escapeshellarg($page)), '302'), 'served without login');
        preg_match('/name="csrf" value="([^"]+)"/', $curl(escapeshellarg($base . 'index.php')), $m);
        $csrf = $m[1] ?? '';
        $curl('-o /dev/null --data ' . escapeshellarg('csrf=' . $csrf . '&action=login&username=u&password=p') . ' ' . escapeshellarg($base . 'index.php'));
        preg_match('/name="csrf" value="([^"]+)"/', $curl(escapeshellarg($page)), $m);
        $csrf = $m[1] ?? '';
        $post = fn (array $fields): string => $curl('-L --data ' . escapeshellarg(http_build_query($fields + ['csrf' => $csrf])) . ' ' . escapeshellarg($page));
        $html = $post(['action' => 'add_requirement', 'kind' => 'non-functional', 'area' => 'OPS', 'priority' => 'must', 'text' => 'Alert <script>x</script> on outage.']);
        check(str_contains($html, 'Added NFR-OPS-01.') && str_contains($html, 'id="req-NFR-OPS-01"'), 'add did not show: ' . substr(preg_replace('/\s+/', ' ', strip_tags(substr($html, (int) strpos($html, '<main')))), 0, 700));
        check(str_contains($html, 'Alert &lt;script&gt;x&lt;/script&gt;') && !str_contains($html, '<script>x'), 'text not escaped');
        check(str_contains($html, 'Non-functional'), 'type label missing');
        $html = $post(['action' => 'add_requirement', 'kind' => 'functional', 'id' => 'FR-REG-04', 'text' => 'dup']);
        check(str_contains($html, 'FR-REG-04 is already a requirement.') && str_contains($html, '>dup</textarea>'), 'duplicate not refused with the form kept');
        $html = $post(['action' => 'update_requirement', 'rid' => 'NFR-OPS-01', 'kind' => 'constraint', 'text' => 'Page on outage.']);
        check(str_contains($html, 'Saved NFR-OPS-01.') && str_contains($html, 'Page on outage.'), 'edit did not show');
        $html = $post(['action' => 'queue_draft', 'ids' => ['TR-01', 'NFR-OPS-01'], 'note' => 'One ticket please.']);
        check(str_contains($html, 'is queued') && str_contains($html, 'Agent drafts') && str_contains($html, 'One ticket please.') && str_contains($html, 'This project is stopped'), 'queued draft not shown');
        check(str_contains($html, 'in a draft'), 'requirement not marked as in a draft');
        $db->prepare('UPDATE drafts SET status = "ready", result = :r')->execute(['r' => json_encode(['answer' => sample_draft_answer(), 'plan' => ['summary' => 'Plan <b>x</b>', 'links' => [['ticket' => 'WI-001', 'reason' => 'fits', 'requirements' => ['TR-01'], 'criteria' => []]], 'tickets' => [draft_ticket_input(sample_draft_answer()['tickets'][0])]]])]);
        $html = $curl(escapeshellarg($page));
        check(str_contains($html, 'Ready for review') && str_contains($html, 'Plan &lt;b&gt;x&lt;/b&gt;') && str_contains($html, 'New ticket: Uptime alerting') && str_contains($html, 'Accept: add to the board'), 'ready draft not shown');
        $draftId = (int) $db->query('SELECT id FROM drafts')->fetchColumn();
        $html = $post(['action' => 'accept_draft', 'draft' => (string) $draftId]);
        check(str_contains($html, 'accepted. Added S-'), 'accept did not show: ' . (preg_match('/role="(?:alert|status)">([^<]*)/', $html, $mm) ? $mm[1] : ''));
        check((int) $db->query('SELECT COUNT(*) FROM tickets WHERE ticket_key LIKE "S-%"')->fetchColumn() === 1, 'accept did not add the ticket');
        $html = $post(['action' => 'delete_requirement', 'rid' => 'TR-01']);
        check(str_contains($html, 'TR-01 is delivered by WI-001'), 'delete of a used requirement not refused');
        $html = $curl('-L --data ' . escapeshellarg('csrf=wrong&action=add_requirement&kind=functional&text=x') . ' ' . escapeshellarg($page));
        check(str_contains($html, 'The form expired'), 'bad csrf accepted');
        check(!preg_match('/(Warning|Notice|Deprecated|Fatal error):/', $html), 'PHP error on the page');
        check(preg_match('/<(?:div|span|p|a|td|th)[^>]* style=/', $html) !== 1, 'inline style attribute breaks the CSP');
    } finally {
        if ($pid > 0) { exec('kill ' . $pid . ' 2>/dev/null'); }
        $unstickPidFile = $tmp . '/unstick.pid';
        if (is_file($unstickPidFile)) {
            $unstickPid = (int) trim((string) file_get_contents($unstickPidFile));
            if ($unstickPid > 0) {
                exec('kill ' . $unstickPid . ' 2>/dev/null');
            }
        }
        exec('rm -rf ' . escapeshellarg($tmp));
    }
});

test('auto-approve merges a finished ticket and leaves other projects in review', function (): void {
    $db = memory_db();
    $storage = sys_get_temp_dir() . '/ticket-runner-approve-' . getmypid();
    $deleteDir = function (string $dir) use (&$deleteDir): void {
        if (!is_dir($dir)) {
            return;
        }
        foreach (scandir($dir) ?: [] as $entry) {
            if ($entry === '.' || $entry === '..') {
                continue;
            }
            $path = $dir . '/' . $entry;
            if (is_dir($path)) {
                $deleteDir($path);
            } else {
                unlink($path);
            }
        }
        rmdir($dir);
    };
    putenv('PROJECT_STORAGE=' . $storage);
    try {
        $alpha = create_project($db, 'Alpha', '', 'main', '', 'A');
        $beta = create_project($db, 'Beta', '', 'main', '', 'B');
        $alphaId = (int) $alpha['id'];
        $betaId = (int) $beta['id'];
        check(!project_auto_approve($alpha), 'auto-approve starts on');
        set_project_auto_approve($db, $alphaId, true);
        check(project_auto_approve(project_by_id($db, $alphaId)), 'auto-approve did not stick');
        $missing = false;
        try {
            set_project_auto_approve($db, 99999, true);
        } catch (InvalidArgumentException) {
            $missing = true;
        }
        check($missing, 'an unknown project was auto-approved');

        create_todo_ticket($db, 'Alpha work', '', 'A', $alphaId);
        claim_next_ticket($db);
        report_ticket($db, 'A-1', 'done', ['https://github.com/org/repo/pull/1'], '', sample_evidence(), true);
        check(row($db, 'A-1')['status'] === 'done', 'an auto-approved report waited in review');
        check(row($db, 'A-1')['pr_urls'] === 'https://github.com/org/repo/pull/1', 'the pull request was dropped');

        create_todo_ticket($db, 'Beta work', '', 'B', $betaId);
        $db->exec("UPDATE tickets SET status = 'in_review', pr_urls = 'https://github.com/org/repo/pull/2', review_epoch = '2020-01-01T00:00:00+00:00' WHERE ticket_key = 'B-2'");
        $db->exec("UPDATE tickets SET status = 'in_review', pr_urls = 'https://github.com/org/repo/pull/9', review_epoch = '2020-01-01T00:00:00+00:00' WHERE ticket_key = 'A-1'");
        $merged = [];
        $line = review_once($db, function (): array {
            return ['state' => 'OPEN', 'review_decision' => '', 'comments' => []];
        }, null, function (string $url) use (&$merged): void {
            $merged[] = $url;
        });
        check($line === 'A-1 merged', 'auto-approve did not merge: ' . $line);
        check($merged === ['https://github.com/org/repo/pull/9'], 'merged the wrong pull request: ' . json_encode($merged));
        check(row($db, 'A-1')['status'] === 'done', 'the auto-approved ticket stayed in review');
        check(row($db, 'B-2')['status'] === 'in_review', 'the other project was merged');

        $db->exec("UPDATE tickets SET status = 'in_review' WHERE ticket_key = 'A-1'");
        $failed = review_once($db, function (): array {
            throw new RuntimeException('lookup ran');
        }, [$alphaId], function (): void {
            throw new RuntimeException('branch protection');
        });
        check(str_contains($failed, 'A-1 merge failed'), 'a failed merge was hidden: ' . $failed);
        check(row($db, 'A-1')['status'] === 'in_review', 'a failed merge changed the ticket');

        $calls = [];
        bb_merge_pr(function (string $method, string $path, ?array $payload) use (&$calls): array {
            $calls[] = [$method, $path, $payload];
            return [200, ['state' => 'MERGED']];
        }, 'https://bitbucket.org/ws/repo/pull-requests/8');
        check($calls === [['POST', '/repositories/ws/repo/pullrequests/8/merge', ['close_source_branch' => false, 'merge_strategy' => 'merge_commit']]], 'bitbucket merge request ' . json_encode($calls));
        $bad = false;
        try {
            bb_merge_pr(static fn (): array => [400, ['error' => ['message' => 'not open']]], 'https://bitbucket.org/ws/repo/pull-requests/8');
        } catch (RuntimeException $e) {
            $bad = str_contains($e->getMessage(), 'not open');
        }
        check($bad, 'a refused bitbucket merge was accepted');
    } finally {
        putenv('PROJECT_STORAGE');
        $deleteDir($storage);
    }
});

test('stop lets the ticket in progress finish and claims nothing further', function (): void {
    $db = memory_db();
    $storage = sys_get_temp_dir() . '/ticket-runner-grace-' . getmypid();
    $pidPath = $storage . '/runner.pid';
    $stampPath = $storage . '/runner.stamp';
    putenv('PROJECT_STORAGE=' . $storage);
    putenv('RUNNER_PID_PATH=' . $pidPath);
    putenv('RUNNER_STAMP_PATH=' . $stampPath);
    try {
        $alpha = create_project($db, 'Alpha', '', 'main', '', 'A');
        $beta = create_project($db, 'Beta', '', 'main', '', 'B');
        $alphaId = (int) $alpha['id'];
        $betaId = (int) $beta['id'];
        set_project_runner($db, $alphaId, true);
        set_project_runner($db, $betaId, true);
        create_todo_ticket($db, 'Alpha running', '', 'A', $alphaId);
        $db->exec("UPDATE tickets SET status = 'in_progress' WHERE ticket_key = 'A-1'");
        create_todo_ticket($db, 'Alpha next', '', 'A', $alphaId);
        create_todo_ticket($db, 'Beta waiting', '', 'B', $betaId);

        stop_project($db, $alphaId);
        $alpha = project_by_id($db, $alphaId);
        check(is_array($alpha) && project_runner_stopping($alpha), 'a busy project did not stay up to finish');
        check(running_project_ids($db) === [$betaId], 'a stopping project was still eligible: ' . json_encode(running_project_ids($db)));
        check(active_project_ids($db) === [$alphaId, $betaId], 'the finishing project left the checker');
        $during = claim_next_ticket($db, running_project_ids($db));
        check(is_array($during) && $during['ticket_key'] === 'B-3', 'the other project did not run while this one finishes');
        check(row($db, 'A-2')['status'] === 'todo', 'the stopping project was claimed');
        $db->exec("UPDATE tickets SET status = 'todo' WHERE ticket_key = 'B-3'");

        $db->exec("UPDATE tickets SET status = 'done' WHERE ticket_key = 'A-1'");
        settle_stopping_projects($db);
        $alpha = project_by_id($db, $alphaId);
        check(is_array($alpha) && project_runner_state($alpha) === 0, 'the project stayed stopping after its ticket finished');
        $claimed = claim_next_ticket($db, running_project_ids($db));
        check(is_array($claimed) && $claimed['ticket_key'] === 'B-3', 'the running project was not claimed: ' . json_encode($claimed));
        check(row($db, 'A-2')['status'] === 'todo', 'the stopped project was claimed');
        $db->exec("UPDATE tickets SET status = 'todo' WHERE ticket_key = 'B-3'");

        stop_project($db, $betaId);
        $beta = project_by_id($db, $betaId);
        check(is_array($beta) && project_runner_state($beta) === 0, 'an idle project was not stopped');
        check(active_project_ids($db) === [], 'a stopped project stayed active');

        set_project_runner($db, $alphaId, true);
        $db->exec("UPDATE tickets SET status = 'in_progress' WHERE ticket_key = 'A-2'");
        stop_project($db, $alphaId);
        set_project_runner($db, $alphaId, true);
        $alpha = project_by_id($db, $alphaId);
        check(is_array($alpha) && project_runner_on($alpha), 'start did not cancel stopping');
    } finally {
        putenv('PROJECT_STORAGE');
        putenv('RUNNER_PID_PATH');
        putenv('RUNNER_STAMP_PATH');
        exec('rm -rf ' . escapeshellarg($storage));
    }
});

test('a project runs several independent tickets up to its limit', function (): void {
    $db = memory_db();
    $storage = sys_get_temp_dir() . '/ticket-runner-parallel-' . getmypid();
    putenv('PROJECT_STORAGE=' . $storage);
    try {
        $bad = false;
        try {
            $id = (int) create_project($db, 'Shop', '', 'main', '', 'S')['id'];
            set_project_parallel($db, $id, '9');
        } catch (InvalidArgumentException) {
            $bad = true;
        }
        check($bad, 'a limit above 8 was accepted');
        set_project_parallel($db, $id, '2');
        check(project_parallel($db, $id) === 2, 'limit was not stored');
        create_todo_ticket($db, 'First', '', 'S', $id);
        create_todo_ticket($db, 'Needs the first', '', 'S', $id);
        create_todo_ticket($db, 'Independent', '', 'S', $id);
        $db->exec("UPDATE tickets SET depends_on = 'S-1' WHERE ticket_key = 'S-2'");
        $first = claim_next_ticket($db, [$id]);
        check(is_array($first) && $first['ticket_key'] === 'S-1', 'the first ticket was not claimed');
        $second = claim_next_ticket($db, [$id]);
        check(is_array($second) && $second['ticket_key'] === 'S-3', 'a free slot ran the dependent ticket: ' . json_encode($second));
        check(claim_next_ticket($db, [$id]) === null, 'a third ticket ran past the limit');
        check(row($db, 'S-2')['status'] === 'todo', 'the dependent ticket was claimed');
        $db->exec("UPDATE tickets SET status = 'done' WHERE ticket_key = 'S-1'");
        $third = claim_next_ticket($db, [$id]);
        check(is_array($third) && $third['ticket_key'] === 'S-2', 'the dependent ticket did not run after its dependency finished');
    } finally {
        putenv('PROJECT_STORAGE');
        exec('rm -rf ' . escapeshellarg($storage));
    }
});

test('the checker sends its own failures back to to-do once', function (): void {
    $db = memory_db();
    create_todo_ticket($db, 'Died on start', '');
    claim_next_ticket($db);
    report_ticket($db, 'T-1', 'need_help', [], 'Cursor agent exited without reporting. No agent log was written.');
    create_todo_ticket($db, 'Needs a person', '');
    $db->exec("UPDATE tickets SET status = 'in_progress' WHERE ticket_key = 'T-2'");
    report_ticket($db, 'T-2', 'need_help', [], 'Which service owns this setting?');
    $line = release_runner_blocks($db);
    check($line === 'sent back T-1', 'the runner failure was not sent back: ' . $line);
    check(row($db, 'T-1')['status'] === 'todo', 'the runner failure stayed blocked');
    check(str_contains(row($db, 'T-1')['help_note'], 'Sent back by the checker') && str_contains(row($db, 'T-1')['help_note'], 'Do not start the ticket over'), 'the return instruction is missing');
    check(row($db, 'T-2')['status'] === 'need_help', 'a question was sent back');
    $db->exec("UPDATE tickets SET status = 'need_help' WHERE ticket_key = 'T-1'");
    check(release_runner_blocks($db) === '', 'the same ticket was sent back twice');
    check(row($db, 'T-1')['status'] === 'need_help', 'a second return changed the ticket');
});

test('a silent agent is stopped and its ticket goes back to to-do, then blocks after the retries', function (): void {
    $dir = sys_get_temp_dir() . '/ticket-runner-quiet-' . getmypid();
    exec('rm -rf ' . escapeshellarg($dir));
    mkdir($dir, 0700, true);
    file_put_contents($dir . '/fake-agent', "#!/bin/sh\nsleep 61 &\nwait\n");
    chmod($dir . '/fake-agent', 0700);
    putenv('AGENT_BIN=' . $dir . '/fake-agent');
    putenv('AGENT_QUIET_RETRIES=1');
    $key = 'QZ-1';
    $agents = [];
    $start = static function (PDO $db) use ($dir, $key, &$agents): int {
        $claimed = claim_next_ticket($db);
        check(is_array($claimed) && $claimed['ticket_key'] === $key, 'the ticket was not claimed');
        $db->prepare('UPDATE tickets SET updated_at = :old WHERE ticket_key = :key')
            ->execute(['old' => gmdate('c', time() - 600), 'key' => $key]);
        $pid = (int) trim((string) shell_exec(escapeshellarg($dir . '/fake-agent') . ' > /dev/null 2>&1 & echo $!'));
        $agents[] = $pid;
        file_put_contents(ticket_agent_file($key, 'pid'), (string) $pid);
        file_put_contents(ticket_agent_file($key, 'log'), "running the tests\n");
        touch(ticket_agent_file($key, 'log'), time() - 400);
        usleep(200000);
        return $pid;
    };
    try {
        $db = memory_db();
        create_todo_ticket($db, 'Goes quiet', '', 'QZ');
        $db->exec("UPDATE tickets SET help_note = 'Earlier question.\n\nAnswer: use the v2 API.' WHERE ticket_key = 'QZ-1'");

        $pid = $start($db);
        $line = watch_once($db);
        check($line === 'QZ-1 sent back (quiet)', 'the silent agent was not sent back: ' . $line);
        check(!pid_alive($pid), 'the silent agent was left running');
        $saved = row($db, $key);
        check($saved['status'] === 'todo', 'the ticket did not go back to to-do');
        check((int) $saved['quiet_returns'] === 1, 'the return was not counted');
        check(str_contains($saved['help_note'], 'Answer: use the v2 API.'), 'the earlier answer was lost');
        check(str_contains($saved['help_note'], 'Stopped by the checker') && str_contains($saved['help_note'], 'Do not start the ticket over'), 'the return note is missing');
        check(!runner_fault_note($saved['help_note']), 'the return note reads as a runner fault');

        // Past the retries, the next silent stop blocks the ticket.
        $pid = $start($db);
        check(watch_once($db) === 'QZ-1 need_help', 'a ticket past its retries was not blocked');
        check(!pid_alive($pid), 'the second silent agent was left running');
        $saved = row($db, $key);
        check($saved['status'] === 'need_help', 'the ticket was not blocked');
        check(str_contains($saved['help_note'], 'stopped 2 times'), 'the block note is missing: ' . $saved['help_note']);
        check(release_runner_blocks($db) === '', 'the checker sent a repeatedly silent ticket back');

        // Reaching review starts the count again.
        $db->exec("UPDATE tickets SET status = 'in_progress' WHERE ticket_key = 'QZ-1'");
        report_ticket($db, $key, 'done', ['https://github.com/o/r/pull/1'], '', sample_evidence());
        check((int) row($db, $key)['quiet_returns'] === 0, 'review did not reset the count');
    } finally {
        foreach ($agents as $pid) {
            stop_process($pid);
        }
        putenv('AGENT_BIN');
        putenv('AGENT_QUIET_RETRIES');
        @unlink(ticket_agent_file($key, 'pid'));
        @unlink(ticket_agent_file($key, 'log'));
        exec('rm -rf ' . escapeshellarg($dir));
    }
});

test('cleanup stops only what the ticket agent left running', function (): void {
    $root = sys_get_temp_dir() . '/tr-test-' . getmypid();
    exec('rm -rf ' . escapeshellarg($root));
    putenv('TICKET_TMP_ROOT=' . $root);
    $repo = '/nonexistent/shop-' . getmypid();
    $pids = [];
    // `; :` keeps sh alive so its command line (with $0) stays visible, like a browser with its profile path.
    $spawn = static function (string $named) use (&$pids): int {
        $pid = (int) trim((string) shell_exec('sh -c ' . escapeshellarg('sleep 60; :') . ' ' . escapeshellarg($named) . ' > /dev/null 2>&1 & echo $!'));
        $pids[] = $pid;
        return $pid;
    };
    try {
        $db = memory_db();
        $project = (int) create_project($db, 'Shop', '', 'main', '', 'QR')['id'];
        $db->prepare('UPDATE projects SET directory = :dir WHERE id = :id')->execute(['dir' => $repo, 'id' => $project]);
        create_todo_ticket($db, 'Opens browsers', '', 'QR', $project);
        $worktree = ticket_worktree_path($repo, 'QR-1');

        // Running before the ticket started, in the same worktree: a person's own process.
        $before = $spawn($worktree . '/server.js');
        $plain = (int) trim((string) shell_exec('sleep 61 > /dev/null 2>&1 & echo $!'));
        $pids[] = $plain;
        usleep(1200000);

        claim_next_ticket($db);
        $tmp = ensure_ticket_tmp_dir('QR-1');
        check(str_contains(agent_shell(['repo_path' => '/r', 'log_path' => '/l', 'tmp_dir' => $tmp, 'agent_bin' => 'agent', 'app_root' => '/a', 'php_binary' => 'php', 'base_branch' => 'main', 'skill_path' => '/s'], ['ticket_key' => 'QR-1', 'summary' => 's', 'description' => '']), 'TMPDIR=' . escapeshellarg($tmp)), 'the agent does not get its own TMPDIR');

        $browser = $spawn('--user-data-dir=' . $tmp . '/chrome-profile');
        $server = $spawn($worktree . '/node_modules/.bin/vite');
        $other = $spawn('--user-data-dir=' . ticket_tmp_dir('QR-10') . '/chrome');
        $registered = (int) trim((string) shell_exec('sleep 62 > /dev/null 2>&1 & echo $!'));
        $pids[] = $registered;
        usleep(300000);

        register_ticket_resource($db, 'QR-1', $registered, 'chrome for e2e');
        $refused = false;
        try {
            register_ticket_resource($db, 'QR-1', $before, 'not mine');
        } catch (InvalidArgumentException) {
            $refused = true;
        }
        check($refused, 'a process from before the ticket was registered');

        check(sweep_ticket_resources($db) === '', 'a ticket still in progress was cleaned');
        check(pid_alive($browser) && pid_alive($registered), 'cleanup ran while the ticket was in progress');

        $listed = array_column(cleanup_ticket_resources($db, 'QR-1', true), 'pid');
        sort($listed);
        $expect = [$browser, $server, $registered];
        sort($expect);
        check($listed === $expect, 'dry run listed ' . json_encode($listed) . ', expected ' . json_encode($expect));

        report_ticket($db, 'QR-1', 'need_help', [], 'Which browser should the tests use?');
        $line = sweep_ticket_resources($db);
        check($line === 'cleaned QR-1 (3)', 'cleanup line: ' . $line);
        usleep(300000);
        foreach (['browser' => $browser, 'worktree server' => $server, 'registered' => $registered] as $what => $pid) {
            check(!pid_alive($pid), 'the ' . $what . ' process was left running');
        }
        foreach (['earlier process' => $before, 'plain process' => $plain, 'other ticket' => $other] as $what => $pid) {
            check(pid_alive($pid), 'the ' . $what . ' was stopped');
        }
        check(!is_dir($tmp), 'the temp folder was left');
        check($db->query("SELECT COUNT(*) FROM ticket_resources WHERE cleaned_at = ''")->fetchColumn() == 0, 'the registration was not marked cleaned');
        check(sweep_ticket_resources($db) === '', 'a second pass found more to clean');
    } finally {
        foreach ($pids as $pid) {
            if ($pid > 0) {
                stop_process($pid);
            }
        }
        putenv('TICKET_TMP_ROOT');
        exec('rm -rf ' . escapeshellarg($root));
    }
});

test('a ticket works in its own worktree and the branch is applied when it is done', function (): void {
    $repo = sys_get_temp_dir() . '/ticket-runner-worktree-' . getmypid();
    exec('rm -rf ' . escapeshellarg($repo));
    mkdir($repo, 0700, true);
    $git = static function (string $args) use ($repo): void {
        exec('git -C ' . escapeshellarg($repo) . ' ' . $args . ' 2>&1', $out, $code);
        if ($code !== 0) {
            throw new RuntimeException(implode("\n", $out));
        }
    };
    try {
        $git('init -b main');
        $git('config user.email test@example.com');
        $git('config user.name Test');
        file_put_contents($repo . '/README', "base\n");
        $git('add README');
        $git('commit -m base');
        $tree = prepare_ticket_worktree($repo, 'main', 'T-9');
        check($tree !== $repo && is_dir($tree), 'worktree was not created');
        check(trim((string) shell_exec('git -C ' . escapeshellarg($tree) . ' rev-parse --abbrev-ref HEAD')) === 'T-9', 'worktree is on the wrong branch');
        file_put_contents($tree . '/added.txt', "from the ticket\n");
        exec('git -C ' . escapeshellarg($tree) . ' add added.txt && git -C ' . escapeshellarg($tree) . ' -c user.email=test@example.com -c user.name=Test commit -m ticket', $out, $code);
        check($code === 0, 'could not commit in the worktree: ' . implode("\n", $out));
        $other = prepare_ticket_worktree($repo, 'main', 'T-8');
        check($other !== $tree && is_dir($other), 'a second ticket did not get its own worktree');
        apply_ticket_worktree($repo, 'main', 'T-9');
        check(!is_dir($tree), 'the worktree was left behind');
        check(is_file($repo . '/added.txt'), 'the ticket branch was not applied to the project directory');
        check(trim((string) file_get_contents($repo . '/added.txt')) === 'from the ticket', 'applied content mismatch');
        check(is_dir($other), 'the other ticket worktree was removed');
    } finally {
        if (is_dir($repo)) {
            $keep = dirname(ticket_worktree_path($repo, 'T-9'));
            exec('git -C ' . escapeshellarg($repo) . ' worktree prune');
            exec('rm -rf ' . escapeshellarg($keep));
        }
        exec('rm -rf ' . escapeshellarg($repo));
    }
});

test('stopping a running ticket returns it to to-do and keeps the note', function (): void {
    $db = memory_db();
    create_todo_ticket($db, 'Running', '');
    claim_next_ticket($db);
    stop_running_ticket($db, 'T-1');
    $saved = row($db, 'T-1');
    check($saved['status'] === 'todo', 'stopped ticket stayed running');
    check(str_contains((string) $saved['help_note'], 'Stopped from the board.'), 'stop note missing');
    $threw = false;
    try {
        stop_running_ticket($db, 'T-1');
    } catch (InvalidArgumentException) {
        $threw = true;
    }
    check($threw, 'a to-do ticket was stopped');
    @unlink(ticket_agent_file('T-1', 'log'));
    @unlink(ticket_agent_file('T-1', 'pid'));
});

test('stopping a process stops everything it started', function (): void {
    $root = (int) trim((string) shell_exec("sh -c 'sh -c \"sleep 61 & sleep 62 & wait\" & wait' > /dev/null 2>&1 & echo \$!"));
    $deadline = microtime(true) + 3;
    $tree = [];
    while (microtime(true) < $deadline && count($tree) < 4) {
        usleep(50000);
        $tree = process_tree($root);
    }
    check(count($tree) >= 4, 'the process tree did not start: ' . implode(' ', $tree));
    stop_process($root);
    $left = array_values(array_filter($tree, 'pid_alive'));
    check($left === [], 'still running after stop: ' . implode(' ', $left));
});

test('a new web server turns every project off and stops agents left from before', function (): void {
    $dir = sys_get_temp_dir() . '/ticket-runner-session-' . getmypid();
    exec('rm -rf ' . escapeshellarg($dir));
    mkdir($dir, 0700, true);
    // A fake agent that starts a child, like a real one running tests.
    file_put_contents($dir . '/fake-agent', "#!/bin/sh\nsleep 63 &\nwait\n");
    chmod($dir . '/fake-agent', 0700);
    putenv('AGENT_BIN=' . $dir . '/fake-agent');
    putenv('SERVER_SESSION_PATH=' . $dir . '/server.pid');
    putenv('TICKET_RUNNER_SERVER_PID=1001');
    $agent = 0;
    try {
        $db = memory_db();
        $project = (int) create_project($db, 'Session', '', 'main', '', 'S')['id'];
        set_project_runner($db, $project, true);
        create_todo_ticket($db, 'Running', '');
        claim_next_ticket($db);
        $agent = (int) trim((string) shell_exec(escapeshellarg($dir . '/fake-agent') . ' > /dev/null 2>&1 & echo $!'));
        file_put_contents(ticket_agent_file('T-1', 'pid'), (string) $agent);
        usleep(200000);
        $tree = process_tree($agent);
        check(count($tree) >= 2, 'fake agent did not start its child');

        begin_server_session($db);
        check(active_project_ids($db) === [], 'a project was still running after the server started');
        check(array_values(array_filter($tree, 'pid_alive')) === [], 'the agent or its child was still running');
        $saved = row($db, 'T-1');
        check($saved['status'] === 'todo', 'the running ticket was not returned to to-do');
        check(str_contains((string) $saved['help_note'], 'Stopped because the app was restarted.'), 'restart note missing');

        // Later requests to the same server leave projects alone.
        set_project_runner($db, $project, true);
        begin_server_session($db);
        check(active_project_ids($db) === [$project], 'a project started on this server was turned off');
    } finally {
        if ($agent > 0) {
            stop_process($agent);
        }
        putenv('AGENT_BIN');
        putenv('SERVER_SESSION_PATH');
        putenv('TICKET_RUNNER_SERVER_PID');
        @unlink(ticket_agent_file('T-1', 'log'));
        @unlink(ticket_agent_file('T-1', 'pid'));
        exec('rm -rf ' . escapeshellarg($dir));
    }
});

test('a stopped ticket passes its chat to the next agent', function (): void {
    $key = 'T-chat-resume';
    $log = ticket_agent_file($key, 'log');
    $config = [
        'php_binary' => '/usr/bin/php',
        'app_root' => '/home/user/ticket-runner',
        'base_branch' => 'main',
        'skill_path' => '/home/user/ticket-runner/docs/skill.md',
        'agent_bin' => 'agent',
        'repo_path' => '/tmp/repo',
    ];
    try {
        file_put_contents($log, implode("\n", [
            '[2026-01-01T00:00:00Z] T-chat-resume started',
            '{"type":"user","message":{"content":[{"type":"text","text":"Work ticket T-chat-resume. SECRET_PRIOR_PROMPT"}]}}',
            '{"type":"assistant","message":{"content":[{"type":"text","text":"I edited queue.php."}]}}',
            '{"type":"tool_call","tool_call":{"shellToolCall":{"args":{"command":"php tests/run.php"}}}}',
            'Stopped from the board.',
        ]) . "\n");
        $text = implode("\n", agent_command($config, [
            'ticket_key' => $key,
            'summary' => 'Keep the queue',
            'description' => '',
            'help_note' => 'Stopped from the board.',
        ]));
        check(str_contains($text, 'Earlier conversation for this ticket'), 'chat was not added to the prompt');
        check(str_contains($text, 'Do not start the ticket over'), 'continue instruction missing');
        check(str_contains($text, 'I edited queue.php.'), 'agent message missing from the prompt');
        check(str_contains($text, 'php tests/run.php'), 'tool call missing from the prompt');
        check(str_contains($text, 'Stopped from the board.'), 'stop line missing from the prompt');
        check(!str_contains($text, 'SECRET_PRIOR_PROMPT'), 'the previous prompt was nested into the next one');
        $fresh = implode("\n", agent_command($config, [
            'ticket_key' => 'T-chat-none',
            'summary' => 's',
            'description' => '',
            'help_note' => '',
        ]));
        check(!str_contains($fresh, 'Earlier conversation'), 'a ticket with no log was given a chat');
    } finally {
        @unlink($log);
    }
});

test('a ticket log becomes a chat, including plain text and stream json', function (): void {
    $raw = "[2026-01-01T00:00:00Z] T-1 started\n"
        . '{"type":"assistant","message":{"content":[{"type":"text","text":"Looking at the queue."}]}}' . "\n"
        . '{"type":"tool_call","tool_call":{"shellToolCall":{"args":{"command":"php tests/run.php"}}}}' . "\n"
        . '{"type":"result","result":"Done."}' . "\n"
        . "Stopped from the board.\n";
    $entries = ticket_chat_entries($raw);
    check(count($entries) === 5, 'entry count ' . count($entries));
    check($entries[0]['role'] === 'note' && str_contains($entries[0]['text'], 'started'), 'start line missing');
    check($entries[1]['role'] === 'agent' && $entries[1]['text'] === 'Looking at the queue.', 'assistant text missing');
    check($entries[2]['role'] === 'tool' && str_contains($entries[2]['text'], 'php tests/run.php'), 'tool call missing');
    check($entries[3]['role'] === 'agent' && $entries[3]['text'] === 'Done.', 'result missing');
    check($entries[4]['role'] === 'note' && str_contains($entries[4]['text'], 'Stopped'), 'stop line missing');
});

test('a dirty checkout commits ticket work and stashes the rest', function (): void {
    $summary = 'Git and guard: preflight, platform and pack guard rules';
    $branch = ['api/src/core/git/guard.ts'];
    check(path_belongs_to_ticket('WI-3016', $summary, 'api/src/core/git/guard.ts', $branch), 'a file the branch already changed was rejected');
    check(path_belongs_to_ticket('WI-3016', $summary, 'api/src/core/git/preflight.ts', []), 'a summary word in the path was rejected');
    check(path_belongs_to_ticket('WI-3016', $summary, 'docs/verification/WI-3016.md', []), 'the ticket key was rejected');
    check(!path_belongs_to_ticket('WI-3016', $summary, 'docs/verification/WI-3014.md', []), 'another ticket was kept');
    check(!path_belongs_to_ticket('WI-3016', $summary, 'web/package.json', []), 'package.json matched pack');
    check(!path_belongs_to_ticket('WI-3016', $summary, 'web/src/views/Panel.vue', []), 'an unrelated view was kept');

    $repo = sys_get_temp_dir() . '/ticket-runner-dirty-' . getmypid();
    $storage = $repo . '-docs';
    exec('rm -rf ' . escapeshellarg($repo) . ' ' . escapeshellarg($storage));
    mkdir($repo, 0700, true);
    $git = static function (string $args) use ($repo): void {
        exec('git -C ' . escapeshellarg($repo) . ' ' . $args . ' 2>&1', $out, $code);
        if ($code !== 0) {
            throw new RuntimeException(implode("\n", $out));
        }
    };
    putenv('PROJECT_STORAGE=' . $storage);
    try {
        $git('init -b main');
        $git('config user.email test@example.com');
        $git('config user.name Test');
        file_put_contents($repo . '/README', "base\n");
        $git('add README');
        $git('commit -m base');
        $git('checkout -b WI-3016');
        mkdir($repo . '/api/src/core/git', 0700, true);
        file_put_contents($repo . '/api/src/core/git/guard.ts', "guard\n");
        $git('add api/src/core/git/guard.ts');
        $git('commit -m "WI-3016: git guard"');
        file_put_contents($repo . '/api/src/core/git/guard.ts', "guard\nmore\n");
        mkdir($repo . '/docs/verification', 0700, true);
        mkdir($repo . '/web/src/views', 0700, true);
        file_put_contents($repo . '/docs/verification/WI-3014.md', "other\n");
        file_put_contents($repo . '/web/src/views/Panel.vue', "view\n");

        $db = memory_db();
        $project = create_project($db, 'Demo', $repo, 'main', '', 'WI');
        create_todo_ticket($db, $summary, 'Preflight and guard.', 'WI', (int) $project['id']);
        $db->exec("UPDATE tickets SET status = 'need_help', checker_returns = 1, help_note = 'Cursor agent did not start: The project directory is on WI-3016 and has uncommitted changes.' WHERE ticket_key = 'WI-1'");
        $db->exec("UPDATE tickets SET ticket_key = 'WI-3016' WHERE ticket_key = 'WI-1'");
        $line = release_runner_blocks($db);
        check($line === 'sent back WI-3016', 'the dirty checkout was not repaired: ' . $line);
        $saved = row($db, 'WI-3016');
        check($saved['status'] === 'todo', 'the repaired ticket stayed blocked');
        check(str_contains((string) $saved['help_note'], 'was committed') && str_contains((string) $saved['help_note'], 'Do not start the ticket over'), 'continue instruction missing');
        check(trim((string) shell_exec('git -C ' . escapeshellarg($repo) . ' status --porcelain')) === '', 'the checkout was left dirty');
        check(str_contains((string) file_get_contents($repo . '/api/src/core/git/guard.ts'), 'more'), 'ticket work was not committed');
        check(!is_file($repo . '/docs/verification/WI-3014.md') && !is_file($repo . '/web/src/views/Panel.vue'), 'unrelated files were left in the checkout');
        $stash = (string) shell_exec('git -C ' . escapeshellarg($repo) . ' stash list');
        check(str_contains($stash, 'changes not part of WI-3016'), 'unrelated changes were not stashed');

        mkdir($repo . '/web/src/views', 0700, true);
        file_put_contents($repo . '/web/src/views/Panel.vue', "again\n");
        $db->exec("UPDATE tickets SET status = 'need_help', help_note = 'Cursor agent did not start: The project directory is on WI-3016 and has uncommitted changes.' WHERE ticket_key = 'WI-3016'");
        check(release_runner_blocks($db) === '', 'a third repair ran');
        check(is_file($repo . '/web/src/views/Panel.vue'), 'the extra repair stashed a file');
    } finally {
        putenv('PROJECT_STORAGE');
        exec('rm -rf ' . escapeshellarg($repo) . ' ' . escapeshellarg($storage));
    }
});

test('unrelated dirty changes are stashed and the ticket starts over', function (): void {
    $repo = sys_get_temp_dir() . '/ticket-runner-stash-' . getmypid();
    $storage = $repo . '-docs';
    exec('rm -rf ' . escapeshellarg($repo) . ' ' . escapeshellarg($storage));
    mkdir($repo, 0700, true);
    $git = static function (string $args) use ($repo): void {
        exec('git -C ' . escapeshellarg($repo) . ' ' . $args . ' 2>&1', $out, $code);
        if ($code !== 0) {
            throw new RuntimeException(implode("\n", $out));
        }
    };
    putenv('PROJECT_STORAGE=' . $storage);
    try {
        $git('init -b main');
        $git('config user.email test@example.com');
        $git('config user.name Test');
        file_put_contents($repo . '/README', "base\n");
        $git('add README');
        $git('commit -m base');
        $git('checkout -b WI-9');
        $git('commit --allow-empty -m "WI-9: start"');
        mkdir($repo . '/web/src/views', 0700, true);
        file_put_contents($repo . '/web/src/views/Panel.vue', "view\n");
        $db = memory_db();
        $project = create_project($db, 'Demo', $repo, 'main', '', 'WI');
        create_todo_ticket($db, 'Git and guard preflight', '', 'WI', (int) $project['id']);
        $db->exec("UPDATE tickets SET ticket_key = 'WI-9', status = 'need_help', help_note = 'Cursor agent did not start: The project directory is on WI-9 and has uncommitted changes.' WHERE ticket_key = 'WI-1'");
        $line = release_runner_blocks($db);
        check($line === 'sent back WI-9', 'unrelated changes were not cleared: ' . $line);
        $saved = row($db, 'WI-9');
        check($saved['status'] === 'todo' && str_contains((string) $saved['help_note'], 'Start the ticket over'), 'start-over instruction missing');
        check(!is_file($repo . '/web/src/views/Panel.vue'), 'the unrelated file stayed in the checkout');
        check(trim((string) shell_exec('git -C ' . escapeshellarg($repo) . ' status --porcelain')) === '', 'the checkout was left dirty');
    } finally {
        putenv('PROJECT_STORAGE');
        exec('rm -rf ' . escapeshellarg($repo) . ' ' . escapeshellarg($storage));
    }
});

test('a project skill can require a pull request section', function (): void {
    $skill = "# Agent helper\n\nRequired pull request section: `## Agent helper`\n";
    check(declared_pr_sections([$skill, "no rule here\n", $skill]) === ['Agent helper'], 'declared sections');
    check(declared_pr_sections(["Required pull request section: ## Browser check\n"]) === ['Browser check'], 'without backticks');
    $good = "## Testing\n\n`npm test`\n\n## Agent helper\n\n- `POST /hazards`: in /docs-json.\n";
    check(declared_section_problems(['Agent helper'], [$good]) === [], 'good body refused');
    check(declared_section_problems(['Agent helper'], ["## Testing\n\n`npm test`\n"]) !== [], 'missing section accepted');
    check(declared_section_problems(['Agent helper'], ["## Agent helper\n\n## Testing\n\n`npm test`\n"]) !== [], 'empty section accepted');
    check(declared_section_problems(['Agent helper'], ["## Agent helpers\n\nx\n"]) !== [], 'a different heading accepted');
    check(declared_section_problems(['Agent helper'], ["## Agent helper\r\n\r\n- x\r\n"]) === [], 'CRLF body refused');
    $dir = sys_get_temp_dir() . '/tr-declared-' . getmypid();
    @mkdir($dir, 0700, true);
    file_put_contents($dir . '/helper.md', $skill);
    try {
        $argv = agent_command([
            'agent_bin' => 'agent', 'php_binary' => '/usr/bin/php', 'app_root' => '/tr', 'repo_path' => '/repo',
            'base_branch' => 'main', 'skill_path' => '/tr/docs/skill.md',
            'documents' => [['role' => 'skill', 'title' => 'Agent helper coverage', 'path' => $dir . '/helper.md']],
        ], ['ticket_key' => 'FS-9', 'summary' => 'Add hazards', 'description' => '', 'help_note' => '']);
        check(str_contains(implode("\n", $argv), '`## Agent helper`'), 'prompt does not name the required section');
    } finally {
        exec('rm -rf ' . escapeshellarg($dir));
    }
});

test('a project skill can require build commands', function (): void {
    $skill = "# Build\n\nRequired build command: `cd web_backend && npm run build`\nRequired build command: `cd web_dashboard && npm run build`\n";
    check(declared_build_commands([$skill, "none\n", $skill]) === ['cd web_backend && npm run build', 'cd web_dashboard && npm run build'], 'build commands');
    check(declared_build_commands(["Required build command: npm run build\n"]) === [], 'needs backticks');
    $dir = sys_get_temp_dir() . '/tr-build-' . getmypid();
    @mkdir($dir, 0700, true);
    file_put_contents($dir . '/build.md', $skill);
    try {
        $argv = agent_command([
            'agent_bin' => 'agent', 'php_binary' => '/usr/bin/php', 'app_root' => '/tr', 'repo_path' => '/repo',
            'base_branch' => 'main', 'skill_path' => '/tr/docs/skill.md',
            'documents' => [['role' => 'skill', 'title' => 'Build check', 'path' => $dir . '/build.md']],
        ], ['ticket_key' => 'FS-9', 'summary' => 'Add hazards', 'description' => '', 'help_note' => '']);
        check(str_contains(implode("\n", $argv), '`cd web_dashboard && npm run build`'), 'prompt does not name the build');
        $ticks = 0;
        $out = capture_command($dir, 'sleep 31; echo built', 60, function () use (&$ticks): void { $ticks++; });
        check($out['code'] === 0 && $ticks >= 1, 'tick not called during a long command');
    } finally {
        exec('rm -rf ' . escapeshellarg($dir));
    }
});

test('the checker counts a changing Cursor chat as activity', function (): void {
    $root = sys_get_temp_dir() . '/tr-chats-' . getmypid();
    $session = 'c295b93a-52e5-4e1f-ab07-2bc179bec070';
    @mkdir($root . '/abc123/' . $session, 0700, true);
    $log = $root . '/agent.log';
    file_put_contents($log, '{"type":"thinking","session_id":"old-session-0001"}' . "\n" . '{"type":"tool_call","session_id":"' . $session . '"}' . "\n");
    try {
        check(agent_session_id($log) === $session, 'last session id');
        $now = time();
        touch($root . '/abc123/' . $session . '/store.db', $now - 20);
        touch($root . '/abc123/' . $session, $now - 900);
        check(cursor_chat_quiet_seconds($session, $now, $root) === 20, 'chat quiet seconds');
        check(cursor_chat_quiet_seconds('missing-session-1', $now, $root) === null, 'missing chat');
        check(agent_quiet_seconds_from(900, 20) === 20, 'chat activity ignored');
        check(agent_quiet_seconds_from(null, 20) === 20 && agent_quiet_seconds_from(900, null) === 900, 'nulls');
        check(agent_check(true, 1000, agent_quiet_seconds_from(900, 20), 45) === 'ok', 'live chat sent back');
        check(agent_check(true, 1000, agent_quiet_seconds_from(900, 600), 45) === 'quiet', 'quiet chat kept');
    } finally {
        exec('rm -rf ' . escapeshellarg($root));
    }
});

test('a ticket can set its own run limit', function (): void {
    check(clean_max_minutes('') === null && clean_max_minutes(' 180 ') === 180, 'clean limit');
    foreach (['0', '1441', '1.5', 'abc', '-5'] as $bad) {
        try {
            clean_max_minutes($bad);
            check(false, 'accepted ' . $bad);
        } catch (InvalidArgumentException) {
        }
    }
    putenv('WATCHDOG_MAX_MINUTES=45');
    check(ticket_max_minutes(['max_minutes' => 180]) === 180, 'own limit ignored');
    check(ticket_max_minutes(['max_minutes' => null]) === 45 && ticket_max_minutes([]) === 45, 'default limit');
    check(agent_check(true, 100 * 60, 10, ticket_max_minutes(['max_minutes' => 180])) === 'ok', 'own limit overran');
    check(agent_check(true, 100 * 60, 10, ticket_max_minutes([])) === 'overrun', 'default limit kept running');

    $db = memory_db();
    $t = create_todo_ticket($db, 'Long fix', 'Fix the build.');
    save_ticket_edit($db, $t['ticket_key'], ['summary' => 'Long fix', 'description' => 'Fix the build.', 'max_minutes' => '180']);
    check((int) load_ticket($db, $t['ticket_key'])['max_minutes'] === 180, 'limit not saved');
    check(ticket_input_from_row(load_ticket($db, $t['ticket_key']))['max_minutes'] === '180', 'limit not shown');
    save_ticket_edit($db, $t['ticket_key'], ['summary' => 'Long fix', 'description' => 'Fix the build.']);
    check((int) load_ticket($db, $t['ticket_key'])['max_minutes'] === 180, 'a form without the field cleared it');
    save_ticket_edit($db, $t['ticket_key'], ['summary' => 'Long fix', 'description' => 'Fix the build.', 'max_minutes' => '']);
    check(load_ticket($db, $t['ticket_key'])['max_minutes'] === null, 'blank did not clear it');
});

test('a busy CPU counts as agent activity', function (): void {
    check(abs(parse_cpu_time('0:03.15') - 3.15) < 0.001, 'm:ss');
    check(abs(parse_cpu_time('1:02:03.50') - 3723.5) < 0.001, 'h:mm:ss');
    check(abs(parse_cpu_time('1-00:00:01.00') - 86401.0) < 0.001, 'days');
    $state = sys_get_temp_dir() . '/tr-cpu-' . getmypid() . '.cpu';
    @unlink($state);
    try {
        check(agent_cpu_quiet_seconds($state, 50, 10.0, 1000) === null, 'first sample claimed work');
        check(agent_cpu_quiet_seconds($state, 50, 11.0, 1060) === null, 'idle agent claimed work');
        check(agent_cpu_quiet_seconds($state, 50, 70.0, 1120) === 0, 'busy tests not seen');
        check(agent_cpu_quiet_seconds($state, 50, 71.0, 1420) === 300, 'quiet time since work');
        check(agent_cpu_quiet_seconds($state, 77, 2.0, 1480) === null, 'a new agent kept the old sample');
        check(agent_cpu_quiet_seconds($state, 50, null, 1500) === null, 'unreadable cpu');
        check(process_tree_cpu_seconds(getmypid()) !== null, 'own cpu not read');
    } finally {
        @unlink($state);
    }
    $db = memory_db();
    $t = create_todo_ticket($db, 'Long fix', 'Fix the build.');
    $db->exec("UPDATE tickets SET status = 'in_progress', queue_order = 0 WHERE ticket_key = '" . $t['ticket_key'] . "'");
    return_quiet_ticket($db, $t['ticket_key'], 'Stopped by the checker.');
    check(load_ticket($db, $t['ticket_key'])['queue_order'] !== null, 'a quiet return lost its queue place');
});

test('report refuses files that differ only by case', function (): void {
    check(case_clash_problems(['docs/SKILL.md', 'docs/a.md', 'docs/skill.md']) !== [], 'clash accepted');
    check(str_contains(case_clash_problems(['docs/SKILL.md', 'docs/skill.md'])[0], 'docs/skill.md'), 'clash not named');
    check(case_clash_problems(['docs/SKILL.md', 'web/SKILL.md', 'docs/a.md']) === [], 'different folders refused');
    check(tracked_paths(sys_get_temp_dir() . '/no-such-repo-' . getmypid()) === null, 'missing repo');
});

test('a bug can reference the ticket it is in', function (): void {
    $db = memory_db();
    $orig = create_todo_ticket($db, 'Add hazards', 'Hazard register.');
    $other = create_todo_ticket($db, 'Other project ticket', 'x', 'T', 9);
    $bug = create_todo_ticket($db, 'Bug in hazards', 'Saving fails.');
    save_ticket_edit($db, $bug['ticket_key'], ['summary' => 'Bug in hazards', 'description' => 'Saving fails.', 'bug_of' => $orig['ticket_key']]);
    check(load_ticket($db, $bug['ticket_key'])['bug_of'] === $orig['ticket_key'], 'bug_of not saved');
    check(ticket_input_from_row(load_ticket($db, $bug['ticket_key']))['bug_of'] === $orig['ticket_key'], 'bug_of not shown');
    save_ticket_edit($db, $bug['ticket_key'], ['summary' => 'Bug in hazards', 'description' => 'Saving fails.']);
    check(load_ticket($db, $bug['ticket_key'])['bug_of'] === $orig['ticket_key'], 'a form without the field cleared it');
    foreach ([$bug['ticket_key'], $other['ticket_key'], 'T-999'] as $bad) {
        try {
            save_ticket_edit($db, $bug['ticket_key'], ['summary' => 'Bug in hazards', 'description' => 'Saving fails.', 'bug_of' => $bad]);
            check(false, 'accepted bug_of ' . $bad);
        } catch (InvalidArgumentException) {
        }
    }
    $db->prepare("UPDATE tickets SET status = 'done', pr_urls = 'https://github.com/o/r/pull/7', evidence = 'Command: npm test\nResult: exit 0' WHERE ticket_key = :k")
        ->execute(['k' => $orig['ticket_key']]);
    $log = ticket_agent_file($orig['ticket_key'], 'log');
    $hadLog = is_file($log);
    $saved = $hadLog ? file_get_contents($log) : null;
    file_put_contents($log, '{"type":"assistant","message":{"content":[{"type":"text","text":"Added HazardService and the /hazards page."}]}}' . "\n");
    try {
        $ref = bug_reference($db, $orig['ticket_key'], null);
        check(is_array($ref) && $ref['pr_urls'] === ['https://github.com/o/r/pull/7'], 'pull requests');
        check($ref['last_words'] === ['Added HazardService and the /hazards page.'], 'last words');
        $ticket = load_ticket($db, $bug['ticket_key']) + ['bug_ref' => $ref];
        $block = bug_prompt_block($ticket);
        foreach (['bug in ticket ' . $orig['ticket_key'], 'gh pr diff', $log, 'HazardService', 'exit 0'] as $needle) {
            check(str_contains($block, $needle), 'prompt lacks ' . $needle);
        }
        check(bug_prompt_block(['bug_of' => '']) === '', 'block for a normal ticket');
        check(str_contains(bug_prompt_block(['bug_of' => 'T-9', 'bug_ref' => null]), 'no longer on the board'), 'missing ref');
        check(bug_reference($db, 'T-404', null) === null, 'missing ticket');
    } finally {
        if ($hadLog) {
            file_put_contents($log, (string) $saved);
        } else {
            @unlink($log);
        }
    }
});

test('after merge commands run in the ticket checkout and failures land on the ticket', function (): void {
    $skill = "Required build command: `npm run build`\nAfter merge command: `cd web_backend && bash check.sh --apply coding_db`\n";
    check(declared_after_merge_commands([$skill, $skill, "none\n"]) === ['cd web_backend && bash check.sh --apply coding_db'], 'after merge commands');
    check(declared_build_commands([$skill]) === ['npm run build'], 'build commands mixed up');
    $repo = sys_get_temp_dir() . '/tr-aftermerge-' . getmypid();
    @mkdir($repo, 0700, true);
    $db = memory_db();
    $project = create_project($db, 'Gamma', $repo, 'main', '', 'G');
    $t = create_todo_ticket($db, 'Add table', 'x', 'G', (int) $project['id']);
    $checkout = ticket_worktree_path($repo, $t['ticket_key']);
    @mkdir($checkout, 0700, true);
    try {
        save_project_document($db, (int) $project['id'], 0, 'skill', 'Migrations', "After merge command: `touch merged.txt`\n");
        run_after_merge_commands($db, project_by_id($db, (int) $project['id']), $t['ticket_key']);
        check(is_file($checkout . '/merged.txt'), 'command did not run in the checkout');
        check(trim((string) load_ticket($db, $t['ticket_key'])['help_note']) === '', 'success left a note');
        save_project_document($db, (int) $project['id'], 0, 'skill', 'Broken', "After merge command: `ls /no-such-dir-for-tr-test`\n");
        run_after_merge_commands($db, project_by_id($db, (int) $project['id']), $t['ticket_key']);
        check(str_contains((string) load_ticket($db, $t['ticket_key'])['help_note'], 'After merge command failed'), 'failure not noted');
    } finally {
        exec('rm -rf ' . escapeshellarg($repo) . ' ' . escapeshellarg($checkout));
        @rmdir(dirname($checkout));
    }
});

test('browser check evidence comes from chrome-devtools calls in the latest run', function (): void {
    $ev = static function (string $tool, array $args, string $text, bool $error = false): string {
        return json_encode(['type' => 'tool_call', 'subtype' => 'completed', 'tool_call' => ['mcpToolCall' => [
            'args' => ['name' => 'chrome-devtools-' . $tool, 'args' => $args, 'toolName' => $tool, 'serverIdentifier' => 'chrome-devtools'],
            'result' => ['success' => ['content' => [['text' => ['text' => $text]]], 'isError' => $error]],
        ]]]) . "\n";
    };
    $login = $ev('navigate_page', ['url' => 'http://127.0.0.1:5000/risk'], "## Pages\n1: App (http://127.0.0.1:5000/login?redirect=/risk) [selected]");
    $console = $ev('list_console_messages', [], '## Console messages');
    $page = $ev('navigate_page', ['url' => 'http://127.0.0.1:5000/risk'], "## Pages\n1: Risk (http://127.0.0.1:5000/risk) [selected]");
    $click = $ev('click', ['uid' => '1_4'], 'ok');
    $network = $ev('list_network_requests', [], '## Network requests');
    $remote = $ev('navigate_page', [], "## Pages\n1: X (https://example.com/a) [selected]");

    $seen = browser_check_evidence($login . $console);
    check(!$seen['page'] && $seen['console'], 'a sign-in page counted as an app page');
    check(browser_check_problems($login . $console, 'x') !== [], 'sign-in only passed');
    check(!browser_check_evidence($remote)['page'], 'a remote site counted');
    check(!browser_check_evidence($ev('navigate_page', [], "1: R (http://127.0.0.1:5000/risk) [selected]", true))['page'], 'a failed call counted');
    $full = $login . $page . $click . $console . $network;
    check(browser_check_problems($full, 'x') === [], 'a full check was refused');
    $signedIn = $ev('click', ['uid' => '1_13'], 'Successfully clicked on the element Page navigated to http://localhost:3003/plan/legal-register within the same tab.');
    check(browser_check_evidence($signedIn)['pages'] === ['http://localhost:3003/plan/legal-register'], 'navigation after a click not read');
    $snap = $ev('take_snapshot', [], 'uid=1_0 RootWebArea "Docs" url="http://localhost:3003/login?redirect=/x"');
    check(!browser_check_evidence($snap)['page'], 'a sign-in snapshot counted');
    $helper = $ev('evaluate_script', ['function' => '() => window.__appControl.set_fields({a:1})'], 'ok');
    check(browser_check_evidence($helper)['acted'], 'the agent helper did not count as acting');
    $old = "[2026-01-01T00:00:00+00:00] FS-1 started\n" . $full . "[2026-01-02T00:00:00+00:00] FS-1 started\n" . $login;
    check(browser_check_problems(latest_run_log($old), 'x') !== [], 'an earlier run counted');
    $skill = "Required browser check for changes in: `web_dashboard/src/`, `web_backend/src/`\nApp start command: `bash app.sh start`\nTicket cleanup command: `bash app.sh drop --key {key}`\n";
    check(declared_browser_check_paths([$skill]) === ['web_dashboard/src/', 'web_backend/src/'], 'paths');
    check(declared_app_start_command([$skill]) === 'bash app.sh start', 'start command');
    check(declared_cleanup_commands([$skill]) === ['bash app.sh drop --key {key}'], 'cleanup command');
    check(changes_need_browser_check(['web_backend/src/a.ts'], ['web_backend/src/']), 'backend change');
    check(!changes_need_browser_check(['docs/a.md', 'web_backend/test/a.ts'], ['web_backend/src/']), 'docs change');
});

test('ticket cleanup runs the declared cleanup command once per run', function (): void {
    $db = memory_db();
    $repo = sys_get_temp_dir() . '/tr-cleanup-' . bin2hex(random_bytes(4));
    mkdir($repo, 0700, true);
    $project = create_project($db, 'Delta', $repo, 'main', '', 'D');
    $t = create_todo_ticket($db, 'Thing', 'x', 'D', (int) $project['id']);
    $marker = ticket_agent_file($t['ticket_key'], 'cleaned');
    @unlink($marker);
    try {
        save_project_document($db, (int) $project['id'], 0, 'skill', 'App', "Ticket cleanup command: `printf %s {key} >> dropped.txt`\n");
        run_ticket_cleanup_commands($db, $t['ticket_key']);
        run_ticket_cleanup_commands($db, $t['ticket_key']);
        check(trim((string) @file_get_contents($repo . '/dropped.txt')) === $t['ticket_key'], 'cleanup did not run exactly once with the key');
    } finally {
        @unlink($marker);
        exec('rm -rf ' . escapeshellarg($repo));
    }
});

test('committed conflict markers are refused', function (): void {
    $repo = sys_get_temp_dir() . '/tr-conflict-' . bin2hex(random_bytes(4));
    mkdir($repo, 0700, true);
    try {
        exec('cd ' . escapeshellarg($repo) . ' && git init -q && git config user.email t@t && git config user.name t'
            . ' && printf "a\n=======\nb\n" > ok.md && git add . && git commit -qm one');
        check(conflict_marker_problems($repo) === [], 'a plain ======= line was refused');
        exec('cd ' . escapeshellarg($repo) . ' && printf "<<<<<<< HEAD\nx\n=======\ny\n>>>>>>> main\n" > bad.md && git add . && git commit -qm two');
        $problems = conflict_marker_problems($repo);
        check($problems !== [] && str_contains($problems[0], 'bad.md:1'), 'markers not found');
    } finally {
        exec('rm -rf ' . escapeshellarg($repo));
    }
});

echo "\n{$passed} passed, {$failed} failed\n";
exit($failed === 0 ? 0 : 1);
