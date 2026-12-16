<?php

declare(strict_types=1);

/*
 * Things an agent leaves running: browsers, dev servers, watchers.
 *
 * Only processes that can be traced to one ticket's agent run are stopped. A process counts when:
 *  - its command line names the run's temp folder. The agent starts with TMPDIR set to that folder, and
 *    browsers launched by test tools keep their profile there (--user-data-dir=...),
 *  - or it started after the run began and its command line names the ticket's worktree,
 *  - or the agent registered it with bin/resource.php and it is still the same process (same start time).
 * Processes of the app itself (this process, the loop, the stuck-ticket check, the web server) and
 * everything below them are never touched. Nothing is matched by name alone, so a person's own browser
 * or dev server is left alone.
 */

function migrate_resources(PDO $db): void
{
    $db->exec(
        'CREATE TABLE IF NOT EXISTS ticket_resources (
            id INTEGER PRIMARY KEY,
            ticket_key TEXT NOT NULL,
            pid INTEGER NOT NULL,
            started INTEGER NOT NULL,
            command TEXT NOT NULL DEFAULT "",
            label TEXT NOT NULL DEFAULT "",
            created_at TEXT NOT NULL,
            cleaned_at TEXT NOT NULL DEFAULT ""
        )'
    );
}

function ticket_safe_key(string $key): string
{
    $safe = preg_replace('/[^A-Za-z0-9._-]/', '_', $key);
    return is_string($safe) && $safe !== '' ? $safe : 'ticket';
}

/** Short on purpose: Chrome puts a unix socket under TMPDIR, and socket paths are limited to about 100 characters. */
function ticket_tmp_root(): string
{
    $override = getenv('TICKET_TMP_ROOT');
    if (is_string($override) && $override !== '') {
        return rtrim($override, '/');
    }
    $uid = function_exists('posix_getuid') ? posix_getuid() : getmyuid();
    return '/tmp/tr-' . $uid;
}

function ticket_tmp_dir(string $key): string
{
    return ticket_tmp_root() . '/' . ticket_safe_key($key);
}

/** Create the run's temp folder and note when the run began. The earliest start is kept. */
function ensure_ticket_tmp_dir(string $key): string
{
    $dir = ticket_tmp_dir($key);
    if (!is_dir($dir) && !mkdir($dir, 0700, true) && !is_dir($dir)) {
        throw new RuntimeException('Could not create the temp folder for ' . $key . '.');
    }
    $uid = function_exists('posix_getuid') ? posix_getuid() : getmyuid();
    if (fileowner($dir) !== $uid || fileowner(dirname($dir)) !== $uid) {
        throw new RuntimeException('The temp folder for ' . $key . ' belongs to another user.');
    }
    $mark = $dir . '/.ticket-runner-started';
    if (!is_file($mark)) {
        file_put_contents($mark, (string) time());
    }
    return $dir;
}

/** When the agent run began, or null when no run is on record. */
function ticket_run_started(string $key): ?int
{
    $mark = ticket_tmp_dir($key) . '/.ticket-runner-started';
    if (!is_file($mark)) {
        return null;
    }
    $value = (int) trim((string) file_get_contents($mark));
    return $value > 0 ? $value : null;
}

/** The temp folder as a command line may spell it. On macOS /tmp is a link to /private/tmp. */
function ticket_tmp_spellings(string $key): array
{
    $dir = ticket_tmp_dir($key);
    $list = [$dir];
    $real = realpath($dir);
    if ($real !== false) {
        $list[] = $real;
    }
    if (str_starts_with($dir, '/tmp/')) {
        $list[] = '/private' . $dir;
    }
    if (str_starts_with($dir, '/private/tmp/')) {
        $list[] = substr($dir, 8);
    }
    return array_values(array_unique($list));
}

