<?php

declare(strict_types=1);

require_once __DIR__ . '/review.php';

function runner_pid_path(): string
{
    $override = getenv('RUNNER_PID_PATH');
    if (is_string($override) && $override !== '') {
        return $override;
    }
    return app_root() . '/data/runner.pid';
}

function runner_log_path(): string
{
    $override = getenv('RUNNER_LOG_PATH');
    if (is_string($override) && $override !== '') {
        return $override;
    }
    return app_root() . '/data/runner.log';
}

function runner_scope_version(): string
{
    return '2';
}

function runner_stamp_path(): string
{
    $override = getenv('RUNNER_STAMP_PATH');
    if (is_string($override) && $override !== '') {
        return $override;
    }
    return app_root() . '/data/runner.stamp';
}

function runner_stamp_current(): bool
{
    $path = runner_stamp_path();
    if (!is_file($path)) {
        return false;
    }
    return trim((string) file_get_contents($path)) === runner_scope_version();
}

function runner_beat_path(): string
{
    $override = getenv('RUNNER_BEAT_PATH');
    if (is_string($override) && $override !== '') {
        return $override;
    }
    return app_root() . '/data/runner.beat';
}

function runner_touch_beat(): void
{
    $path = runner_beat_path();
    $dir = dirname($path);
    if (!is_dir($dir) && !mkdir($dir, 0700, true) && !is_dir($dir)) {
        return;
    }
    file_put_contents($path, (string) time());
}

/** Seconds since the checker last showed it was still looping, or null when it has never reported. */
function runner_beat_age(int $now): ?int
{
    $path = runner_beat_path();
    if (!is_file($path)) {
        return null;
    }
    $mtime = filemtime($path);
    if ($mtime === false) {
        return null;
    }
    return $now - (int) $mtime;
}

/**
 * What to do with the checker process.
 * restart: it is alive but has not looped for $silence seconds.
 * start: projects are running and the process is gone.
 * stop: it is stuck and nothing is running.
 */
function runner_recovery_action(bool $alive, ?int $beatAge, bool $projectsActive, int $silence = 300): string
{
    $stale = $beatAge === null || $beatAge >= $silence;
    if ($alive && $stale) {
        return $projectsActive ? 'restart' : 'stop';
    }
    if (!$alive && $projectsActive) {
        return 'start';
    }
    return 'none';
}

function runner_write_stamp(): void
{
    $path = runner_stamp_path();
    $dir = dirname($path);
    if (!is_dir($dir) && !mkdir($dir, 0700, true) && !is_dir($dir)) {
        throw new RuntimeException('Could not start the runner.');
    }
    if (file_put_contents($path, runner_scope_version()) === false) {
        throw new RuntimeException('Could not start the runner.');
    }
}

function runner_interval(): int
{
    $value = (int) env_value('RUNNER_INTERVAL_SECONDS', '60');
    return $value < 1 ? 60 : $value;
}

function runner_owns_pid(string $pidPath, int $pid): bool
{
    if ($pid < 1 || !is_file($pidPath)) {
        return false;
    }
    return (int) trim((string) file_get_contents($pidPath)) === $pid;
}

function pid_is_runner(int $pid): bool
{
    return pid_matches($pid, 'loop.php');
}

/**
 * The web server process the app runs in: the PHP built-in server serving this request, or for a
 * background process, the server that started it. 0 when the app runs under another server, such as
 * Apache, where background processes are not tied to a server.
 */
function app_server_pid(): int
{
    if (PHP_SAPI === 'cli-server') {
        // With several workers each request runs in a child of the server, so the server is the parent.
        if ((int) getenv('PHP_CLI_SERVER_WORKERS') > 1) {
            return function_exists('posix_getppid') ? posix_getppid() : 0;
        }
        $pid = getmypid();
        return $pid === false ? 0 : $pid;
    }
    return max(0, (int) getenv('TICKET_RUNNER_SERVER_PID'));
}

/** A background process stops once the web server that started it has stopped. */
function app_server_gone(int $server): bool
{
    if ($server < 1) {
        return false;
    }
    if (function_exists('posix_kill')) {
        return !posix_kill($server, 0) && posix_get_last_error() !== 1; // 1 is EPERM: alive, not ours.
    }
    return !pid_alive($server);
}

