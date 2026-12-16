<?php

declare(strict_types=1);

require_once __DIR__ . '/evidence.php';
require_once __DIR__ . '/workitems.php';
require_once __DIR__ . '/projects.php';

function migrate_tickets(PDO $db): void
{
    $db->exec(
        'CREATE TABLE IF NOT EXISTS tickets (
            id INTEGER PRIMARY KEY,
            ticket_key TEXT NOT NULL UNIQUE,
            summary TEXT NOT NULL DEFAULT "",
            description TEXT NOT NULL DEFAULT "",
            status TEXT NOT NULL DEFAULT "todo",
            help_note TEXT NOT NULL DEFAULT "",
            pr_urls TEXT NOT NULL DEFAULT "",
            evidence TEXT NOT NULL DEFAULT "",
            pr_comments TEXT NOT NULL DEFAULT "",
            claim_boost INTEGER NOT NULL DEFAULT 0,
            review_epoch TEXT NOT NULL DEFAULT "",
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )'
    );
    $db->exec(
        'CREATE TABLE IF NOT EXISTS ticket_seq (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            n INTEGER NOT NULL
        )'
    );
    $db->exec(
        'CREATE TABLE IF NOT EXISTS attachments (
            id INTEGER PRIMARY KEY,
            ticket_key TEXT NOT NULL,
            filename TEXT NOT NULL,
            stored_name TEXT NOT NULL UNIQUE,
            mime TEXT NOT NULL DEFAULT "application/octet-stream",
            size INTEGER NOT NULL,
            created_at TEXT NOT NULL
        )'
    );
    migrate_work_items($db);
    ensure_ticket_columns($db);
    migrate_projects($db);
    migrate_drafts($db);
    migrate_resources($db);
}

function ensure_ticket_columns(PDO $db): void
{
    $columns = [];
    foreach ($db->query('PRAGMA table_info(tickets)')->fetchAll(PDO::FETCH_ASSOC) as $col) {
        $columns[(string) $col['name']] = true;
    }
    $add = [
        'pr_comments' => 'TEXT NOT NULL DEFAULT ""',
        'claim_boost' => 'INTEGER NOT NULL DEFAULT 0',
        'review_epoch' => 'TEXT NOT NULL DEFAULT ""',
        'checker_returns' => 'INTEGER NOT NULL DEFAULT 0',
        'quiet_returns' => 'INTEGER NOT NULL DEFAULT 0',
        // Optional per-ticket run limit in minutes. NULL uses WATCHDOG_MAX_MINUTES.
        'max_minutes' => 'INTEGER',
        // The ticket this one is a bug in. The agent gets that ticket's log, pull requests and changes.
        'bug_of' => 'TEXT NOT NULL DEFAULT ""',
    ];
    foreach ($add as $name => $ddl) {
        if (!isset($columns[$name])) {
            $db->exec('ALTER TABLE tickets ADD COLUMN ' . $name . ' ' . $ddl);
        }
    }
}

function ticket_fields(string $summary, string $description): array
{
    $summary = trim(preg_replace('/\s+/', ' ', $summary) ?? $summary);
    $description = trim($description);
    if ($summary === '') {
        throw new InvalidArgumentException('A ticket needs a title.');
    }
    if (text_length($summary) > 250) {
        throw new InvalidArgumentException('The title must be 250 characters or fewer.');
    }
    if (text_length($description) > 8000) {
        throw new InvalidArgumentException('The details must be 8000 characters or fewer.');
    }
    return [$summary, $description];
}

function load_ticket(PDO $db, string $key): array
{
    $stmt = $db->prepare('SELECT * FROM tickets WHERE ticket_key = :key');
    $stmt->execute(['key' => $key]);
    $row = $stmt->fetch(PDO::FETCH_ASSOC);
    if (!$row) {
        throw new InvalidArgumentException('That ticket does not exist.');
    }
    return $row;
}

function require_editable(PDO $db, string $key): array
{
    $row = load_ticket($db, $key);
    if ($row['status'] === 'in_progress') {
        throw new InvalidArgumentException('A ticket that is in progress cannot be edited.');
    }
    return $row;
}

function list_tickets(PDO $db, ?int $projectId = null): array
{
    if ($projectId === null) {
        return $db->query(
            'SELECT * FROM tickets ORDER BY created_at ASC, id ASC'
        )->fetchAll();
    }
    $stmt = $db->prepare(
        'SELECT * FROM tickets WHERE project_id = :project ORDER BY created_at ASC, id ASC'
    );
    $stmt->execute(['project' => $projectId]);
    return $stmt->fetchAll();
}

function claim_next_ticket(PDO $db, ?array $projectIds = null): ?array
{
    // null claims any project (php bin/run.php). A list claims only those projects. Empty claims none.
    // A project claims another ticket only while it has fewer in progress than its limit. Dependencies still apply.
    if ($projectIds !== null && $projectIds === []) {
        return null;
    }
    // BEGIN IMMEDIATE takes the write lock before the empty check.
    // https://www.sqlite.org/lang_transaction.html
    $db->exec('BEGIN IMMEDIATE');
    try {
        $used = [];
        foreach ($db->query("SELECT project_id FROM tickets WHERE status = 'in_progress'")->fetchAll(PDO::FETCH_ASSOC) as $busy) {
            $pid = (int) ($busy['project_id'] ?? 0);
            $used[$pid] = ($used[$pid] ?? 0) + 1;
        }
        $sql = "SELECT * FROM tickets WHERE status = 'todo'";
        $params = [];
        if ($projectIds !== null) {
            [$in, $params] = sql_int_in('project', $projectIds);
            $sql .= ' AND project_id IN (' . $in . ')';
        }
        // Review feedback first, then a position set on the board, then oldest, then file order.
        $sql .= ' ORDER BY CASE WHEN COALESCE(claim_boost, 0) > 0 THEN 0 ELSE 1 END,
                      COALESCE(claim_boost, 0) ASC,
                      CASE WHEN queue_order IS NULL THEN 1 ELSE 0 END,
                      queue_order ASC,
                      created_at ASC,
                      CASE WHEN sort_order IS NULL THEN 1 ELSE 0 END,
                      sort_order ASC,
                      id ASC';
        $select = $db->prepare($sql);
        $select->execute($params);
        $todos = $select->fetchAll(PDO::FETCH_ASSOC);
        $limits = [];
        $open = [];
        foreach ($todos as $candidate) {
            $pid = (int) ($candidate['project_id'] ?? 0);
            if (!isset($limits[$pid])) {
                $limits[$pid] = project_parallel($db, $pid);
            }
            if (($used[$pid] ?? 0) >= $limits[$pid]) {
                continue;
            }
            $open[] = $candidate;
        }
        $row = next_ready_ticket($open, ticket_status_map($db));
        if ($row === null) {
            $db->exec('COMMIT');
            return null;
        }
        $now = gmdate('c');
        $stmt = $db->prepare(
            "UPDATE tickets SET status = 'in_progress', queue_order = NULL, updated_at = :now
             WHERE id = :id AND status = 'todo'"
        );
        $stmt->execute(['now' => $now, 'id' => $row['id']]);
        if ($stmt->rowCount() !== 1) {
            $db->exec('COMMIT');
            return null;
        }
        $db->exec('COMMIT');
        $row['status'] = 'in_progress';
        $row['updated_at'] = $now;
        return $row;
    } catch (Throwable $e) {
        if ($db->inTransaction()) {
            $db->exec('ROLLBACK');
        }
        throw $e;
    }
}

/**
 * The first to-do ticket whose dependencies are all done. Order is the caller's.
 *
 * @param list<array<string, mixed>> $todos
 * @param array<string, string> $statusByKey
 */
function next_ready_ticket(array $todos, array $statusByKey): ?array
{
    foreach ($todos as $row) {
        if (dependency_blockers($row, $statusByKey) === []) {
            return $row;
        }
    }
    return null;
}

function parse_report_args(array $argv): array
{
    $key = '';
    $status = '';
    $note = '';
    $testCmd = '';
    $cypressCmd = '';
    $cypressSkip = '';
    $cypressPr = '';
    $prs = [];
    $count = count($argv);
    for ($i = 1; $i < $count; $i++) {
        $arg = $argv[$i];
        $value = $argv[$i + 1] ?? '';
        if ($arg === '--key') {
            $key = $value;
            $i++;
            continue;
        }
        if ($arg === '--status') {
            $status = $value;
            $i++;
            continue;
        }
        if ($arg === '--note') {
            $note = $value;
            $i++;
            continue;
        }
        if ($arg === '--pr') {
            $prs[] = $value;
            $i++;
            continue;
        }
        if ($arg === '--test-cmd') {
            $testCmd = $value;
            $i++;
            continue;
        }
        if ($arg === '--cypress-cmd') {
            $cypressCmd = $value;
            $i++;
            continue;
        }
        if ($arg === '--cypress-skip') {
            $cypressSkip = $value;
            $i++;
            continue;
        }
        if ($arg === '--cypress-pr') {
            $cypressPr = $value;
            $i++;
            continue;
        }
        throw new InvalidArgumentException('Unknown argument ' . $arg);
    }
    if ($key === '' || $status === '') {
        throw new InvalidArgumentException('Usage: report.php --key KEY --status done --pr URL --test-cmd COMMAND [--cypress-cmd COMMAND --cypress-pr URL | --cypress-skip REASON] | report.php --key KEY --status need_help --note TEXT');
    }
    return [
        'key' => $key,
        'status' => $status,
        'note' => $note,
        'pr' => $prs,
        'test_cmd' => $testCmd,
        'cypress_cmd' => $cypressCmd,
        'cypress_skip' => $cypressSkip,
        'cypress_pr' => $cypressPr,
    ];
}

