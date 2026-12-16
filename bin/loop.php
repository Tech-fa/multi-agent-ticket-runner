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
$pidPath = runner_pid_path();
$pid = getmypid();
if ($pid === false) {
    fwrite(STDERR, "Could not read the process id.\n");
    exit(1);
}
$dir = dirname($pidPath);
if (!is_dir($dir) && !mkdir($dir, 0700, true) && !is_dir($dir)) {
    fwrite(STDERR, "Could not store the runner pid.\n");
    exit(1);
}
try {
    runner_write_stamp();
    runner_touch_beat();
} catch (Throwable $e) {
    fwrite(STDERR, $e->getMessage() . "\n");
    exit(1);
}
file_put_contents($pidPath, (string) $pid);
$server = app_server_pid();
write_owner($pidPath, $server);

try {
    $db = open_database();
    $interval = runner_interval();
    // Stops with the web server that started it.
    while (runner_owns_pid($pidPath, $pid) && !app_server_gone($server)) {
        try {
            runner_touch_beat();
            settle_stopping_projects($db);
            if (active_project_ids($db) === []) {
                break;
            }
            fwrite(STDOUT, gmdate('c') . ' ' . run_once($db, running_project_ids($db)) . "\n");
            fflush(STDOUT);
        } catch (Throwable $e) {
            fwrite(STDERR, gmdate('c') . ' ' . $e->getMessage() . "\n");
            fflush(STDERR);
        }
        if (!runner_sleep($pidPath, $pid, $interval, $server)) {
            break;
        }
    }
} catch (Throwable $e) {
    fwrite(STDERR, $e->getMessage() . "\n");
    if (runner_owns_pid($pidPath, $pid)) {
        unlink($pidPath);
    }
    exit(1);
}

// The app was stopped: stop its agents too, so nothing keeps working on the repos without it.
if (app_server_gone($server)) {
    try {
        fwrite(STDOUT, gmdate('c') . ' app stopped: ' . stop_all_agents(open_database(), 'Stopped because the app was stopped.') . "\n");
    } catch (Throwable $e) {
        fwrite(STDERR, gmdate('c') . ' ' . $e->getMessage() . "\n");
    }
}

if (runner_owns_pid($pidPath, $pid)) {
    unlink($pidPath);
}
