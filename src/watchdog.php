<?php

declare(strict_types=1);

/**
 * Decide what to do with the in-progress ticket.
 * Returns null when it is healthy, or a need_help note when it is stuck.
 */
/**
 * ok: leave the ticket alone.
 * dead: the process is gone after the grace period.
 * quiet: the process is alive, the ticket is at least $quietAfter seconds old, and the log has not changed for as long.
 *        The caller stops the agent and returns the ticket to to-do.
 * overrun: the process is still alive past the maximum run time.
 */
function agent_check(bool $alive, int $ageSeconds, ?int $logQuietSeconds, int $maxMinutes, int $graceSeconds = 120, int $quietAfter = 300): string
{
    if (!$alive) {
        return $ageSeconds > $graceSeconds ? 'dead' : 'ok';
    }
    if ($ageSeconds > $maxMinutes * 60) {
        return 'overrun';
    }
    $quiet = $logQuietSeconds === null || $logQuietSeconds >= $quietAfter;
    if ($ageSeconds >= $quietAfter && $quiet) {
        return 'quiet';
    }
    return 'ok';
}

function agent_log_excerpt(string $path, int $max = 500): string
{
    if (!is_file($path)) {
        return '';
    }
    $raw = trim((string) file_get_contents($path));
    if ($raw === '') {
        return '';
    }
    if (strlen($raw) > $max) {
        $raw = substr($raw, -$max);
    }
    $flat = preg_replace('/\s+/', ' ', $raw);
    return trim(is_string($flat) ? $flat : $raw);
}

function stuck_reason(array $ticket, bool $alive, int $now, int $maxMinutes, int $graceSeconds = 120): ?string
{
    $since = strtotime((string) $ticket['updated_at']);
    $age = $since === false ? PHP_INT_MAX : $now - $since;
    if (!$alive) {
        return $age > $graceSeconds
            ? 'Cursor agent exited without reporting. See data/agent.log.'
            : null;
    }
    return $age > $maxMinutes * 60
        ? "Cursor agent was still running after {$maxMinutes} minutes and was stopped. See data/agent.log."
        : null;
}

function pid_alive(int $pid): bool
{
    if ($pid < 1) {
        return false;
    }
    if (is_dir('/proc')) {
        return is_dir('/proc/' . $pid);
    }
    exec('kill -0 ' . $pid . ' 2>/dev/null', $out, $code);
    return $code === 0;
}

function pid_command(int $pid): ?string
{
    $file = '/proc/' . $pid . '/cmdline';
    if (is_readable($file)) {
        return str_replace("\0", ' ', (string) file_get_contents($file));
    }
    $out = [];
    exec('ps -p ' . $pid . ' -o command= 2>/dev/null', $out, $code);
    if ($code !== 0 || !isset($out[0])) {
        return null;
    }
    return trim(implode("\n", $out));
}

/** True when the pid is alive and its command line contains $needle. */
function pid_matches(int $pid, string $needle): bool
{
    if (!pid_alive($pid)) {
        return false;
    }
    $command = pid_command($pid);
    if ($command === null) {
        return true;
    }
    return str_contains($command, $needle);
}

/**
 * The pid and every process below it. Collected before anything is stopped: once a parent exits,
 * its children move to init and can no longer be found from it.
 * @return list<int>
 */
function process_tree(int $pid): array
{
    $all = [$pid];
    $queue = [$pid];
    while ($queue !== []) {
        $parent = array_shift($queue);
        $out = [];
        exec('pgrep -P ' . $parent . ' 2>/dev/null', $out);
        foreach ($out as $line) {
            $child = (int) trim($line);
            if ($child > 0 && !in_array($child, $all, true)) {
                $all[] = $child;
                $queue[] = $child;
            }
        }
    }
    return $all;
}

/** Stop a process and everything it started, such as an agent's shells and test runs. */
function stop_process(int $pid): void
{
    if ($pid < 1) {
        return;
    }
    $tree = process_tree($pid);
    exec('kill -TERM ' . implode(' ', $tree) . ' 2>/dev/null');
    $deadline = microtime(true) + 2;
    while (microtime(true) < $deadline && array_filter($tree, 'pid_alive') !== []) {
        usleep(100000);
    }
    $left = array_values(array_filter($tree, 'pid_alive'));
    if ($left !== []) {
        exec('kill -KILL ' . implode(' ', $left) . ' 2>/dev/null');
    }
}