function owner_path(string $pidPath): string
{
    return $pidPath . '.owner';
}

function write_owner(string $pidPath, int $server): void
{
    file_put_contents(owner_path($pidPath), (string) $server);
}

/** True when this request runs in a web server and the process at $pidPath was started by another one. */
function owned_by_other_server(string $pidPath): bool
{
    $server = app_server_pid();
    if ($server === 0) {
        return false;
    }
    $path = owner_path($pidPath);
    $owner = is_file($path) ? (int) trim((string) file_get_contents($path)) : 0;
    return $owner !== $server;
}

/** Start a PHP script detached, told which web server it belongs to. */
function background_command(string $php, string $script, string $logPath): string
{
    $server = app_server_pid();
    return ($server > 0 ? 'TICKET_RUNNER_SERVER_PID=' . $server . ' ' : '')
        . 'nohup ' . escapeshellarg($php) . ' ' . escapeshellarg($script)
        . ' >> ' . escapeshellarg($logPath) . ' 2>&1 & echo $!';
}

/**
 * Stop every agent: ticket agents put their ticket back in todo with $reason, draft agents requeue.
 * Returns a status line.
 */
function stop_all_agents(PDO $db, string $reason): string
{
    $keys = $db->query("SELECT ticket_key FROM tickets WHERE status = 'in_progress' ORDER BY id")->fetchAll(PDO::FETCH_COLUMN);
    $notes = [];
    foreach ($keys as $key) {
        try {
            stop_running_ticket($db, (string) $key, $reason);
            $notes[] = $key . ' stopped';
        } catch (Throwable $e) {
            $notes[] = $key . ' not stopped: ' . $e->getMessage();
        }
    }
    try {
        $drafts = stop_running_drafts($db);
        if ($drafts > 0) {
            $notes[] = $drafts . ' draft' . ($drafts === 1 ? '' : 's') . ' requeued';
        }
    } catch (Throwable $e) {
        $notes[] = 'drafts not stopped: ' . $e->getMessage();
    }
    return $notes === [] ? 'no agents running' : implode(', ', $notes);
}

function server_session_path(): string
{
    $override = getenv('SERVER_SESSION_PATH');
    if (is_string($override) && $override !== '') {
        return $override;
    }
    return app_root() . '/data/server.pid';
}

/**
 * The first request a new web server serves turns every project off and stops agents left over from
 * an earlier run, so nothing runs until a project is started again.
 */
function begin_server_session(PDO $db): void
{
    $server = app_server_pid();
    if ($server === 0) {
        return;
    }
    $path = server_session_path();
    $read = static fn (): int => is_file($path) ? (int) trim((string) file_get_contents($path)) : 0;
    if ($read() === $server) {
        return;
    }
    $dir = dirname($path);
    if (!is_dir($dir) && !mkdir($dir, 0700, true) && !is_dir($dir)) {
        return;
    }
    $lock = fopen($path . '.lock', 'c');
    if ($lock === false) {
        return;
    }
    try {
        flock($lock, LOCK_EX);
        if ($read() === $server) {
            return;
        }
        $db->prepare('UPDATE projects SET runner_on = 0, updated_at = :now WHERE runner_on <> 0')
            ->execute(['now' => gmdate('c')]);
        stop_all_agents($db, 'Stopped because the app was restarted.');
        file_put_contents($path, (string) $server);
    } finally {
        flock($lock, LOCK_UN);
        fclose($lock);
    }
}

function runner_alive(string $pidPath): bool
{
    if (!is_file($pidPath)) {
        return false;
    }
    return pid_is_runner((int) trim((string) file_get_contents($pidPath)));
}

function runner_sleep(string $pidPath, int $pid, int $seconds, int $server = 0): bool
{
    for ($i = 0; $i < $seconds; $i++) {
        if (!runner_owns_pid($pidPath, $pid) || app_server_gone($server)) {
            return false;
        }
        sleep(1);
    }
    return runner_owns_pid($pidPath, $pid) && !app_server_gone($server);
}

