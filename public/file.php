<?php

declare(strict_types=1);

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

$signedIn = isset($_SESSION['user']) && same($username, (string) $_SESSION['user']);
if (!$signedIn) {
    header('Location: index.php', true, 302);
    exit;
}

$id = (int) ($_GET['id'] ?? 0);
$row = $id > 0 ? find_attachment($db, $id, app_root() . '/data/attachments') : null;
if ($row === null) {
    http_response_code(404);
    header('Content-Type: text/plain; charset=UTF-8');
    echo 'Not found.';
    exit;
}

$mime = attachment_is_image((string) $row['mime']) ? (string) $row['mime'] : 'application/octet-stream';
$filename = (string) $row['filename'];
$ascii = preg_replace('/[^A-Za-z0-9._ -]+/', '_', $filename) ?: 'file';
$disposition = attachment_is_image((string) $row['mime']) ? 'inline' : 'attachment';

header('Content-Type: ' . $mime);
header('Content-Length: ' . (string) filesize($row['path']));
header('Content-Disposition: ' . $disposition . '; filename="' . $ascii . '"');
header('X-Content-Type-Options: nosniff');
header('Cache-Control: private, no-store');
readfile($row['path']);
