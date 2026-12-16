<?php

declare(strict_types=1);

/*
 * Stop what agents left running after their tickets and remove their temp folders.
 * The loop and the stuck-ticket check do this on their own. Run it by hand to look or to force a pass.
 *
 *   php bin/cleanup.php                 clean every ticket that has left In progress
 *   php bin/cleanup.php --key KEY       clean one ticket
 *   php bin/cleanup.php --key KEY --dry-run   list what would be stopped
 */

if (PHP_SAPI !== 'cli') {
    http_response_code(404);
    exit(1);
}

require dirname(__DIR__) . '/src/bootstrap.php';

try {
    boot();
    $opts = getopt('', ['key:', 'dry-run']);
    $db = open_database();
    $key = trim((string) ($opts['key'] ?? ''));
    if ($key === '') {
        $line = sweep_ticket_resources($db);
        fwrite(STDOUT, ($line === '' ? 'nothing to clean' : $line) . "\n");
        exit(0);
    }
    $ticket = load_ticket($db, $key);
    $dry = isset($opts['dry-run']);
    if (!$dry && (string) $ticket['status'] === 'in_progress') {
        throw new InvalidArgumentException($key . ' is in progress. Stop it first, or use --dry-run to look.');
    }
    $found = cleanup_ticket_resources($db, $key, $dry);
    if ($found === []) {
        fwrite(STDOUT, "Nothing of {$key} is running.\n");
    }
    foreach ($found as $item) {
        fwrite(STDOUT, ($dry ? 'would stop ' : 'stopped ') . $item['pid'] . '  ' . $item['reason'] . '  ' . substr($item['command'], 0, 160) . "\n");
    }
} catch (Throwable $e) {
    fwrite(STDERR, $e->getMessage() . "\n");
    exit(1);
}