function start_runner(string $php, string $script, string $pidPath, string $logPath): void
{
    if (runner_alive($pidPath) && runner_stamp_current() && !owned_by_other_server($pidPath)) {
        return;
    }
    // A loop started before per-project Start does not read project flags, and one started by an
    // earlier web server is about to stop on its own. Replace it.
    if (runner_alive($pidPath)) {
        $old = (int) trim((string) file_get_contents($pidPath));
        stop_runner($pidPath);
        $deadline = time() + 3;
        while (time() <= $deadline && pid_is_runner($old)) {
            usleep(50000);
        }
    }
    if (is_file($pidPath)) {
        unlink($pidPath);
    }
    $dir = dirname($pidPath);
    if (!is_dir($dir) && !mkdir($dir, 0700, true) && !is_dir($dir)) {
        throw new RuntimeException('Could not start the runner.');
    }
    $logDir = dirname($logPath);
    if (!is_dir($logDir) && !mkdir($logDir, 0700, true) && !is_dir($logDir)) {
        throw new RuntimeException('Could not start the runner.');
    }
    shell_exec(background_command($php, $script, $logPath));
    $deadline = time() + 3;
    while (time() <= $deadline) {
        if (runner_alive($pidPath)) {
            return;
        }
        usleep(50000);
    }
    throw new RuntimeException('The runner did not start.');
}

function stop_runner(string $pidPath): void
{
    $pid = is_file($pidPath) ? (int) trim((string) file_get_contents($pidPath)) : 0;
    if (is_file($pidPath)) {
        unlink($pidPath);
    }
    $stamp = runner_stamp_path();
    if (is_file($stamp)) {
        unlink($stamp);
    }
    if (pid_is_runner($pid)) {
        exec('kill -TERM ' . $pid . ' 2>/dev/null');
    }
}

function start_project(PDO $db, int $projectId): void
{
    set_project_runner($db, $projectId, true);
    start_runner(PHP_BINARY, app_root() . '/bin/loop.php', runner_pid_path(), runner_log_path());
    start_unstick(PHP_BINARY, app_root() . '/bin/unstick.php');
}

function project_in_progress_count(PDO $db, int $projectId): int
{
    $stmt = $db->prepare("SELECT COUNT(*) FROM tickets WHERE project_id = :id AND status = 'in_progress'");
    $stmt->execute(['id' => $projectId]);
    return (int) $stmt->fetchColumn();
}

function stop_project(PDO $db, int $projectId): void
{
    if (project_by_id($db, $projectId) === null) {
        throw new InvalidArgumentException('That project does not exist.');
    }
    // A ticket already with the agent finishes. Nothing new is claimed.
    if (project_in_progress_count($db, $projectId) > 0) {
        set_project_runner_state($db, $projectId, 2);
        return;
    }
    set_project_runner_state($db, $projectId, 0);
    if (active_project_ids($db) === []) {
        stop_runner(runner_pid_path());
    }
}

/** A stopping project with no ticket in progress is stopped. */
function settle_stopping_projects(PDO $db): void
{
    foreach (project_ids_in_states($db, [2]) as $id) {
        if (project_in_progress_count($db, $id) === 0) {
            set_project_runner_state($db, $id, 0);
        }
    }
}

/** Keep the background loop matched to the projects that are started or still finishing a ticket. */
function reconcile_runner(PDO $db): void
{
    settle_stopping_projects($db);
    $pidPath = runner_pid_path();
    if (active_project_ids($db) === []) {
        if (runner_alive($pidPath)) {
            stop_runner($pidPath);
        }
        return;
    }
    start_runner(PHP_BINARY, app_root() . '/bin/loop.php', $pidPath, runner_log_path());
    start_unstick(PHP_BINARY, app_root() . '/bin/unstick.php');
}

function unstick_pid_path(): string
{
    $override = getenv('UNSTICK_PID_PATH');
    if (is_string($override) && $override !== '') {
        return $override;
    }
    return app_root() . '/data/unstick.pid';
}

function unstick_log_path(): string
{
    $override = getenv('UNSTICK_LOG_PATH');
    if (is_string($override) && $override !== '') {
        return $override;
    }
    return app_root() . '/data/unstick.log';
}

function unstick_interval(): int
{
    $value = (int) env_value('UNSTICK_INTERVAL_SECONDS', '300');
    return $value < 1 ? 300 : $value;
}