function report_ticket(PDO $db, string $key, string $status, array $prUrls, string $note, string $evidence = '', bool $merged = false): void
{
    if ($status !== 'done' && $status !== 'need_help') {
        throw new InvalidArgumentException('Status must be done or need_help.');
    }
    $urls = [];
    foreach ($prUrls as $url) {
        $url = trim((string) $url);
        if ($url !== '') {
            $urls[] = $url;
        }
    }
    $note = trim($note);
    $evidence = trim($evidence);
    if ($status === 'done' && $urls === []) {
        throw new InvalidArgumentException('done requires a pull request URL.');
    }
    if ($status === 'done') {
        $problems = evidence_problems($evidence);
        if ($problems !== []) {
            throw new InvalidArgumentException(implode(' ', $problems));
        }
    }
    if ($status === 'need_help' && $note === '') {
        throw new InvalidArgumentException('need_help requires a note.');
    }

    $stmt = $db->prepare('SELECT status FROM tickets WHERE ticket_key = :key');
    $stmt->execute(['key' => $key]);
    $current = $stmt->fetch(PDO::FETCH_ASSOC);
    if (!$current || $current['status'] !== 'in_progress') {
        throw new InvalidArgumentException('Only an in-progress ticket can be reported.');
    }

    $now = gmdate('c');
    // The agent reports done when the pull request is open. The ticket then waits in review
    // until that pull request is approved. Auto-approve merges first and stores done.
    // need_help keeps any saved review comments.
    if ($status === 'done') {
        $stored = $merged ? 'done' : 'in_review';
        $update = $db->prepare(
            "UPDATE tickets SET status = :status, help_note = '', pr_urls = :prs, evidence = :evidence,
                claim_boost = 0, queue_order = NULL, review_epoch = :epoch, quiet_returns = 0, updated_at = :now
             WHERE ticket_key = :key AND status = 'in_progress'"
        );
        $update->execute([
            'status' => $stored,
            'prs' => implode("\n", $urls),
            'evidence' => $evidence,
            'epoch' => $now,
            'now' => $now,
            'key' => $key,
        ]);
    } else {
        $update = $db->prepare(
            "UPDATE tickets SET status = 'need_help', help_note = :note, pr_urls = '', evidence = '',
                review_epoch = '', queue_order = NULL, updated_at = :now
             WHERE ticket_key = :key AND status = 'in_progress'"
        );
        $update->execute(['note' => $note, 'now' => $now, 'key' => $key]);
    }
    if ($update->rowCount() !== 1) {
        throw new InvalidArgumentException('Only an in-progress ticket can be reported.');
    }
}

function stop_running_ticket(PDO $db, string $key, string $reason = 'Stopped from the board.'): void
{
    $row = load_ticket($db, $key);
    if ($row['status'] !== 'in_progress') {
        throw new InvalidArgumentException('Only a ticket that is running can be stopped.');
    }
    $pidPath = ticket_agent_file($key, 'pid');
    $pid = is_file($pidPath) ? (int) trim((string) file_get_contents($pidPath)) : 0;
    $agent = getenv('AGENT_BIN');
    $bin = basename(is_string($agent) && $agent !== '' ? $agent : 'agent');
    if (pid_matches($pid, $bin)) {
        stop_process($pid);
    }
    $log = ticket_agent_file($key, 'log');
    $dir = dirname($log);
    if (!is_dir($dir)) {
        mkdir($dir, 0700, true);
    }
    file_put_contents($log, '[' . gmdate('c') . '] ' . $reason . "\n", FILE_APPEND);
    $note = trim((string) ($row['help_note'] ?? ''));
    $line = $reason;
    if (!str_contains($note, $line)) {
        $note = $note === '' ? $line : $note . "\n\n" . $line;
    }
    $update = $db->prepare(
        "UPDATE tickets SET status = 'todo', help_note = :note, queue_order = NULL, updated_at = :now
         WHERE ticket_key = :key AND status = 'in_progress'"
    );
    $update->execute(['note' => $note, 'now' => gmdate('c'), 'key' => $key]);
    if ($update->rowCount() !== 1) {
        throw new InvalidArgumentException('Only a ticket that is running can be stopped.');
    }
}

function requeue_ticket(PDO $db, string $key, string $answer): void
{
    $stmt = $db->prepare("SELECT help_note FROM tickets WHERE ticket_key = :key AND status = 'need_help'");
    $stmt->execute(['key' => $key]);
    $row = $stmt->fetch(PDO::FETCH_ASSOC);
    if (!$row) {
        throw new InvalidArgumentException('Only a need_help ticket can go back to todo.');
    }
    $answer = trim($answer);
    $note = (string) $row['help_note'];
    if ($answer !== '') {
        $note = rtrim($note) . "\n\nAnswer: " . $answer;
    }
    $update = $db->prepare(
        "UPDATE tickets SET status = 'todo', help_note = :note, queue_order = NULL, updated_at = :now
         WHERE ticket_key = :key AND status = 'need_help'"
    );
    $update->execute(['note' => $note, 'now' => gmdate('c'), 'key' => $key]);
    if ($update->rowCount() !== 1) {
        throw new InvalidArgumentException('Only a need_help ticket can go back to todo.');
    }
}

/** Put an in-progress ticket back in to-do after the checker stopped a silent agent. Counts the return and keeps its place in the queue. */
function return_quiet_ticket(PDO $db, string $key, string $note): void
{
    $update = $db->prepare(
        "UPDATE tickets SET status = 'todo', help_note = :note,
            quiet_returns = COALESCE(quiet_returns, 0) + 1, updated_at = :now
         WHERE ticket_key = :key AND status = 'in_progress'"
    );
    $update->execute(['note' => trim($note), 'now' => gmdate('c'), 'key' => $key]);
    if ($update->rowCount() !== 1) {
        throw new InvalidArgumentException('Only an in-progress ticket can go back to todo.');
    }
}

function ticket_columns(): array
{
    return [
        'todo' => 'To do',
        'in_progress' => 'In progress',
        'in_review' => 'In review',
        'need_help' => 'Blocked / need help',
        'done' => 'Done',
    ];
}

function ticket_prefix_ok(string $prefix): bool
{
    return preg_match('/\A[A-Za-z][A-Za-z0-9]{0,9}\z/', $prefix) === 1;
}

/** Store a to-do ticket and return the row fields. The key is assigned here. No remote call. */
function create_todo_ticket(PDO $db, string $summary, string $description, string $prefix = 'T', int $projectId = 0): array
{
    [$summary, $description] = ticket_fields($summary, $description);
    if (!ticket_prefix_ok($prefix)) {
        throw new InvalidArgumentException('Ticket prefix must start with a letter and use only letters and digits.');
    }

    $now = gmdate('c');
    $db->exec('BEGIN IMMEDIATE');
    try {
        $db->exec('INSERT INTO ticket_seq (id, n) VALUES (1, 0) ON CONFLICT(id) DO NOTHING');
        $db->exec('UPDATE ticket_seq SET n = n + 1 WHERE id = 1');
        $n = (int) $db->query('SELECT n FROM ticket_seq WHERE id = 1')->fetchColumn();
        $key = $prefix . '-' . $n;
        $insert = $db->prepare(
            'INSERT INTO tickets (
                ticket_key, summary, description, status, help_note, pr_urls, evidence, created_at, updated_at, project_id
            ) VALUES (
                :ticket_key, :summary, :description, "todo", "", "", "", :created_at, :updated_at, :project_id
            )'
        );
        $insert->execute([
            'ticket_key' => $key,
            'summary' => $summary,
            'description' => $description,
            'created_at' => $now,
            'updated_at' => $now,
            'project_id' => $projectId,
        ]);
        $db->exec('COMMIT');
    } catch (Throwable $e) {
        if ($db->inTransaction()) {
            $db->exec('ROLLBACK');
        }
        throw $e;
    }

    return [
        'ticket_key' => $key,
        'summary' => $summary,
        'description' => $description,
        'status' => 'todo',
    ];
}