/** Worktrees this ticket runs in: the project checkout and the Cypress checkout. */
function ticket_worktree_dirs(PDO $db, string $key): array
{
    $stmt = $db->prepare('SELECT project_id FROM tickets WHERE ticket_key = :key');
    $stmt->execute(['key' => $key]);
    $projectId = (int) $stmt->fetchColumn();
    $repos = [];
    $project = $projectId > 0 ? project_by_id($db, $projectId) : null;
    if (is_array($project)) {
        $repos[] = (string) $project['directory'];
        $repos[] = (string) ($project['cypress_directory'] ?? '');
    }
    $dirs = [];
    foreach ($repos as $repo) {
        if ($repo !== '') {
            $dirs[] = ticket_worktree_path($repo, $key);
        }
    }
    return array_values(array_unique($dirs));
}

/** True when $command names $dir as a whole path, not as the start of a longer name. */
function command_names_path(string $command, string $dir): bool
{
    return preg_match('#' . preg_quote(rtrim($dir, '/'), '#') . '(/|\s|$)#', $command) === 1;
}

/**
 * Every process: pid => [ppid, started (unix time), command].
 * @return array<int, array{ppid:int, started:int, command:string}>
 */
function process_table(): array
{
    $out = [];
    exec('LC_ALL=C TZ=UTC ps axww -o pid=,ppid=,lstart=,command= 2>/dev/null', $out);
    $rows = [];
    foreach ($out as $line) {
        if (!preg_match('/^\s*(\d+)\s+(\d+)\s+(\w{3}\s+\w{3}\s+\d+\s+\d+:\d+:\d+\s+\d{4})\s+(.*)$/', $line, $m)) {
            continue;
        }
        $time = DateTimeImmutable::createFromFormat('D M j H:i:s Y', (string) preg_replace('/\s+/', ' ', $m[3]), new DateTimeZone('UTC'));
        $rows[(int) $m[1]] = [
            'ppid' => (int) $m[2],
            'started' => $time === false ? 0 : $time->getTimestamp(),
            'command' => $m[4],
        ];
    }
    return $rows;
}

/**
 * Pids that belong to the app itself: this process and its parents, the loop, the stuck-ticket
 * check and the web server, with everything they started.
 * @param array<int, array{ppid:int, started:int, command:string}> $table
 * @return array<int, true>
 */
function app_owned_pids(array $table): array
{
    $roots = [];
    $self = getmypid();
    if ($self !== false) {
        $roots[] = $self;
        $pid = $self;
        // Parents of this process: the shell or agent that ran it.
        for ($i = 0; $i < 64 && isset($table[$pid]) && $table[$pid]['ppid'] > 1; $i++) {
            $pid = $table[$pid]['ppid'];
            $roots[] = $pid;
        }
    }
    foreach ([runner_pid_path(), unstick_pid_path()] as $path) {
        if (is_file($path)) {
            $roots[] = (int) trim((string) file_get_contents($path));
        }
    }
    $roots[] = app_server_pid();
    $children = [];
    foreach ($table as $pid => $row) {
        $children[$row['ppid']][] = $pid;
    }
    $owned = [];
    $queue = array_values(array_filter($roots, static fn (int $pid): bool => $pid > 1));
    while ($queue !== []) {
        $pid = array_shift($queue);
        if (isset($owned[$pid])) {
            continue;
        }
        $owned[$pid] = true;
        foreach ($children[$pid] ?? [] as $child) {
            $queue[] = $child;
        }
    }
    return $owned;
}

/**
 * The processes this ticket's agent left behind, with the reason each one counts.
 * @return list<array{pid:int, reason:string, command:string}>
 */