function unstick_alive(string $pidPath): bool
{
    if (!is_file($pidPath)) {
        return false;
    }
    return pid_matches((int) trim((string) file_get_contents($pidPath)), 'unstick.php');
}

function start_unstick(string $php, string $script): void
{
    $pidPath = unstick_pid_path();
    if (unstick_alive($pidPath)) {
        if (!owned_by_other_server($pidPath)) {
            return;
        }
        // Started by an earlier web server. Removing its pid file makes it stop; wait, then replace it.
        $old = (int) trim((string) file_get_contents($pidPath));
        unlink($pidPath);
        $deadline = time() + 3;
        while (time() <= $deadline && pid_matches($old, 'unstick.php')) {
            usleep(50000);
        }
    }
    if (is_file($pidPath)) {
        unlink($pidPath);
    }
    $logPath = unstick_log_path();
    foreach ([dirname($pidPath), dirname($logPath)] as $dir) {
        if (!is_dir($dir) && !mkdir($dir, 0700, true) && !is_dir($dir)) {
            throw new RuntimeException('Could not start the stuck-ticket check.');
        }
    }
    shell_exec(background_command($php, $script, $logPath));
    $deadline = time() + 3;
    while (time() <= $deadline) {
        if (unstick_alive($pidPath)) {
            return;
        }
        usleep(50000);
    }
    throw new RuntimeException('The stuck-ticket check did not start.');
}

/**
 * The check that runs outside the ticket loop. A dead agent is blocked.
 * A checker that has not looped for 5 minutes is restarted, which is what frees a wedged queue.
 */
function recover_stuck_runner(PDO $db): string
{
    $pidPath = runner_pid_path();
    $alive = runner_alive($pidPath);
    $action = runner_recovery_action($alive, runner_beat_age(time()), active_project_ids($db) !== []);
    $notes = [];
    if ($action === 'stop' || $action === 'restart') {
        $old = is_file($pidPath) ? (int) trim((string) file_get_contents($pidPath)) : 0;
        stop_runner($pidPath);
        $deadline = time() + 5;
        while (time() <= $deadline && $old > 0 && pid_is_runner($old)) {
            usleep(100000);
        }
        $notes[] = 'restarted the stuck checker';
    }
    if (($action === 'start' || $action === 'restart') && active_project_ids($db) !== []) {
        start_runner(PHP_BINARY, app_root() . '/bin/loop.php', $pidPath, runner_log_path());
    }
    try {
        $watch = watch_once($db);
        if ($watch !== 'nothing in progress') {
            $notes[] = $watch;
        }
    } catch (Throwable $e) {
        $notes[] = 'watch error';
    }
    try {
        $cleaned = sweep_ticket_resources($db);
        if ($cleaned !== '') {
            $notes[] = $cleaned;
        }
    } catch (Throwable) {
        $notes[] = 'cleanup error';
    }
    $returned = release_runner_blocks($db);
    if ($returned !== '') {
        $notes[] = $returned;
    }
    return $notes === [] ? 'ok' : implode('; ', $notes);
}

/** True when the blocked note is a failure of this runner, not a question for a person. */
function runner_fault_note(string $note): bool
{
    if (str_contains($note, 'Sent back by the checker')) {
        return false;
    }
    foreach ([
        'No agent log was written',
        'Cursor agent exited without reporting',
        'Cursor agent did not start',
        'The agent start did not return',
        'Could not store the agent log',
        'Cursor agent was still running after',
    ] as $part) {
        if (str_contains($note, $part)) {
            return true;
        }
    }
    return false;
}

