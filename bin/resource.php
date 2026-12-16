<?php

declare(strict_types=1);

/*
 * Used by the agent. Records a process it started that keeps running (a browser, a dev server),
 * so the runner stops it once the ticket leaves In progress.
 *
 *   php bin/resource.php --key KEY --pid 12345 --label "chrome for e2e"
 *   php bin/resource.php --key KEY --list
 */

if (PHP_SAPI !== 'cli') {
    http_response_code(404);
    exit(1);
}

require dirname(__DIR__) . '/src/bootstrap.php';

try {
    boot();
    $opts = getopt('', ['key:', 'pid:', 'label:', 'list']);
    $key = trim((string) ($opts['key'] ?? ''));
    if ($key === '') {
        throw new InvalidArgumentException('Usage: resource.php --key KEY --pid PID [--label TEXT] | --key KEY --list');
    }
    $db = open_database();
    if (isset($opts['list'])) {
        $found = ticket_resource_processes($db, $key);
        if ($found === []) {
            fwrite(STDOUT, "Nothing of {$key} is running.\n");
        }
        foreach ($found as $item) {
            fwrite(STDOUT, $item['pid'] . '  ' . $item['reason'] . '  ' . substr($item['command'], 0, 160) . "\n");
        }
        exit(0);
    }
    $pids = (array) ($opts['pid'] ?? []);
    if ($pids === []) {
        throw new InvalidArgumentException('Give --pid with the process id you started.');
    }
    foreach ($pids as $pid) {
        register_ticket_resource($db, $key, (int) $pid, (string) ($opts['label'] ?? ''));
        fwrite(STDOUT, 'registered ' . (int) $pid . ' for ' . $key . "\n");
    }
} catch (Throwable $e) {
    fwrite(STDERR, $e->getMessage() . "\n");
    exit(1);
}