function update_ticket(PDO $db, string $key, string $summary, string $description): void
{
    require_editable($db, $key);
    [$summary, $description] = ticket_fields($summary, $description);
    $stmt = $db->prepare(
        'UPDATE tickets SET summary = :summary, description = :description, updated_at = :now
         WHERE ticket_key = :key AND status != "in_progress"'
    );
    $stmt->execute([
        'summary' => $summary,
        'description' => $description,
        'now' => gmdate('c'),
        'key' => $key,
    ]);
    if ($stmt->rowCount() === 1) {
        return;
    }
    $current = load_ticket($db, $key);
    if ($current['status'] === 'in_progress' || $current['summary'] !== $summary || $current['description'] !== $description) {
        throw new InvalidArgumentException('A ticket that is in progress cannot be edited.');
    }
}

/** @param array<string, mixed> $ticket */
function queue_value(array $ticket): ?int
{
    if (!array_key_exists('queue_order', $ticket) || $ticket['queue_order'] === null || $ticket['queue_order'] === '') {
        return null;
    }
    return (int) $ticket['queue_order'];
}

/** @param array<string, mixed> $left @param array<string, mixed> $right */
function ticket_age_order(array $left, array $right): int
{
    $cmp = strcmp((string) ($left['created_at'] ?? ''), (string) ($right['created_at'] ?? ''));
    if ($cmp !== 0) {
        return $cmp;
    }
    $leftMissing = !isset($left['sort_order']) || $left['sort_order'] === null || $left['sort_order'] === '';
    $rightMissing = !isset($right['sort_order']) || $right['sort_order'] === null || $right['sort_order'] === '';
    if ($leftMissing !== $rightMissing) {
        return $leftMissing <=> $rightMissing;
    }
    if (!$leftMissing && (int) $left['sort_order'] !== (int) $right['sort_order']) {
        return (int) $left['sort_order'] <=> (int) $right['sort_order'];
    }
    return ((int) ($left['id'] ?? 0)) <=> ((int) ($right['id'] ?? 0));
}

/**
 * To-do order is also the claim order: review feedback, then a board position, then oldest, then file order.
 *
 * @param array<string, mixed> $left
 * @param array<string, mixed> $right
 */
function todo_order(array $left, array $right): int
{
    $leftBoost = (int) ($left['claim_boost'] ?? 0) > 0 ? 0 : 1;
    $rightBoost = (int) ($right['claim_boost'] ?? 0) > 0 ? 0 : 1;
    if ($leftBoost !== $rightBoost) {
        return $leftBoost <=> $rightBoost;
    }
    if ($leftBoost === 0) {
        $cmp = ((int) $left['claim_boost']) <=> ((int) $right['claim_boost']);
        if ($cmp !== 0) {
            return $cmp;
        }
    }
    $leftQueue = queue_value($left);
    $rightQueue = queue_value($right);
    if (($leftQueue === null) !== ($rightQueue === null)) {
        return $leftQueue === null ? 1 : -1;
    }
    if ($leftQueue !== null && $leftQueue !== $rightQueue) {
        return $leftQueue <=> $rightQueue;
    }
    return ticket_age_order($left, $right);
}

/**
 * @param list<array<string, mixed>> $cards
 * @return list<array<string, mixed>>
 */
function order_column(array $cards, string $status): array
{
    $cards = array_values($cards);
    if ($status === 'todo') {
        usort($cards, 'todo_order');
        return $cards;
    }
    $manual = false;
    foreach ($cards as $card) {
        if (queue_value($card) !== null) {
            $manual = true;
            break;
        }
    }
    usort($cards, function (array $left, array $right) use ($manual): int {
        if ($manual) {
            $leftQueue = queue_value($left);
            $rightQueue = queue_value($right);
            if (($leftQueue === null) !== ($rightQueue === null)) {
                return $leftQueue === null ? 1 : -1;
            }
            if ($leftQueue !== null && $leftQueue !== $rightQueue) {
                return $leftQueue <=> $rightQueue;
            }
        }
        $cmp = strcmp((string) ($right['updated_at'] ?? ''), (string) ($left['updated_at'] ?? ''));
        if ($cmp !== 0) {
            return $cmp;
        }
        return ((int) ($right['id'] ?? 0)) <=> ((int) ($left['id'] ?? 0));
    });
    return $cards;
}

/** Move a ticket within its column. In To do this is the order the runner claims, after review feedback. */
function move_ticket(PDO $db, string $key, string $direction, ?int $position = null): void
{
    $row = load_ticket($db, $key);
    if ($row['status'] === 'in_progress') {
        throw new InvalidArgumentException('A ticket that is in progress cannot be reordered.');
    }
    if (!in_array($direction, ['up', 'down', 'place'], true)) {
        throw new InvalidArgumentException('Unknown move.');
    }
    $status = (string) $row['status'];
    $ordered = order_column(array_values(array_filter(
        list_tickets($db),
        fn (array $ticket): bool => (string) $ticket['status'] === $status
    )), $status);
    $index = null;
    foreach ($ordered as $i => $ticket) {
        if ((string) $ticket['ticket_key'] === $key) {
            $index = $i;
            break;
        }
    }
    if ($index === null) {
        throw new InvalidArgumentException('That ticket does not exist.');
    }
    $last = count($ordered) - 1;
    if ($direction === 'up') {
        $to = $index - 1;
    } elseif ($direction === 'down') {
        $to = $index + 1;
    } else {
        if ($position === null) {
            throw new InvalidArgumentException('Enter a position.');
        }
        $to = min($last, max(0, $position - 1));
    }
    if ($to < 0 || $to > $last || $to === $index) {
        return;
    }
    if ($status === 'todo') {
        $fromBoost = (int) ($ordered[$index]['claim_boost'] ?? 0) > 0;
        $toBoost = (int) ($ordered[$to]['claim_boost'] ?? 0) > 0;
        if ($fromBoost !== $toBoost) {
            throw new InvalidArgumentException('Review feedback stays ahead of the other to-do tickets.');
        }
    }
    $moved = $ordered[$index];
    array_splice($ordered, $index, 1);
    array_splice($ordered, $to, 0, [$moved]);
    $db->exec('BEGIN IMMEDIATE');
    try {
        $stmt = $db->prepare('UPDATE tickets SET queue_order = :n WHERE ticket_key = :key');
        foreach ($ordered as $n => $ticket) {
            $stmt->execute(['n' => $n, 'key' => $ticket['ticket_key']]);
        }
        $db->exec('COMMIT');
    } catch (Throwable $e) {
        if ($db->inTransaction()) {
            $db->exec('ROLLBACK');
        }
        throw $e;
    }
}

/**
 * Delete a ticket that is not in progress, its files, and any dependency on it.
 *
 * @return list<string> Tickets that no longer depend on it
 */
function delete_ticket(PDO $db, string $key, string $directory): array
{
    $row = load_ticket($db, $key);
    if ($row['status'] === 'in_progress') {
        throw new InvalidArgumentException('A ticket that is in progress cannot be deleted.');
    }
    $db->exec('BEGIN IMMEDIATE');
    try {
        $files = list_ticket_attachments($db, $key);
        $affected = detach_ticket($db, $key, (int) ($row['project_id'] ?? 0));
        $db->prepare('DELETE FROM attachments WHERE ticket_key = :key')->execute(['key' => $key]);
        $deleted = $db->prepare('DELETE FROM tickets WHERE ticket_key = :key AND status != "in_progress"');
        $deleted->execute(['key' => $key]);
        if ($deleted->rowCount() !== 1) {
            throw new InvalidArgumentException('A ticket that is in progress cannot be deleted.');
        }
        $db->exec('COMMIT');
    } catch (Throwable $e) {
        if ($db->inTransaction()) {
            $db->exec('ROLLBACK');
        }
        throw $e;
    }
    foreach ($files as $file) {
        $stored = (string) $file['stored_name'];
        if (preg_match('/\A[a-f0-9]{32}\z/', $stored) === 1) {
            $path = $directory . '/' . $stored;
            if (is_file($path)) {
                unlink($path);
            }
        }
    }
    return $affected;
}

/** @return array<string, array<string, mixed>> */
function tickets_by_key(PDO $db, ?int $projectId = null): array
{
    $map = [];
    foreach (list_tickets($db, $projectId) as $row) {
        $map[(string) $row['ticket_key']] = $row;
    }
    return $map;
}