/** Put blocked tickets back to to-do when the checker can repair the failure. One automatic return each. */
function release_runner_blocks(PDO $db): string
{
    $rows = $db->query('SELECT * FROM tickets WHERE status = \'need_help\'')->fetchAll(PDO::FETCH_ASSOC);
    $keys = [];
    foreach ($rows as $row) {
        $note = (string) ($row['help_note'] ?? '');
        $returns = (int) ($row['checker_returns'] ?? 0);
        $key = (string) $row['ticket_key'];
        $dirtyKey = dirty_directory_ticket_key($note);
        if ($dirtyKey === $key && $returns < 2) {
            $action = repair_dirty_ticket_checkout($db, $row);
            if ($action === '') {
                continue;
            }
            $answer = $action === 'stashed'
                ? 'Sent back by the checker. Uncommitted changes that do not belong to this ticket were stashed. Start the ticket over. Do not restore that stash.'
                : 'Sent back by the checker. Uncommitted work that belongs to this ticket was committed. Continue the existing branch and pull request. Do not start the ticket over. Fix only the failure described above.';
            requeue_ticket($db, $key, $answer);
            $db->prepare('UPDATE tickets SET checker_returns = COALESCE(checker_returns, 0) + 1 WHERE ticket_key = :key')
                ->execute(['key' => $key]);
            $keys[] = $key;
            continue;
        }
        if ($returns >= 1) {
            continue;
        }
        if (!runner_fault_note($note)) {
            continue;
        }
        requeue_ticket($db, $key, 'Sent back by the checker. Continue the existing branch and pull request. Do not start the ticket over. Fix only the failure described above.');
        $db->prepare('UPDATE tickets SET checker_returns = COALESCE(checker_returns, 0) + 1 WHERE ticket_key = :key')
            ->execute(['key' => $key]);
        $keys[] = $key;
    }
    return $keys === [] ? '' : 'sent back ' . implode(', ', $keys);
}

/** @return list<array{role:string,text:string}> */
function ticket_chat_entries(string $raw): array
{
    $entries = [];
    foreach (preg_split('/\R/', $raw) ?: [] as $line) {
        $line = trim($line);
        if ($line === '') {
            continue;
        }
        $json = json_decode($line, true);
        if (!is_array($json)) {
            $last = count($entries) - 1;
            if ($last >= 0 && $entries[$last]['role'] === 'note') {
                $entries[$last]['text'] .= "\n" . $line;
            } else {
                $entries[] = ['role' => 'note', 'text' => $line];
            }
            continue;
        }
        $type = (string) ($json['type'] ?? '');
        if ($type === 'assistant' || $type === 'user') {
            $text = chat_message_text($json['message'] ?? $json);
            if ($text !== '') {
                $entries[] = ['role' => $type === 'user' ? 'you' : 'agent', 'text' => $text];
            }
            continue;
        }
        if ($type === 'tool_call') {
            $entries[] = ['role' => 'tool', 'text' => chat_tool_label($json)];
            continue;
        }
        if ($type === 'result') {
            $text = trim((string) ($json['result'] ?? ''));
            if ($text !== '') {
                $entries[] = ['role' => 'agent', 'text' => $text];
            }
        }
    }
    if (count($entries) > 400) {
        $entries = array_slice($entries, -400);
        array_unshift($entries, ['role' => 'note', 'text' => 'Earlier messages are still in the log file. Showing the latest 400.']);
    }
    return $entries;
}

function chat_message_text(mixed $message): string
{
    if (is_string($message)) {
        return trim($message);
    }
    if (!is_array($message)) {
        return '';
    }
    $parts = $message['content'] ?? null;
    if (is_string($parts)) {
        return trim($parts);
    }
    if (!is_array($parts)) {
        return trim((string) ($message['text'] ?? ''));
    }
    $bits = [];
    foreach ($parts as $part) {
        if (is_string($part)) {
            $bits[] = $part;
            continue;
        }
        if (is_array($part) && is_string($part['text'] ?? null)) {
            $bits[] = $part['text'];
        }
    }
    return trim(implode("\n", $bits));
}

function chat_tool_label(array $event): string
{
    $call = $event['tool_call'] ?? $event['toolCall'] ?? null;
    if (!is_array($call)) {
        return 'Tool';
    }
    foreach ($call as $name => $body) {
        if (!is_string($name)) {
            continue;
        }
        $label = preg_replace('/ToolCall$/', '', $name) ?? $name;
        $args = is_array($body) ? ($body['args'] ?? $body['arguments'] ?? []) : [];
        $hint = '';
        if (is_array($args)) {
            foreach (['command', 'path', 'file_path', 'target_file'] as $field) {
                if (isset($args[$field]) && is_string($args[$field]) && $args[$field] !== '') {
                    $hint = $args[$field];
                    break;
                }
            }
        }
        if (strlen($hint) > 180) {
            $hint = substr($hint, 0, 180) . '...';
        }
        return $hint === '' ? $label : $label . ' ' . $hint;
    }
    return 'Tool';
}