/** The Cursor chat session the agent's stream-json log belongs to: the last session_id in its tail. */
function agent_session_id(string $logPath): ?string
{
    if (!is_file($logPath)) {
        return null;
    }
    $size = (int) filesize($logPath);
    $handle = fopen($logPath, 'rb');
    if ($handle === false) {
        return null;
    }
    $read = min($size, 262144);
    fseek($handle, $size - $read);
    $tail = (string) fread($handle, max(1, $read));
    fclose($handle);
    if (preg_match_all('/"session_id"\s*:\s*"([A-Za-z0-9-]{8,64})"/', $tail, $m) < 1) {
        return null;
    }
    return (string) end($m[1]);
}

function cursor_chats_dir(): string
{
    $dir = function_exists('env_value') ? env_value('CURSOR_CHATS_DIR', '') : '';
    if ($dir !== '') {
        return $dir;
    }
    $home = getenv('HOME');
    return (is_string($home) && $home !== '' ? $home : '~') . '/.cursor/chats';
}

/**
 * Seconds since the Cursor chat for $session last changed (its store.db, WAL or meta.json),
 * or null when the chat cannot be found.
 */
function cursor_chat_quiet_seconds(?string $session, int $now, ?string $chatsDir = null): ?int
{
    if ($session === null || $session === '') {
        return null;
    }
    $dirs = glob(rtrim($chatsDir ?? cursor_chats_dir(), '/') . '/*/' . $session, GLOB_ONLYDIR) ?: [];
    $latest = null;
    foreach ($dirs as $dir) {
        clearstatcache(true, $dir);
        foreach (array_merge([$dir], glob($dir . '/*') ?: []) as $path) {
            clearstatcache(true, $path);
            $mtime = @filemtime($path);
            if ($mtime !== false && ($latest === null || $mtime > $latest)) {
                $latest = $mtime;
            }
        }
    }
    return $latest === null ? null : max(0, $now - $latest);
}

/** The agent is only as quiet as its most recent sign of life: the log or the chat. */
function agent_quiet_seconds_from(?int $logQuiet, ?int $chatQuiet): ?int
{
    if ($logQuiet === null) {
        return $chatQuiet;
    }
    return $chatQuiet === null ? $logQuiet : min($logQuiet, $chatQuiet);
}

/** ps TIME such as 0:03.15, 12:01.50 or 1-02:03:04.00, in seconds. */
function parse_cpu_time(string $value): float
{
    $value = trim($value);
    $days = 0;
    if (preg_match('/\A(\d+)-(.+)\z/', $value, $m) === 1) {
        $days = (int) $m[1];
        $value = $m[2];
    }
    $seconds = 0.0;
    foreach (explode(':', $value) as $part) {
        $seconds = $seconds * 60 + (float) $part;
    }
    return $days * 86400 + $seconds;
}

/** Total CPU seconds used by the pid and every live process under it, or null when none can be read. */
function process_tree_cpu_seconds(int $pid): ?float
{
    if ($pid < 1) {
        return null;
    }
    $out = [];
    exec('ps -o time= -p ' . implode(',', process_tree($pid)) . ' 2>/dev/null', $out);
    if ($out === []) {
        return null;
    }
    $total = 0.0;
    foreach ($out as $line) {
        $total += parse_cpu_time($line);
    }
    return $total;
}

/**
 * Seconds since the agent's processes last did real work: at least $threshold CPU seconds between two checks.
 * Tests and builds keep the CPU busy while the log and chat stay still; a hung agent uses almost none.
 * The last sample is kept in $statePath. Returns null until there is a sample showing work.
 */
function agent_cpu_quiet_seconds(string $statePath, int $pid, ?float $cpu, int $now, float $threshold = 5.0): ?int
{
    if ($cpu === null) {
        return null;
    }
    $state = is_file($statePath) ? json_decode((string) file_get_contents($statePath), true) : null;
    $activeAt = null;
    if (is_array($state) && (int) ($state['pid'] ?? 0) === $pid && isset($state['cpu'])) {
        $activeAt = isset($state['active_at']) ? (int) $state['active_at'] : null;
        if ($cpu - (float) $state['cpu'] >= $threshold) {
            $activeAt = $now;
        }
    }
    @file_put_contents($statePath, json_encode(['pid' => $pid, 'cpu' => $cpu, 'active_at' => $activeAt]));
    return $activeAt === null ? null : max(0, $now - $activeAt);
}
