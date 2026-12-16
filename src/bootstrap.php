<?php

declare(strict_types=1);

require_once __DIR__ . '/tickets.php';
require_once __DIR__ . '/prverify.php';
require_once __DIR__ . '/forge.php';
require_once __DIR__ . '/cypress.php';
require_once __DIR__ . '/agent.php';
require_once __DIR__ . '/watchdog.php';
require_once __DIR__ . '/runner.php';
require_once __DIR__ . '/map.php';
require_once __DIR__ . '/reqcatalog.php';
require_once __DIR__ . '/drafts.php';
require_once __DIR__ . '/resources.php';

function app_root(): string
{
    return dirname(__DIR__);
}

function load_env(string $path): void
{
    if (!is_file($path)) {
        return;
    }
    $lines = file($path, FILE_IGNORE_NEW_LINES);
    if ($lines === false) {
        return;
    }
    foreach ($lines as $line) {
        $line = trim($line);
        if ($line === '' || str_starts_with($line, '#')) {
            continue;
        }
        $eq = strpos($line, '=');
        if ($eq === false) {
            continue;
        }
        $key = trim(substr($line, 0, $eq));
        $value = trim(substr($line, $eq + 1));
        if ($value !== '' && ($value[0] === '"' || $value[0] === "'") && str_ends_with($value, $value[0])) {
            $value = substr($value, 1, -1);
        }
        if ($key !== '' && getenv($key) === false) {
            putenv($key . '=' . $value);
            $_ENV[$key] = $value;
        }
    }
}

function env_value(string $key, ?string $default = null): string
{
    $value = getenv($key);
    if ($value === false || $value === '') {
        if ($default === null) {
            throw new RuntimeException('Missing ' . $key);
        }
        return $default;
    }
    return $value;
}

function open_database(): PDO
{
    $path = env_value('SQLITE_PATH', app_root() . '/data/tickets.sqlite');
    $dir = dirname($path);
    if (!is_dir($dir) && !mkdir($dir, 0700, true) && !is_dir($dir)) {
        throw new RuntimeException('Could not create the database directory.');
    }
    $db = new PDO('sqlite:' . $path);
    $db->setAttribute(PDO::ATTR_ERRMODE, PDO::ERRMODE_EXCEPTION);
    $db->setAttribute(PDO::ATTR_DEFAULT_FETCH_MODE, PDO::FETCH_ASSOC);
    $db->exec('PRAGMA busy_timeout = 5000');
    migrate_tickets($db);
    if (PHP_SAPI === 'cli-server') {
        begin_server_session($db);
    }
    return $db;
}

function agent_config(): array
{
    $root = app_root();
    return [
        'agent_bin' => env_value('AGENT_BIN', 'agent'),
        'php_binary' => PHP_BINARY,
        'app_root' => $root,
        'repo_path' => env_value('REPO_PATH'),
        'base_branch' => env_value('BASE_BRANCH', 'main'),
        'skill_path' => $root . '/docs/skill.md',
        'project_skill' => project_skill_path(),
        'skill_template' => $root . '/templates/project-skill/SKILL.md',
        'plan_path' => $root . '/docs/project-plan.md',
        'big_picture_path' => $root . '/docs/big-picture.md',
        'log_path' => $root . '/data/agent.log',
        'pid_path' => $root . '/data/agent.pid',
    ];
}

function gh_bin(): string
{
    return env_value('GH_BIN', 'gh');
}

function boot(): void
{
    load_env(app_root() . '/.env');
}