function ticket_agent_file(string $key, string $suffix): string
{
    $safe = preg_replace('/[^A-Za-z0-9._-]/', '_', $key);
    if (!is_string($safe) || $safe === '') {
        $safe = 'ticket';
    }
    return dirname(__DIR__) . '/data/agents/' . $safe . '.' . $suffix;
}

/** Mark a dead or overrun in-progress ticket need_help. Returns a short status line. */
function watch_once(PDO $db): string
{
    $rows = $db->query("SELECT * FROM tickets WHERE status = 'in_progress' ORDER BY updated_at ASC, id ASC")->fetchAll(PDO::FETCH_ASSOC);
    if ($rows === []) {
        return 'nothing in progress';
    }
    $notes = [];
    $onlyOne = count($rows) === 1;
    foreach ($rows as $ticket) {
        try {
            $notes[] = watch_ticket($db, $ticket, $onlyOne);
        } catch (Throwable) {
            $notes[] = (string) $ticket['ticket_key'] . ' unchanged';
        }
    }
    return implode(', ', $notes);
}

function watch_ticket(PDO $db, array $ticket, bool $onlyOne): string
{
    $key = (string) $ticket['ticket_key'];
    $pidPath = ticket_agent_file($key, 'pid');
    if (!is_file($pidPath) && $onlyOne) {
        $pidPath = app_root() . '/data/agent.pid';
    }
    $pid = is_file($pidPath) ? (int) trim((string) file_get_contents($pidPath)) : 0;
    $alive = pid_matches($pid, basename(env_value('AGENT_BIN', 'agent')));
    $now = time();
    $since = strtotime((string) ($ticket['updated_at'] ?? ''));
    $age = $since === false ? PHP_INT_MAX : $now - $since;
    $logPath = ticket_agent_file($key, 'log');
    $logMtime = is_file($logPath) ? filemtime($logPath) : false;
    $logQuiet = $logMtime === false ? null : $now - (int) $logMtime;
    // A long tool call can leave the log still while the Cursor chat keeps changing.
    $logQuiet = agent_quiet_seconds_from($logQuiet, cursor_chat_quiet_seconds(agent_session_id($logPath), $now));
    // Neither changes while a long test or build runs, so busy CPU in the agent's processes counts too.
    if ($alive) {
        $logQuiet = agent_quiet_seconds_from(
            $logQuiet,
            agent_cpu_quiet_seconds(ticket_agent_file($key, 'cpu'), $pid, process_tree_cpu_seconds($pid), $now)
        );
    }
    $max = ticket_max_minutes($ticket);
    $quietAfter = agent_quiet_seconds();
    $check = agent_check($alive, $age, $logQuiet, $max, 120, $quietAfter);
    if ($check === 'ok') {
        if (str_starts_with((string) ($ticket['help_note'] ?? ''), 'Agent check:')) {
            $db->prepare("UPDATE tickets SET help_note = '' WHERE ticket_key = :key AND status = 'in_progress'")
                ->execute(['key' => $key]);
        }
        return $key . ' ok';
    }
    if ($check === 'quiet') {
        return return_quiet_agent($db, $ticket, $pid, $logPath, $quietAfter);
    }
    if ($alive) {
        stop_process($pid);
    }
    $tail = agent_log_excerpt($logPath);
    if (!$alive) {
        $note = $tail === ''
            ? 'Cursor agent exited without reporting. No agent log was written.'
            : 'Cursor agent exited without reporting. Last log: ' . $tail;
    } else {
        $note = stuck_reason($ticket, true, $now, $max)
            ?? 'Cursor agent was still running after ' . $max . ' minutes and was stopped.';
        if ($tail !== '') {
            $note .= ' Last log: ' . $tail;
        }
    }
    report_ticket($db, $key, 'need_help', [], $note);
    return $key . ' need_help';
}

/** Seconds without a log line or chat change before a live agent is stopped and its ticket returned to to-do. */
function agent_quiet_seconds(): int
{
    $value = (int) env_value('AGENT_QUIET_SECONDS', '300');
    return $value < 60 ? 300 : $value;
}