/** @return list<string> */
function detach_ticket(PDO $db, string $key, ?int $projectId = null): array
{
    $affected = [];
    $now = gmdate('c');
    foreach (tickets_by_key($db, $projectId) as $id => $row) {
        if ($id === $key) {
            continue;
        }
        $deps = ticket_dependencies($row);
        $spec = ticket_spec($row);
        $newDeps = array_values(array_filter($deps, fn (string $dep): bool => $dep !== $key));
        $specChanged = false;
        if ($spec !== null) {
            if (isset($spec['depends_on']) && is_array($spec['depends_on'])) {
                $filtered = array_values(array_filter(
                    $spec['depends_on'],
                    fn (mixed $dep): bool => (string) $dep !== $key
                ));
                if ($filtered !== array_values($spec['depends_on'])) {
                    $spec['depends_on'] = $filtered;
                    $specChanged = true;
                }
            }
            $context = is_array($spec['context'] ?? null) ? $spec['context'] : [];
            foreach (['builds_on', 'needed_by'] as $field) {
                if (!is_array($context[$field] ?? null)) {
                    continue;
                }
                $filtered = array_values(array_filter(
                    $context[$field],
                    fn (mixed $entry): bool => !is_array($entry) || (string) ($entry['id'] ?? '') !== $key
                ));
                if (count($filtered) !== count($context[$field])) {
                    $context[$field] = $filtered;
                    $specChanged = true;
                }
            }
            if ($specChanged) {
                if ($context === []) {
                    unset($spec['context']);
                } else {
                    $spec['context'] = $context;
                }
                store_spec($db, $id, $spec);
            }
        }
        if ($newDeps !== $deps) {
            $db->prepare('UPDATE tickets SET depends_on = :deps, updated_at = :now WHERE ticket_key = :key')->execute([
                'deps' => implode(',', $newDeps),
                'now' => $now,
                'key' => $id,
            ]);
            $affected[] = $id;
        }
    }
    return $affected;
}

function store_spec(PDO $db, string $key, array $spec): void
{
    $db->prepare('UPDATE tickets SET spec = :spec WHERE ticket_key = :key')->execute([
        'spec' => json_encode($spec, JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE | JSON_THROW_ON_ERROR),
        'key' => $key,
    ]);
}

/** The shape the edit form posts and redisplays. @param array<string, mixed> $post */
function ticket_input_from_post(array $post): array
{
    $deps = $post['depends_on'] ?? [];
    if (is_string($deps)) {
        $deps = preg_split('/\s*,\s*/', $deps) ?: [];
    }
    if (!is_array($deps)) {
        $deps = [];
    }
    return [
        'summary' => (string) ($post['summary'] ?? ''),
        'description' => (string) ($post['description'] ?? ''),
        'epic' => (string) ($post['epic'] ?? ''),
        'phase' => (string) ($post['phase'] ?? ''),
        'priority' => (string) ($post['priority'] ?? ''),
        'estimate' => (string) ($post['estimate'] ?? ''),
        'max_minutes' => (string) ($post['max_minutes'] ?? ''),
        'bug_of' => (string) ($post['bug_of'] ?? ''),
        'depends_on' => array_map(fn (mixed $dep): string => trim((string) $dep), $deps),
        'goal' => (string) ($post['goal'] ?? ''),
        'short_name' => (string) ($post['short_name'] ?? ''),
        'why' => (string) ($post['why'] ?? ''),
        'provides' => (string) ($post['provides'] ?? ''),
        'terms' => (string) ($post['terms'] ?? ''),
        'scope_in' => (string) ($post['scope_in'] ?? ''),
        'scope_out' => (string) ($post['scope_out'] ?? ''),
        'deliverables' => (string) ($post['deliverables'] ?? ''),
        'tools' => (string) ($post['tools'] ?? ''),
        'entities' => (string) ($post['entities'] ?? ''),
        'decisions' => (string) ($post['decisions'] ?? ''),
        'looks' => (string) ($post['looks'] ?? ''),
        'checks' => (string) ($post['checks'] ?? ''),
        'dod' => (string) ($post['dod'] ?? ''),
        'requirements' => (string) ($post['requirements'] ?? ''),
        'criteria' => posted_rows($post, ['ac_id' => 'id', 'ac_criterion' => 'criterion', 'ac_verification' => 'verification', 'ac_threshold' => 'threshold', 'ac_covers' => 'covers']),
        'metrics' => posted_rows($post, ['metric_name' => 'name', 'metric_target' => 'target', 'metric_how' => 'how']),
    ];
}

/**
 * @param array<string, string> $fields Posted name => row key
 * @return list<array<string, string>>
 */
function posted_rows(array $post, array $fields): array
{
    $columns = [];
    $count = 0;
    foreach ($fields as $name => $key) {
        $values = $post[$name] ?? [];
        if (!is_array($values)) {
            $values = [$values];
        }
        $columns[$key] = array_values($values);
        $count = max($count, count($columns[$key]));
    }
    $rows = [];
    for ($i = 0; $i < $count; $i++) {
        $row = [];
        foreach ($columns as $key => $values) {
            $row[$key] = trim((string) ($values[$i] ?? ''));
        }
        $rows[] = $row;
    }
    return $rows;
}

/** @param array<string, mixed> $ticket */
function ticket_input_from_row(array $ticket): array
{
    $spec = ticket_spec($ticket) ?? [];
    $context = is_array($spec['context'] ?? null) ? $spec['context'] : [];
    $scope = is_array($spec['scope'] ?? null) ? $spec['scope'] : [];
    $criteria = [];
    foreach (($spec['acceptance_criteria'] ?? []) as $ac) {
        if (!is_array($ac)) {
            continue;
        }
        $criteria[] = [
            'id' => (string) ($ac['id'] ?? ''),
            'criterion' => (string) ($ac['criterion'] ?? ''),
            'verification' => (string) ($ac['verification'] ?? ''),
            'threshold' => (string) ($ac['threshold'] ?? ''),
            'covers' => implode(', ', criterion_covers($ac)),
        ];
    }
    $metrics = [];
    foreach (($spec['metrics'] ?? []) as $metric) {
        if (!is_array($metric)) {
            continue;
        }
        $metrics[] = [
            'name' => (string) ($metric['name'] ?? ''),
            'target' => (string) ($metric['target'] ?? ''),
            'how' => (string) ($metric['how_measured'] ?? ''),
        ];
    }
    $phase = $ticket['phase'] ?? null;
    return [
        'summary' => (string) ($ticket['summary'] ?? ''),
        'description' => (string) ($ticket['description'] ?? ''),
        'epic' => (string) ($ticket['epic'] ?? ''),
        'phase' => $phase === null || $phase === '' ? '' : (string) (int) $phase,
        'priority' => (string) ($ticket['priority'] ?? ''),
        'estimate' => estimate_input($ticket['estimate_days'] ?? null),
        'max_minutes' => (int) ($ticket['max_minutes'] ?? 0) > 0 ? (string) (int) $ticket['max_minutes'] : '',
        'bug_of' => (string) ($ticket['bug_of'] ?? ''),
        'depends_on' => ticket_dependencies($ticket),
        'goal' => (string) ($spec['goal'] ?? ''),
        'short_name' => (string) ($context['short_name'] ?? ''),
        'why' => (string) ($context['why'] ?? ''),
        'provides' => (string) ($context['provides'] ?? ''),
        'terms' => lines_text($context['terms'] ?? []),
        'scope_in' => lines_text($scope['in'] ?? []),
        'scope_out' => lines_text($scope['out'] ?? []),
        'deliverables' => lines_text($spec['deliverables'] ?? []),
        'tools' => lines_text($spec['registers_tools'] ?? []),
        'entities' => lines_text($spec['persists_entities'] ?? []),
        'decisions' => lines_text($spec['decisions'] ?? []),
        'looks' => lines_text($spec['done_looks_like'] ?? []),
        'checks' => lines_text($spec['human_checks'] ?? []),
        'dod' => lines_text($spec['definition_of_done'] ?? []),
        'requirements' => implode("\n", item_requirement_ids($spec)),
        'criteria' => $criteria,
        'metrics' => $metrics,
    ];
}

function estimate_input(mixed $value): string
{
    if ($value === null || $value === '') {
        return '';
    }
    return rtrim(rtrim(number_format((float) $value, 2, '.', ''), '0'), '.');
}

function lines_text(mixed $value): string
{
    if (!is_array($value)) {
        return '';
    }
    $lines = [];
    foreach ($value as $line) {
        if (is_string($line) && trim($line) !== '') {
            $lines[] = $line;
        }
    }
    return implode("\n", $lines);
}

/** True when the long work-item fields have anything to show. @param array<string, mixed> $input */
function ticket_form_has_details(array $input): bool
{
    foreach (['terms', 'scope_in', 'scope_out', 'deliverables', 'tools', 'entities', 'decisions', 'looks', 'checks', 'dod', 'requirements'] as $field) {
        if (trim((string) ($input[$field] ?? '')) !== '') {
            return true;
        }
    }
    foreach (['criteria', 'metrics'] as $list) {
        foreach ($input[$list] ?? [] as $row) {
            if (!is_array($row)) {
                continue;
            }
            foreach ($row as $value) {
                if (trim((string) $value) !== '') {
                    return true;
                }
            }
        }
    }
    return false;
}

