<?php

declare(strict_types=1);

if (PHP_SAPI !== 'cli') {
    http_response_code(404);
    exit(1);
}

require dirname(__DIR__) . '/src/bootstrap.php';

set_time_limit(0);
try {
    boot();
} catch (Throwable $e) {
    fwrite(STDERR, $e->getMessage() . "\n");
    exit(1);
}
$pidPath = unstick_pid_path();
$pid = getmypid();
if ($pid === false) {
    fwrite(STDERR, "Could not read the process id.\n");
    exit(1);
}
$dir = dirname($pidPath);
if (!is_dir($dir) && !mkdir($dir, 0700, true) && !is_dir($dir)) {
    fwrite(STDERR, "Could not store the check pid.\n");
    exit(1);
}
file_put_contents($pidPath, (string) $pid);
$server = app_server_pid();
write_owner($pidPath, $server);

try {
    $interval = unstick_interval();
    while (true) {
        // Stops with the web server that started it.
        if (!is_file($pidPath) || (int) trim((string) file_get_contents($pidPath)) !== $pid || app_server_gone($server)) {
            break;
        }
        try {
            $db = open_database();
            fwrite(STDOUT, gmdate('c') . ' ' . recover_stuck_runner($db) . "\n");
            fflush(STDOUT);
        } catch (Throwable $e) {
            fwrite(STDERR, gmdate('c') . ' ' . $e->getMessage() . "\n");
            fflush(STDERR);
        }
        for ($i = 0; $i < $interval; $i++) {
            if (!is_file($pidPath) || (int) trim((string) file_get_contents($pidPath)) !== $pid || app_server_gone($server)) {
                break 2;
            }
            sleep(1);
        }
    }
} catch (Throwable $e) {
    fwrite(STDERR, $e->getMessage() . "\n");
    if (is_file($pidPath) && (int) trim((string) file_get_contents($pidPath)) === $pid) {
        unlink($pidPath);
    }
    exit(1);
}

if (is_file($pidPath) && (int) trim((string) file_get_contents($pidPath)) === $pid) {
    unlink($pidPath);
}
