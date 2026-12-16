<?php

declare(strict_types=1);

/* Serves a project's style page. Sandboxed: its scripts run, but it gets no access to this app. */

require dirname(__DIR__) . '/src/bootstrap.php';
require dirname(__DIR__) . '/src/web.php';

boot();
web_session();

try {
    $db = open_database();
    $username = env_value('APP_USERNAME');
} catch (Throwable) {
    http_response_code(404);
    exit;
}
if (!(isset($_SESSION['user']) && same($username, (string) $_SESSION['user']))) {
    header('Location: index.php', true, 302);
    exit;
}

session_write_close();
$projectId = (int) ($_GET['project'] ?? 0);
$body = $projectId > 0 ? project_style($db, $projectId) : '';
if ($body === '') {
    http_response_code(404);
    header('Content-Type: text/plain; charset=UTF-8');
    echo 'This project has no style page.';
    exit;
}

header('Content-Type: text/html; charset=UTF-8');
header("Content-Security-Policy: sandbox allow-scripts; default-src 'none'; img-src data: https:; font-src data: https:; style-src 'unsafe-inline' https:; script-src 'unsafe-inline'; form-action 'none'; base-uri 'none'; frame-ancestors 'self'");
header('X-Content-Type-Options: nosniff');
header('Referrer-Policy: no-referrer');
header('Cache-Control: private, no-store');
echo $body;