function ticket_resource_processes(PDO $db, string $key, ?array $table = null): array
{
    $table ??= process_table();
    $owned = app_owned_pids($table);
    $tmp = ticket_tmp_spellings($key);
    $worktrees = ticket_worktree_dirs($db, $key);
    $since = ticket_run_started($key);
    $found = [];
    foreach ($table as $pid => $row) {
        if ($pid <= 1 || isset($owned[$pid])) {
            continue;
        }
        foreach ($tmp as $dir) {
            if (command_names_path($row['command'], $dir)) {
                $found[$pid] = 'uses the run temp folder';
                continue 2;
            }
        }
        if ($since !== null && $row['started'] >= $since) {
            foreach ($worktrees as $dir) {
                if (command_names_path($row['command'], $dir)) {
                    $found[$pid] = 'runs in the ticket worktree';
                    continue 2;
                }
            }
        }
    }
    $stmt = $db->prepare("SELECT pid, started, label FROM ticket_resources WHERE ticket_key = :key AND cleaned_at = ''");
    $stmt->execute(['key' => $key]);
    foreach ($stmt->fetchAll(PDO::FETCH_ASSOC) as $res) {
        $pid = (int) $res['pid'];
        // Same pid and same start time: still the process the agent registered, not a reused pid.
        if (isset($table[$pid]) && !isset($owned[$pid]) && !isset($found[$pid]) && $table[$pid]['started'] === (int) $res['started']) {
            $label = trim((string) $res['label']);
            $found[$pid] = 'registered by the agent' . ($label === '' ? '' : ': ' . $label);
        }
    }
    $list = [];
    foreach ($found as $pid => $reason) {
        $list[] = ['pid' => $pid, 'reason' => $reason, 'command' => $table[$pid]['command']];
    }
    return $list;
}

/** Record a process the agent started. Refuses a process that was running before this ticket's run began. */
function register_ticket_resource(PDO $db, string $key, int $pid, string $label): void
{
    $ticket = load_ticket($db, $key);
    if ((string) $ticket['status'] !== 'in_progress') {
        throw new InvalidArgumentException('Only a ticket in progress can register what it started.');
    }
    $table = process_table();
    if ($pid <= 1 || !isset($table[$pid])) {
        throw new InvalidArgumentException('No process ' . $pid . ' is running.');
    }
    $since = ticket_run_started($key);
    if ($since !== null && $table[$pid]['started'] < $since) {
        throw new InvalidArgumentException('Process ' . $pid . ' was running before this ticket started. Register only what you started.');
    }
    // This script and its parents (the agent and its shell) end on their own.
    $self = (int) getmypid();
    for ($i = 0, $up = $self; $i < 64 && $up > 1; $i++, $up = $table[$up]['ppid'] ?? 0) {
        if ($up === $pid) {
            throw new InvalidArgumentException('Process ' . $pid . ' is the agent or one of its own shells. Register the process you started.');
        }
    }
    $label = trim(preg_replace('/\s+/', ' ', $label) ?? $label);
    $db->prepare(
        'INSERT INTO ticket_resources (ticket_key, pid, started, command, label, created_at)
         VALUES (:key, :pid, :started, :command, :label, :now)'
    )->execute([
        'key' => $key,
        'pid' => $pid,
        'started' => $table[$pid]['started'],
        'command' => substr($table[$pid]['command'], 0, 1000),
        'label' => substr($label, 0, 200),
        'now' => gmdate('c'),
    ]);
}

function remove_tree(string $dir): void
{
    if (!is_dir($dir) || is_link($dir)) {
        if (is_link($dir) || is_file($dir)) {
            @unlink($dir);
        }
        return;
    }
    foreach (scandir($dir) ?: [] as $name) {
        if ($name !== '.' && $name !== '..') {
            remove_tree($dir . '/' . $name);
        }
    }
    @rmdir($dir);
}

/**
 * Stop what the ticket's agent left running and remove its temp folder.
 * @return list<array{pid:int, reason:string, command:string}> what was found (and stopped unless $dryRun)
 */
function cleanup_ticket_resources(PDO $db, string $key, bool $dryRun = false): array
{
    $found = ticket_resource_processes($db, $key);
    if ($dryRun) {
        return $found;
    }
    foreach ($found as $item) {
        stop_process($item['pid']);
    }
    $db->prepare("UPDATE ticket_resources SET cleaned_at = :now WHERE ticket_key = :key AND cleaned_at = ''")
        ->execute(['now' => gmdate('c'), 'key' => $key]);
    run_ticket_cleanup_commands($db, $key);
    $dir = ticket_tmp_dir($key);
    if (str_starts_with($dir, ticket_tmp_root() . '/') && is_dir($dir)) {
        remove_tree($dir);
    }
    return $found;
}

