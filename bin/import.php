<?php

declare(strict_types=1);

// Import work items into the board.
//   php bin/import.php                      uses WORK_ITEMS_PATH, default internal-audit-agent-work-items.json in the app root
//   php bin/import.php --file path.json
//   php bin/import.php --check              validate only, change nothing

if (PHP_SAPI !== 'cli') {
    http_response_code(404);
    exit(1);
}

require dirname(__DIR__) . '/src/bootstrap.php';

try {
    boot();
    $file = env_value('WORK_ITEMS_PATH', app_root() . '/internal-audit-agent-work-items.json');
    $checkOnly = false;
    $projectArg = 0;
    $count = count($argv);
    for ($i = 1; $i < $count; $i++) {
        if ($argv[$i] === '--file' && isset($argv[$i + 1])) {
            $file = $argv[++$i];
        } elseif ($argv[$i] === '--project' && isset($argv[$i + 1])) {
            $projectArg = (int) $argv[++$i];
        } elseif ($argv[$i] === '--check') {
            $checkOnly = true;
        } else {
            throw new InvalidArgumentException('Usage: import.php [--file PATH] [--project ID] [--check]');
        }
    }
    if (!is_file($file)) {
        throw new InvalidArgumentException('Work items file not found: ' . $file);
    }
    $doc = parse_work_items_json((string) file_get_contents($file));
    if ($checkOnly) {
        fwrite(STDOUT, 'OK: ' . count($doc['work_items']) . ' work items, ' . count($doc['epics'] ?? []) . " epics. Nothing imported.\n");
        exit(0);
    }
    $db = open_database();
    if ($projectArg > 0) {
        if (project_by_id($db, $projectArg) === null) {
            throw new InvalidArgumentException('That project does not exist.');
        }
        $projectId = $projectArg;
    } else {
        $projects = list_projects($db);
        if (count($projects) > 1) {
            throw new InvalidArgumentException('Pass --project ID when more than one project exists.');
        }
        $projectId = count($projects) === 1 ? (int) $projects[0]['id'] : 0;
    }
    fwrite(STDOUT, import_summary(import_work_items($db, $doc, $projectId)) . "\n");
} catch (Throwable $e) {
    fwrite(STDERR, $e->getMessage() . "\n");
    exit(1);
}