/** How many times a silent agent's ticket goes back to to-do before it is blocked instead. */
function agent_quiet_retries(): int
{
    $value = (int) env_value('AGENT_QUIET_RETRIES', '3');
    return $value < 0 ? 3 : $value;
}

/**
 * Stop a live agent that has written nothing for $quietAfter seconds. The ticket goes back to to-do
 * so the loop picks it up again on the same branch. After AGENT_QUIET_RETRIES returns it is blocked.
 */
function return_quiet_agent(PDO $db, array $ticket, int $pid, string $logPath, int $quietAfter): string
{
    $key = (string) $ticket['ticket_key'];
    stop_process($pid);
    $minutes = (int) round($quietAfter / 60);
    $tail = agent_log_excerpt($logPath);
    $returns = (int) ($ticket['quiet_returns'] ?? 0);
    if ($returns >= agent_quiet_retries()) {
        $note = 'The agent was stopped ' . ($returns + 1) . " times for writing nothing to its log or chat and using almost no CPU for {$minutes} minutes. It needs a person to look.";
        if ($tail !== '') {
            $note .= ' Last log: ' . $tail;
        }
        report_ticket($db, $key, 'need_help', [], $note);
        return $key . ' need_help';
    }
    // Keep earlier notes and answers so the next run still sees them. A legacy "Agent check:" note is dropped.
    $previous = trim((string) ($ticket['help_note'] ?? ''));
    if (str_starts_with($previous, 'Agent check:')) {
        $previous = '';
    }
    $stop = "Stopped by the checker: the agent wrote nothing to its log or chat and used almost no CPU for {$minutes} minutes. "
        . 'Continue the existing branch and pull request. Do not start the ticket over. '
        . 'Avoid commands that run for minutes without output.';
    if ($tail !== '') {
        $stop .= ' Last log: ' . $tail;
    }
    return_quiet_ticket($db, $key, $previous === '' ? $stop : $previous . "\n\n" . $stop);
    return $key . ' sent back (quiet)';
}

/** @return list<array{filename:string,path:string}> */
function ticket_attachment_files(PDO $db, string $key): array
{
    $directory = app_root() . '/data/attachments';
    $files = [];
    foreach (list_ticket_attachments($db, $key) as $row) {
        $found = find_attachment($db, (int) $row['id'], $directory);
        if ($found === null) {
            continue;
        }
        $files[] = [
            'filename' => (string) $found['filename'],
            'path' => (string) $found['path'],
        ];
    }
    return $files;
}

function run_once(PDO $db, ?array $projectIds = null): string
{
    // A draft agent only reads (plan mode), so it runs beside a ticket agent. Its errors never stop tickets.
    // null checks every project. The loop passes the projects whose Start is on.
    try {
        $draft = draft_once($db, $projectIds);
    } catch (Throwable $e) {
        $draft = 'draft error: ' . $e->getMessage();
    }
    $line = run_ticket_once($db, $projectIds);
    return $draft === '' ? $line : $draft . '; ' . $line;
}