/** @param array<string, mixed> $input */
function save_ticket_edit(PDO $db, string $key, array $input): void
{
    $row = require_editable($db, $key);
    $parsed = parse_ticket_form($db, $row, $input);
    $db->exec('BEGIN IMMEDIATE');
    try {
        apply_ticket_edit($db, $key, $row, $parsed);
        $db->exec('COMMIT');
    } catch (Throwable $e) {
        if ($db->inTransaction()) {
            $db->exec('ROLLBACK');
        }
        throw $e;
    }
}

/**
 * Create a ticket from the full form: title, details, requirements, acceptance criteria and the rest.
 * Everything is checked first, and the ticket appears on the board only once all of it is saved.
 *
 * @param array<string, mixed> $input
 */
function create_ticket_from_form(PDO $db, array $input, string $prefix, int $projectId): string
{
    if (!ticket_prefix_ok($prefix)) {
        throw new InvalidArgumentException('Ticket prefix must start with a letter and use only letters and digits.');
    }
    $parsed = parse_ticket_form($db, new_ticket_row($projectId), $input);
    $db->exec('BEGIN IMMEDIATE');
    try {
        $key = insert_parsed_ticket($db, $parsed, $prefix, $projectId);
        $db->exec('COMMIT');
    } catch (Throwable $e) {
        if ($db->inTransaction()) {
            $db->exec('ROLLBACK');
        }
        throw $e;
    }
    return $key;
}

/** The row a new ticket's form is checked against. @return array<string, mixed> */
function new_ticket_row(int $projectId): array
{
    return ['ticket_key' => '', 'project_id' => $projectId, 'epic' => '', 'priority' => '', 'depends_on' => '', 'summary' => ''];
}

/**
 * Number and insert a to-do ticket, then write the parsed form onto it. The caller holds the transaction.
 *
 * @param array<string, mixed> $parsed From parse_ticket_form with new_ticket_row().
 */
function insert_parsed_ticket(PDO $db, array $parsed, string $prefix, int $projectId): string
{
    if (!ticket_prefix_ok($prefix)) {
        throw new InvalidArgumentException('Ticket prefix must start with a letter and use only letters and digits.');
    }
    $now = gmdate('c');
    $db->exec('INSERT INTO ticket_seq (id, n) VALUES (1, 0) ON CONFLICT(id) DO NOTHING');
    $db->exec('UPDATE ticket_seq SET n = n + 1 WHERE id = 1');
    $key = $prefix . '-' . (int) $db->query('SELECT n FROM ticket_seq WHERE id = 1')->fetchColumn();
    $db->prepare(
        'INSERT INTO tickets (ticket_key, summary, description, status, help_note, pr_urls, evidence, created_at, updated_at, project_id)
         VALUES (:key, :summary, :description, "todo", "", "", "", :now, :now, :project)'
    )->execute(['key' => $key, 'summary' => $parsed['summary'], 'description' => $parsed['description'], 'now' => $now, 'project' => $projectId]);
    apply_ticket_edit($db, $key, load_ticket($db, $key), $parsed);
    return $key;
}

/**
 * Write a parsed form onto a ticket. The caller holds the transaction.
 *
 * @param array<string, mixed> $row
 * @param array<string, mixed> $parsed
 */
function apply_ticket_edit(PDO $db, string $key, array $row, array $parsed): void
{
    $oldDeps = ticket_dependencies($row);
    $oldSummary = (string) $row['summary'];
    {
        $stmt = $db->prepare(
            'UPDATE tickets SET summary = :summary, description = :description, epic = :epic, phase = :phase,
                priority = :priority, estimate_days = :estimate, max_minutes = :max_minutes, bug_of = :bug_of, depends_on = :depends, updated_at = :now
             WHERE ticket_key = :key AND status != "in_progress"'
        );
        $stmt->execute([
            'summary' => $parsed['summary'],
            'description' => $parsed['description'],
            'epic' => $parsed['epic'],
            'phase' => $parsed['phase'],
            'priority' => $parsed['priority'],
            'estimate' => $parsed['estimate'],
            'max_minutes' => $parsed['max_minutes'] ?? null,
            'bug_of' => (string) ($parsed['bug_of'] ?? ''),
            'depends' => implode(',', $parsed['depends_on']),
            'now' => gmdate('c'),
            'key' => $key,
        ]);
        $saved = load_ticket($db, $key);
        if ($saved['status'] === 'in_progress') {
            throw new InvalidArgumentException('A ticket that is in progress cannot be edited.');
        }
        $original = ticket_spec($row);
        if ($original !== null || ticket_body_present($parsed)) {
            $spec = compose_ticket_spec($key, $original, $parsed, tickets_by_key($db, (int) ($row['project_id'] ?? 0)));
            if ($original === null || !spec_equal($original, $spec)) {
                store_spec($db, $key, $spec);
            }
        }
        patch_needed_by($db, $key, $oldDeps, $parsed['depends_on'], $parsed['summary']);
        if ($oldSummary !== $parsed['summary']) {
            refresh_link_titles($db, $key, $parsed['summary']);
        }
    }
}

/**
 * @param array<string, mixed> $row
 * @param array<string, mixed> $input
 * @return array<string, mixed>
 */
function parse_ticket_form(PDO $db, array $row, array $input): array
{
    [$summary, $description] = ticket_fields((string) ($input['summary'] ?? ''), (string) ($input['description'] ?? ''));
    $projectId = (int) ($row['project_id'] ?? 0);
    $epic = clean_epic($db, (string) ($input['epic'] ?? ''), (string) ($row['epic'] ?? ''), $projectId);
    $phase = clean_phase((string) ($input['phase'] ?? ''));
    $priority = clean_priority((string) ($input['priority'] ?? ''), (string) ($row['priority'] ?? ''));
    $estimate = clean_estimate((string) ($input['estimate'] ?? ''));
    // A form without the field (such as a draft) keeps the ticket's current bug reference.
    $bugOf = array_key_exists('bug_of', $input)
        ? clean_bug_of($db, (string) $input['bug_of'], (string) ($row['ticket_key'] ?? ''), $projectId)
        : (string) ($row['bug_of'] ?? '');
    // A form without the field (such as a draft) keeps the ticket's current limit.
    $maxMinutes = array_key_exists('max_minutes', $input)
        ? clean_max_minutes((string) $input['max_minutes'])
        : (isset($row['max_minutes']) && (int) $row['max_minutes'] > 0 ? (int) $row['max_minutes'] : null);
    $depends = clean_dependencies($db, (string) $row['ticket_key'], $input['depends_on'] ?? [], ticket_dependencies($row), $projectId);
    $original = ticket_spec($row) ?? [];
    $requirements = clean_requirement_ids($db, (string) ($input['requirements'] ?? ''), item_requirement_ids($original), $projectId);
    $criteria = clean_criteria($input['criteria'] ?? [], $requirements);
    $metrics = clean_metrics($input['metrics'] ?? []);
    return [
        'summary' => $summary,
        'description' => $description,
        'epic' => $epic,
        'phase' => $phase,
        'priority' => $priority,
        'estimate' => $estimate,
        'max_minutes' => $maxMinutes,
        'bug_of' => $bugOf,
        'depends_on' => $depends,
        'goal' => bounded_text((string) ($input['goal'] ?? ''), 8000, 'The goal'),
        'short_name' => bounded_text((string) ($input['short_name'] ?? ''), 120, 'The short name'),
        'why' => bounded_text((string) ($input['why'] ?? ''), 8000, 'Why it exists'),
        'provides' => bounded_text((string) ($input['provides'] ?? ''), 8000, 'What it provides'),
        'terms' => split_lines((string) ($input['terms'] ?? ''), 60, 4000, 'Terms'),
        'scope_in' => split_lines((string) ($input['scope_in'] ?? ''), 60, 4000, 'In scope'),
        'scope_out' => split_lines((string) ($input['scope_out'] ?? ''), 60, 4000, 'Out of scope'),
        'deliverables' => split_lines((string) ($input['deliverables'] ?? ''), 60, 4000, 'Deliverables'),
        'tools' => split_lines((string) ($input['tools'] ?? ''), 60, 4000, 'Tools'),
        'entities' => split_lines((string) ($input['entities'] ?? ''), 60, 4000, 'Entities'),
        'decisions' => split_lines((string) ($input['decisions'] ?? ''), 60, 4000, 'Decisions'),
        'looks' => split_lines((string) ($input['looks'] ?? ''), 60, 4000, 'What done looks like'),
        'checks' => split_lines((string) ($input['checks'] ?? ''), 60, 4000, 'Human checks'),
        'dod' => split_lines((string) ($input['dod'] ?? ''), 60, 4000, 'Definition of done'),
        'requirements' => $requirements,
        'criteria' => $criteria,
        'metrics' => $metrics,
    ];
}