/** Tickets with something to clean: a temp folder on disk or a registered process not yet cleaned. */
function tickets_with_resources(PDO $db): array
{
    $keys = [];
    foreach (glob(ticket_tmp_root() . '/*', GLOB_ONLYDIR) ?: [] as $dir) {
        $keys[basename($dir)] = true;
    }
    foreach ($db->query("SELECT DISTINCT ticket_key FROM ticket_resources WHERE cleaned_at = ''")->fetchAll(PDO::FETCH_COLUMN) as $key) {
        $keys[ticket_safe_key((string) $key)] = true;
    }
    return array_keys($keys);
}

/**
 * Clean up after every ticket that has left In progress. A ticket whose agent is still exiting
 * (it reported within the last 2 minutes) waits for the next pass. Returns a short status line.
 */
function sweep_ticket_resources(PDO $db, int $graceSeconds = 120): string
{
    $notes = [];
    foreach (tickets_with_resources($db) as $safe) {
        $stmt = $db->prepare('SELECT ticket_key, status, updated_at FROM tickets WHERE ticket_key = :key');
        $stmt->execute(['key' => $safe]);
        $ticket = $stmt->fetch(PDO::FETCH_ASSOC);
        $key = is_array($ticket) ? (string) $ticket['ticket_key'] : $safe;
        if (is_array($ticket) && (string) $ticket['status'] === 'in_progress') {
            continue;
        }
        if (is_array($ticket)) {
            $pidPath = ticket_agent_file($key, 'pid');
            $agent = is_file($pidPath) ? (int) trim((string) file_get_contents($pidPath)) : 0;
            $since = strtotime((string) $ticket['updated_at']);
            $recent = $since !== false && time() - $since < $graceSeconds;
            if ($recent && pid_matches($agent, basename(env_value('AGENT_BIN', 'agent')))) {
                continue;
            }
        }
        try {
            $found = cleanup_ticket_resources($db, $key);
        } catch (Throwable) {
            $notes[] = $key . ' cleanup error';
            continue;
        }
        if ($found !== []) {
            $notes[] = 'cleaned ' . $key . ' (' . count($found) . ')';
        }
    }
    return implode(', ', $notes);
}

/**
 * Run the project's declared cleanup commands for a ticket, such as dropping the ticket's database copy.
 * Runs once per ticket run: a marker in the agents folder stops the sweep repeating it.
 */
function run_ticket_cleanup_commands(PDO $db, string $key): void
{
    $stmt = $db->prepare('SELECT project_id FROM tickets WHERE ticket_key = :key');
    $stmt->execute(['key' => $key]);
    $projectId = (int) ($stmt->fetchColumn() ?: 0);
    $project = $projectId > 0 ? project_by_id($db, $projectId) : null;
    if (!is_array($project) || (string) $project['directory'] === '' || !is_dir((string) $project['directory'])) {
        return;
    }
    $commands = declared_cleanup_commands(array_map(
        fn (array $doc): string => (string) $doc['body'],
        list_project_documents($db, $projectId, 'skill')
    ));
    if ($commands === []) {
        return;
    }
    $marker = ticket_agent_file($key, 'cleaned');
    $started = ticket_run_started($key);
    if (is_file($marker) && ($started === null || filemtime($marker) >= $started)) {
        return;
    }
    foreach ($commands as $command) {
        $result = capture_command((string) $project['directory'], str_replace('{key}', escapeshellarg($key), $command), 300);
        if ((int) $result['code'] !== 0) {
            error_log('ticket cleanup for ' . $key . ' failed (' . (int) $result['code'] . '): ' . substr((string) $result['stderr'], -400));
        }
    }
    @touch($marker);
}