function run_ticket_once(PDO $db, ?array $projectIds = null): string
{
    $watch = watch_once($db);
    // Before claiming: a ticket the watch just sent back is cleaned before it runs again.
    try {
        $cleaned = sweep_ticket_resources($db);
    } catch (Throwable) {
        $cleaned = 'cleanup error';
    }
    $review = review_once($db, null, $projectIds);
    $started = [];
    $problems = [];
    for ($i = 0; $i < 32; $i++) {
        $ticket = claim_next_ticket($db, $projectIds);
        if ($ticket === null) {
            break;
        }
        $key = (string) $ticket['ticket_key'];
        try {
            $ticket['attachments'] = ticket_attachment_files($db, $key);
            $projectId = (int) ($ticket['project_id'] ?? 0);
            $spec = ticket_spec($ticket);
            if ($spec !== null) {
                $epics = list_epics($db, $projectId);
                $ticket['work_item'] = [
                    'spec' => $spec,
                    'epic' => $epics[(string) ($ticket['epic'] ?? '')] ?? null,
                    'meta' => work_item_meta($db, $projectId),
                ];
            }
            $project = $projectId > 0 ? project_by_id($db, $projectId) : null;
            if ((string) ($ticket['bug_of'] ?? '') !== '') {
                $ticket['bug_ref'] = bug_reference($db, (string) $ticket['bug_of'], $project);
            }
            $config = $project !== null ? agent_config_for_project($db, $project) : agent_config();
            if ($project !== null && (string) $project['directory'] !== '' && is_dir((string) $project['directory'])) {
                $config['repo_path'] = prepare_ticket_worktree((string) $project['directory'], (string) $project['base_branch'], $key);
                $cypress = (string) ($config['cypress_path'] ?? '');
                if ($cypress !== '' && is_dir($cypress)) {
                    $config['cypress_path'] = prepare_ticket_worktree($cypress, (string) $project['base_branch'], $key);
                }
            }
            $config['pid_path'] = ticket_agent_file($key, 'pid');
            $config['log_path'] = ticket_agent_file($key, 'log');
            $config['tmp_dir'] = ensure_ticket_tmp_dir($key);
            start_agent($config, $ticket);
            $started[] = 'started ' . $key;
        } catch (Throwable $e) {
            try {
                report_ticket($db, $key, 'need_help', [], 'Cursor agent did not start: ' . $e->getMessage());
            } catch (Throwable) {
                // The original start error is the one to surface.
            }
            $problems[] = $key . ' need_help';
        }
    }
    $bits = [];
    if ($watch !== 'nothing in progress') {
        $bits[] = $watch;
    }
    if ($cleaned !== '') {
        $bits[] = $cleaned;
    }
    if ($review !== '') {
        $bits[] = $review;
    }
    foreach (array_merge($started, $problems) as $bit) {
        $bits[] = $bit;
    }
    return $bits === [] ? 'nothing to run' : implode('; ', $bits);
}

/**
 * What the agent fixing a bug needs from the ticket the bug is in: its spec, pull requests, notes,
 * test evidence, its agent log and how to see its changes. Null when the ticket is gone.
 * @return array<string, mixed>|null
 */
function bug_reference(PDO $db, string $key, ?array $project): ?array
{
    try {
        $ref = load_ticket($db, $key);
    } catch (Throwable) {
        return null;
    }
    $log = ticket_agent_file($key, 'log');
    $lastWords = [];
    if (is_file($log)) {
        $size = (int) filesize($log);
        $handle = fopen($log, 'rb');
        if ($handle !== false) {
            $read = min($size, 2000000);
            fseek($handle, $size - $read);
            $raw = (string) fread($handle, max(1, $read));
            fclose($handle);
            foreach (array_reverse(ticket_chat_entries($raw)) as $entry) {
                if (($entry['role'] ?? '') === 'agent' && trim((string) $entry['text']) !== '') {
                    $lastWords[] = trim((string) $entry['text']);
                    if (count($lastWords) === 3) {
                        break;
                    }
                }
            }
            $lastWords = array_reverse($lastWords);
        }
    }
    $repo = is_array($project) ? (string) ($project['directory'] ?? '') : '';
    $base = is_array($project) ? (string) ($project['base_branch'] ?? 'main') : 'main';
    $commits = [];
    if ($repo !== '' && is_dir($repo)) {
        exec('git -C ' . escapeshellarg($repo) . ' log --oneline -n 20 --fixed-strings --grep=' . escapeshellarg($key)
            . ' ' . escapeshellarg('origin/' . $base) . ' 2>/dev/null', $commits);
    }
    return [
        'key' => $key,
        'summary' => (string) $ref['summary'],
        'status' => (string) $ref['status'],
        'description' => (string) $ref['description'],
        'spec' => (string) ($ref['spec'] ?? ''),
        'pr_urls' => array_values(array_filter(preg_split('/\s+/', trim((string) ($ref['pr_urls'] ?? ''))) ?: [])),
        'help_note' => (string) ($ref['help_note'] ?? ''),
        'evidence' => (string) ($ref['evidence'] ?? ''),
        'log_path' => is_file($log) ? $log : '',
        'log_bytes' => is_file($log) ? (int) filesize($log) : 0,
        'last_words' => $lastWords,
        'repo' => $repo,
        'base' => $base,
        'commits' => $commits,
    ];
}