/**
 * Requirement ids, one per line or separated by commas. When the project has a requirement
 * catalogue, a new id must be in it; ids already on the ticket stay.
 *
 * @param list<string> $current
 * @return list<string>
 */
function clean_requirement_ids(PDO $db, string $text, array $current, int $projectId): array
{
    $ids = [];
    foreach (preg_split('/[\s,]+/', trim($text)) ?: [] as $id) {
        $id = strtoupper(trim($id));
        if ($id === '' || in_array($id, $ids, true)) {
            continue;
        }
        if (!requirement_id_ok($id)) {
            throw new InvalidArgumentException('Requirement ' . $id . ' needs an id like FR-REG-04.');
        }
        $ids[] = $id;
    }
    if (count($ids) > 60) {
        throw new InvalidArgumentException('A ticket can list 60 requirements.');
    }
    $catalogue = json_decode(work_item_meta($db, $projectId)['requirements'] ?? '{}', true);
    if (is_array($catalogue) && $catalogue !== []) {
        foreach ($ids as $id) {
            if (!isset($catalogue[$id]) && !in_array($id, $current, true)) {
                throw new InvalidArgumentException($id . ' is not in this project\'s requirements.');
            }
        }
    }
    return $ids;
}

function clean_epic(PDO $db, string $epic, string $current, int $projectId = 0): string
{
    $epic = trim($epic);
    if ($epic === '') {
        return '';
    }
    if (!epic_id_ok($epic)) {
        throw new InvalidArgumentException('Epic id must start with a letter and use only letters, digits, _ or -.');
    }
    $epics = list_epics($db, $projectId);
    if ($epics !== [] && !isset($epics[$epic]) && $epic !== $current) {
        throw new InvalidArgumentException('Unknown epic ' . $epic . '.');
    }
    return $epic;
}

function clean_phase(string $phase): ?int
{
    $phase = trim($phase);
    if ($phase === '') {
        return null;
    }
    if (preg_match('/\A\d{1,2}\z/', $phase) !== 1) {
        throw new InvalidArgumentException('Phase must be a whole number from 0 to 99.');
    }
    return (int) $phase;
}

function clean_priority(string $priority, string $current): string
{
    $priority = strtolower(trim($priority));
    if ($priority === '') {
        return '';
    }
    if (!in_array($priority, ['must', 'should', 'could'], true) && $priority !== strtolower($current)) {
        throw new InvalidArgumentException('Priority must be must, should, or could.');
    }
    return $priority;
}

function clean_estimate(string $estimate): ?float
{
    $estimate = trim($estimate);
    if ($estimate === '') {
        return null;
    }
    if (preg_match('/\A\d{1,3}(\.\d{1,2})?\z/', $estimate) !== 1) {
        throw new InvalidArgumentException('Estimate must be a number from 0 to 999, with at most two decimals.');
    }
    return (float) $estimate;
}

/** Blank, or the key of another ticket in the same project that this ticket is a bug in. */
function clean_bug_of(PDO $db, string $value, string $selfKey, int $projectId): string
{
    $value = trim($value);
    if ($value === '') {
        return '';
    }
    if ($value === $selfKey) {
        throw new InvalidArgumentException('A ticket cannot be a bug in itself.');
    }
    $stmt = $db->prepare('SELECT project_id FROM tickets WHERE ticket_key = :key');
    $stmt->execute(['key' => $value]);
    $found = $stmt->fetchColumn();
    if ($found === false || (int) $found !== $projectId) {
        throw new InvalidArgumentException('Bug in: ' . $value . ' is not a ticket in this project.');
    }
    return $value;
}

/** Blank means the default limit. Otherwise whole minutes from 1 to 1440. */
function clean_max_minutes(string $value): ?int
{
    $value = trim($value);
    if ($value === '') {
        return null;
    }
    if (preg_match('/\A\d{1,4}\z/', $value) !== 1 || (int) $value < 1 || (int) $value > 1440) {
        throw new InvalidArgumentException('Time limit must be whole minutes from 1 to 1440, or blank for the default.');
    }
    return (int) $value;
}

/** The run limit for a ticket: its own max_minutes when set, otherwise WATCHDOG_MAX_MINUTES (45). */
function ticket_max_minutes(array $ticket): int
{
    $own = (int) ($ticket['max_minutes'] ?? 0);
    if ($own > 0) {
        return $own;
    }
    $default = (int) env_value('WATCHDOG_MAX_MINUTES', '45');
    return $default > 0 ? $default : 45;
}

/**
 * @param mixed $submitted
 * @param list<string> $previous
 * @return list<string>
 */
function clean_dependencies(PDO $db, string $key, mixed $submitted, array $previous, int $projectId = 0): array
{
    if (!is_array($submitted)) {
        $submitted = [];
    }
    $clean = [];
    foreach ($submitted as $dep) {
        $dep = trim((string) $dep);
        if ($dep === '' || in_array($dep, $clean, true)) {
            continue;
        }
        $clean[] = $dep;
    }
    if (count($clean) > 40) {
        throw new InvalidArgumentException('A ticket can depend on 40 tickets.');
    }
    $known = tickets_by_key($db, $projectId);
    foreach ($clean as $dep) {
        if ($dep === $key) {
            throw new InvalidArgumentException('A ticket cannot depend on itself.');
        }
        if (!isset($known[$dep])) {
            throw new InvalidArgumentException($dep . ' is not a ticket.');
        }
    }
    $ordered = [];
    $left = array_fill_keys($clean, true);
    foreach ($previous as $dep) {
        if (isset($left[$dep])) {
            $ordered[] = $dep;
            unset($left[$dep]);
        }
    }
    foreach ($clean as $dep) {
        if (isset($left[$dep])) {
            $ordered[] = $dep;
            unset($left[$dep]);
        }
    }
    $items = [];
    foreach ($known as $id => $ticket) {
        $items[] = [
            'id' => $id,
            'depends_on' => $id === $key ? $ordered : ticket_dependencies($ticket),
        ];
    }
    $cycle = work_item_cycle($items);
    if ($cycle !== null) {
        throw new InvalidArgumentException('Dependency cycle: ' . implode(' -> ', $cycle) . '.');
    }
    return $ordered;
}

/** @return list<array{id:string,criterion:string,verification:string,threshold:string}> */
function clean_criteria(mixed $rows, array $requirements = []): array
{
    if (!is_array($rows)) {
        return [];
    }
    $criteria = [];
    $seen = [];
    foreach ($rows as $row) {
        if (!is_array($row)) {
            continue;
        }
        $id = trim((string) ($row['id'] ?? ''));
        $criterion = trim((string) ($row['criterion'] ?? ''));
        $verification = trim((string) ($row['verification'] ?? ''));
        $threshold = trim((string) ($row['threshold'] ?? ''));
        $coversText = trim((string) ($row['covers'] ?? ''));
        if ($id === '' && $criterion === '' && $verification === '' && $threshold === '' && $coversText === '') {
            continue;
        }
        if (preg_match('/\AAC-\d+\z/', $id) !== 1) {
            throw new InvalidArgumentException('An acceptance criterion needs an id like AC-1.');
        }
        if (isset($seen[$id])) {
            throw new InvalidArgumentException($id . ' is listed twice.');
        }
        $seen[$id] = true;
        foreach (['criterion' => $criterion, 'verification' => $verification, 'threshold' => $threshold] as $label => $value) {
            if ($value === '') {
                throw new InvalidArgumentException($id . ' needs a ' . $label . '.');
            }
            if (text_length($value) > 8000) {
                throw new InvalidArgumentException($id . ' ' . $label . ' must be 8000 characters or fewer.');
            }
        }
        $covers = [];
        foreach (preg_split('/[\s,]+/', $coversText) ?: [] as $rid) {
            $rid = strtoupper(trim($rid));
            if ($rid === '' || in_array($rid, $covers, true)) {
                continue;
            }
            if (!in_array($rid, $requirements, true)) {
                throw new InvalidArgumentException($id . ' proves ' . $rid . ', which is not in this ticket\'s requirements. Add it there first.');
            }
            $covers[] = $rid;
        }
        $ac = [
            'id' => $id,
            'criterion' => $criterion,
            'verification' => $verification,
            'threshold' => $threshold,
        ];
        if ($covers !== []) {
            $ac['covers'] = $covers;
        }
        $criteria[] = $ac;
    }
    if (count($criteria) > 40) {
        throw new InvalidArgumentException('A ticket can have 40 acceptance criteria.');
    }
    return $criteria;
}

/** @return list<array{name:string,target:string,how:string}> */
function clean_metrics(mixed $rows): array
{
    if (!is_array($rows)) {
        return [];
    }
    $metrics = [];
    foreach ($rows as $row) {
        if (!is_array($row)) {
            continue;
        }
        $name = trim((string) ($row['name'] ?? ''));
        $target = trim((string) ($row['target'] ?? ''));
        $how = trim((string) ($row['how'] ?? ''));
        if ($name === '' && $target === '' && $how === '') {
            continue;
        }
        if ($name === '' || $target === '') {
            throw new InvalidArgumentException('A metric needs a name and a target.');
        }
        if (text_length($name) > 200 || text_length($target) > 8000 || text_length($how) > 8000) {
            throw new InvalidArgumentException('A metric must be 8000 characters or fewer.');
        }
        $metrics[] = ['name' => $name, 'target' => $target, 'how' => $how];
    }
    if (count($metrics) > 20) {
        throw new InvalidArgumentException('A ticket can have 20 metrics.');
    }
    return $metrics;
}

function bounded_text(string $value, int $max, string $label): string
{
    $value = trim($value);
    if (text_length($value) > $max) {
        throw new InvalidArgumentException($label . ' must be ' . $max . ' characters or fewer.');
    }
    return $value;
}

/** @return list<string> */
function split_lines(string $text, int $maxLines, int $maxEach, string $label): array
{
    $parts = preg_split('/\R/u', $text);
    if ($parts === false) {
        throw new InvalidArgumentException($label . ' must be text.');
    }
    $lines = [];
    foreach ($parts as $line) {
        $line = trim($line);
        if ($line === '') {
            continue;
        }
        if (text_length($line) > $maxEach) {
            throw new InvalidArgumentException($label . ' lines must be ' . $maxEach . ' characters or fewer.');
        }
        $lines[] = $line;
    }
    if (count($lines) > $maxLines) {
        throw new InvalidArgumentException($label . ' can have ' . $maxLines . ' lines.');
    }
    return $lines;
}

/** @param array<string, mixed> $parsed */
function ticket_body_present(array $parsed): bool
{
    foreach (['goal', 'short_name', 'why', 'provides'] as $field) {
        if ($parsed[$field] !== '') {
            return true;
        }
    }
    foreach (['terms', 'scope_in', 'scope_out', 'deliverables', 'tools', 'entities', 'decisions', 'looks', 'checks', 'dod', 'requirements', 'criteria', 'metrics'] as $field) {
        if (($parsed[$field] ?? []) !== []) {
            return true;
        }
    }
    return false;
}

/**
 * @param array<string, mixed>|null $original
 * @param array<string, mixed> $parsed
 * @param array<string, array<string, mixed>> $known
 * @return array<string, mixed>
 */
function compose_ticket_spec(string $key, ?array $original, array $parsed, array $known): array
{
    $spec = $original ?? [];
    $spec['id'] = (string) ($spec['id'] ?? $key);
    $spec['title'] = $parsed['summary'];
    $spec['description'] = $parsed['description'];
    assign_scalar($spec, 'epic', $parsed['epic'], $original ?? []);
    if ($parsed['phase'] === null) {
        unset($spec['phase']);
    } else {
        $spec['phase'] = $parsed['phase'];
    }
    assign_scalar($spec, 'priority', $parsed['priority'], $original ?? []);
    if ($parsed['estimate'] === null) {
        if (!array_key_exists('estimate_days', $original ?? [])) {
            unset($spec['estimate_days']);
        } else {
            unset($spec['estimate_days']);
        }
    } else {
        $estimate = $parsed['estimate'];
        $spec['estimate_days'] = floor($estimate) === $estimate ? (int) $estimate : $estimate;
    }
    if ($parsed['depends_on'] !== [] || array_key_exists('depends_on', $original ?? [])) {
        $spec['depends_on'] = $parsed['depends_on'];
    } else {
        unset($spec['depends_on']);
    }
    assign_scalar($spec, 'goal', $parsed['goal'], $original ?? []);

    $context = is_array($spec['context'] ?? null) ? $spec['context'] : [];
    $originalContext = is_array(($original['context'] ?? null)) ? $original['context'] : [];
    assign_scalar($context, 'short_name', $parsed['short_name'], $originalContext);
    assign_scalar($context, 'why', $parsed['why'], $originalContext);
    assign_scalar($context, 'provides', $parsed['provides'], $originalContext);
    assign_list($context, 'terms', $parsed['terms'], $originalContext);
    $context['builds_on'] = builds_on_list($parsed['depends_on'], is_array($originalContext['builds_on'] ?? null) ? $originalContext['builds_on'] : [], $known);
    if ($context['builds_on'] === [] && !array_key_exists('builds_on', $originalContext)) {
        unset($context['builds_on']);
    }
    if ($context === [] && !array_key_exists('context', $original ?? [])) {
        unset($spec['context']);
    } else {
        $spec['context'] = $context;
    }

    $originalScope = is_array($original['scope'] ?? null) ? $original['scope'] : [];
    $scope = [];
    if ($parsed['scope_in'] !== [] || array_key_exists('in', $originalScope)) {
        $scope['in'] = $parsed['scope_in'];
    }
    if ($parsed['scope_out'] !== [] || array_key_exists('out', $originalScope)) {
        $scope['out'] = $parsed['scope_out'];
    }
    if ($scope === [] && !array_key_exists('scope', $original ?? [])) {
        unset($spec['scope']);
    } else {
        $spec['scope'] = $scope;
    }
    assign_list($spec, 'deliverables', $parsed['deliverables'], $original ?? []);
    assign_list($spec, 'registers_tools', $parsed['tools'], $original ?? []);
    assign_list($spec, 'persists_entities', $parsed['entities'], $original ?? []);
    assign_list($spec, 'requirements', $parsed['requirements'] ?? [], $original ?? []);
    assign_list($spec, 'decisions', $parsed['decisions'], $original ?? []);
    assign_list($spec, 'done_looks_like', $parsed['looks'], $original ?? []);
    assign_list($spec, 'human_checks', $parsed['checks'], $original ?? []);
    assign_list($spec, 'definition_of_done', $parsed['dod'], $original ?? []);
    if ($parsed['criteria'] !== [] || array_key_exists('acceptance_criteria', $original ?? [])) {
        $spec['acceptance_criteria'] = $parsed['criteria'];
    } else {
        unset($spec['acceptance_criteria']);
    }
    if ($parsed['metrics'] !== [] || array_key_exists('metrics', $original ?? [])) {
        $metrics = [];
        foreach ($parsed['metrics'] as $metric) {
            $stored = ['name' => $metric['name'], 'target' => $metric['target']];
            if ($metric['how'] !== '') {
                $stored['how_measured'] = $metric['how'];
            }
            $metrics[] = $stored;
        }
        $spec['metrics'] = $metrics;
    } else {
        unset($spec['metrics']);
    }
    return $spec;
}

/** @param array<string, mixed> $target @param array<string, mixed> $original */
function assign_scalar(array &$target, string $key, string $value, array $original): void
{
    if ($value === '' && !array_key_exists($key, $original)) {
        unset($target[$key]);
        return;
    }
    $target[$key] = $value;
}

/** @param array<string, mixed> $target @param list<string> $values @param array<string, mixed> $original */
function assign_list(array &$target, string $key, array $values, array $original): void
{
    if ($values === [] && !array_key_exists($key, $original)) {
        unset($target[$key]);
        return;
    }
    $target[$key] = array_values($values);
}

/**
 * Keep the note already stored for a dependency. A new dependency uses that ticket's Provides text.
 *
 * @param list<string> $deps
 * @param list<mixed> $previous
 * @param array<string, array<string, mixed>> $known
 * @return list<array<string, mixed>>
 */
function builds_on_list(array $deps, array $previous, array $known): array
{
    $prior = [];
    foreach ($previous as $entry) {
        if (is_array($entry) && isset($entry['id'])) {
            $prior[(string) $entry['id']] = $entry;
        }
    }
    $list = [];
    foreach ($deps as $dep) {
        if (isset($prior[$dep])) {
            $entry = $prior[$dep];
            $entry['id'] = $dep;
            if (isset($known[$dep])) {
                $entry['title'] = (string) $known[$dep]['summary'];
            }
            $list[] = $entry;
            continue;
        }
        $other = $known[$dep] ?? null;
        $list[] = [
            'id' => $dep,
            'title' => $other !== null ? (string) $other['summary'] : $dep,
            'provides' => $other !== null ? provides_text($other) : '',
        ];
    }
    return $list;
}

function provides_text(array $row): string
{
    $spec = ticket_spec($row);
    $context = is_array($spec['context'] ?? null) ? $spec['context'] : [];
    return trim((string) ($context['provides'] ?? ''));
}

/** @param list<string> $oldDeps @param list<string> $newDeps */
function patch_needed_by(PDO $db, string $key, array $oldDeps, array $newDeps, string $summary): void
{
    $removed = array_values(array_diff($oldDeps, $newDeps));
    $added = array_values(array_diff($newDeps, $oldDeps));
    foreach ($removed as $dep) {
        change_needed_by($db, (string) $dep, $key, null);
    }
    foreach ($added as $dep) {
        change_needed_by($db, (string) $dep, $key, $summary);
    }
}

function change_needed_by(PDO $db, string $dep, string $key, ?string $summary): void
{
    $row = load_ticket($db, $dep);
    $spec = ticket_spec($row);
    if ($spec === null) {
        return;
    }
    $context = is_array($spec['context'] ?? null) ? $spec['context'] : [];
    $needed = [];
    foreach (is_array($context['needed_by'] ?? null) ? $context['needed_by'] : [] as $entry) {
        if (is_array($entry) && (string) ($entry['id'] ?? '') !== $key) {
            $needed[] = $entry;
        }
    }
    if ($summary !== null) {
        $needed[] = ['id' => $key, 'title' => $summary];
    }
    if (!array_key_exists('needed_by', $context) && $needed === []) {
        return;
    }
    $context['needed_by'] = $needed;
    $spec['context'] = $context;
    store_spec($db, $dep, $spec);
}

function refresh_link_titles(PDO $db, string $key, string $summary): void
{
    foreach (tickets_by_key($db) as $id => $row) {
        if ($id === $key) {
            continue;
        }
        $spec = ticket_spec($row);
        if ($spec === null || !is_array($spec['context'] ?? null)) {
            continue;
        }
        $context = $spec['context'];
        $changed = false;
        foreach (['builds_on', 'needed_by'] as $field) {
            if (!is_array($context[$field] ?? null)) {
                continue;
            }
            foreach ($context[$field] as $i => $entry) {
                if (is_array($entry) && (string) ($entry['id'] ?? '') === $key && (string) ($entry['title'] ?? '') !== $summary) {
                    $context[$field][$i]['title'] = $summary;
                    $changed = true;
                }
            }
        }
        if ($changed) {
            $spec['context'] = $context;
            store_spec($db, $id, $spec);
        }
    }
}

function spec_equal(array $left, array $right): bool
{
    return json_encode(spec_canon($left)) === json_encode(spec_canon($right));
}

function spec_canon(mixed $value): mixed
{
    if (!is_array($value)) {
        return $value;
    }
    if (array_is_list($value)) {
        return array_map('spec_canon', $value);
    }
    ksort($value);
    foreach ($value as $itemKey => $item) {
        $value[$itemKey] = spec_canon($item);
    }
    return $value;
}

function clean_filename(string $name): string
{
    $name = basename(str_replace('\\', '/', $name));
    $name = preg_replace('/[\x00-\x1F\x7F\/\\\\]+/', '', $name) ?? '';
    $name = trim($name);
    if ($name === '' || $name === '.' || $name === '..') {
        throw new InvalidArgumentException('The file needs a name.');
    }
    if (text_length($name) > 120) {
        throw new InvalidArgumentException('The file name must be 120 characters or fewer.');
    }
    return $name;
}

function attachment_mime(string $path): string
{
    if (class_exists(finfo::class)) {
        $info = new finfo(FILEINFO_MIME_TYPE);
        $mime = $info->file($path);
        if (is_string($mime) && $mime !== '') {
            return $mime;
        }
    }
    return 'application/octet-stream';
}

function attachment_is_image(string $mime): bool
{
    return in_array($mime, ['image/jpeg', 'image/png', 'image/gif', 'image/webp'], true);
}

/** @return array<string, list<array<string, mixed>>> */
function attachments_by_ticket(PDO $db): array
{
    $grouped = [];
    foreach ($db->query('SELECT * FROM attachments ORDER BY id ASC')->fetchAll() as $row) {
        $grouped[$row['ticket_key']][] = $row;
    }
    return $grouped;
}

function list_ticket_attachments(PDO $db, string $key): array
{
    $stmt = $db->prepare('SELECT * FROM attachments WHERE ticket_key = :key ORDER BY id ASC');
    $stmt->execute(['key' => $key]);
    return $stmt->fetchAll();
}

function attachment_count(PDO $db, string $key): int
{
    $stmt = $db->prepare('SELECT COUNT(*) FROM attachments WHERE ticket_key = :key');
    $stmt->execute(['key' => $key]);
    return (int) $stmt->fetchColumn();
}

/**
 * Copy a file into $directory and record it. $fromUpload must be true for a PHP upload,
 * and the caller has to have checked is_uploaded_file.
 *
 * @return array{id:int,filename:string,stored_name:string,mime:string,size:int}
 */
function store_attachment(PDO $db, string $key, string $original, string $source, string $directory, bool $fromUpload = false, int $maxBytes = 8388608, int $maxCount = 10): array
{
    require_editable($db, $key);
    $filename = clean_filename($original);
    if ($fromUpload) {
        if (!is_uploaded_file($source)) {
            throw new InvalidArgumentException('The upload failed.');
        }
    } elseif (!is_file($source)) {
        throw new InvalidArgumentException('The file was not found.');
    }
    $size = filesize($source);
    if ($size === false || $size < 1) {
        throw new InvalidArgumentException('The file is empty.');
    }
    if ($size > $maxBytes) {
        throw new InvalidArgumentException('Each file must be 8MB or smaller.');
    }
    if (attachment_count($db, $key) >= $maxCount) {
        throw new InvalidArgumentException('A ticket can have 10 files.');
    }
    if (!is_dir($directory) && !mkdir($directory, 0700, true) && !is_dir($directory)) {
        throw new RuntimeException('Could not store the file.');
    }
    $stored = bin2hex(random_bytes(16));
    $dest = $directory . '/' . $stored;
    $moved = $fromUpload ? move_uploaded_file($source, $dest) : copy($source, $dest);
    if (!$moved) {
        throw new RuntimeException('Could not store the file.');
    }
    $mime = attachment_mime($dest);
    try {
        $stmt = $db->prepare(
            'INSERT INTO attachments (ticket_key, filename, stored_name, mime, size, created_at)
             VALUES (:key, :filename, :stored, :mime, :size, :created)'
        );
        $stmt->execute([
            'key' => $key,
            'filename' => $filename,
            'stored' => $stored,
            'mime' => $mime,
            'size' => $size,
            'created' => gmdate('c'),
        ]);
    } catch (Throwable $e) {
        @unlink($dest);
        throw $e;
    }
    return [
        'id' => (int) $db->lastInsertId(),
        'filename' => $filename,
        'stored_name' => $stored,
        'mime' => $mime,
        'size' => $size,
    ];
}

function delete_attachment(PDO $db, int $id, string $directory): void
{
    $stmt = $db->prepare('SELECT * FROM attachments WHERE id = :id');
    $stmt->execute(['id' => $id]);
    $row = $stmt->fetch(PDO::FETCH_ASSOC);
    if (!$row) {
        throw new InvalidArgumentException('That file does not exist.');
    }
    require_editable($db, (string) $row['ticket_key']);
    $stored = (string) $row['stored_name'];
    if (preg_match('/\A[a-f0-9]{32}\z/', $stored) === 1) {
        $path = $directory . '/' . $stored;
        if (is_file($path)) {
            unlink($path);
        }
    }
    $db->prepare('DELETE FROM attachments WHERE id = :id')->execute(['id' => $id]);
}

function find_attachment(PDO $db, int $id, string $directory): ?array
{
    $stmt = $db->prepare('SELECT * FROM attachments WHERE id = :id');
    $stmt->execute(['id' => $id]);
    $row = $stmt->fetch(PDO::FETCH_ASSOC);
    if (!$row || preg_match('/\A[a-f0-9]{32}\z/', (string) $row['stored_name']) !== 1) {
        return null;
    }
    $path = $directory . '/' . $row['stored_name'];
    $real = realpath($path);
    $root = realpath($directory);
    if ($real === false || $root === false || !is_file($real) || !str_starts_with($real, $root . DIRECTORY_SEPARATOR)) {
        return null;
    }
    $row['path'] = $real;
    return $row;
}

/** @param array<string, mixed> $files The $_FILES entry for a multiple file input. */
function save_uploaded_files(PDO $db, string $key, array $files, string $directory): void
{
    if (!isset($files['name'])) {
        return;
    }
    $names = $files['name'];
    $tmp = $files['tmp_name'] ?? [];
    $errors = $files['error'] ?? [];
    if (!is_array($names)) {
        $names = [$names];
        $tmp = [$tmp];
        $errors = [$errors];
    }
    foreach ($names as $i => $name) {
        $error = (int) ($errors[$i] ?? UPLOAD_ERR_NO_FILE);
        if ($error === UPLOAD_ERR_NO_FILE) {
            continue;
        }
        if ($error !== UPLOAD_ERR_OK) {
            throw new InvalidArgumentException($error === UPLOAD_ERR_INI_SIZE || $error === UPLOAD_ERR_FORM_SIZE
                ? 'Each file must be 8MB or smaller.'
                : 'The upload failed.');
        }
        store_attachment($db, $key, (string) $name, (string) ($tmp[$i] ?? ''), $directory, true);
    }
}
