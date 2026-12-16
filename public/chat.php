<?php

declare(strict_types=1);

require dirname(__DIR__) . '/src/bootstrap.php';
require dirname(__DIR__) . '/src/web.php';
require_once dirname(__DIR__) . '/src/chrome.php';

boot();
web_start();

try {
    $db = open_database();
    $username = env_value('APP_USERNAME');
} catch (Throwable) {
    http_response_code(500);
    echo '<!DOCTYPE html><html lang="en"><meta charset="utf-8"><title>Chat</title><p>This app is not configured.</p></html>';
    exit;
}
if (!(isset($_SESSION['user']) && same($username, (string) $_SESSION['user']))) {
    header('Location: index.php', true, 302);
    exit;
}

$key = (string) ($_GET['key'] ?? '');
try {
    $ticket = load_ticket($db, $key);
} catch (InvalidArgumentException) {
    http_response_code(404);
    $ticket = null;
}
$projectId = $ticket === null ? 0 : (int) ($ticket['project_id'] ?? 0);
$project = $projectId > 0 ? project_by_id($db, $projectId) : current_project($db);
$projects = list_projects($db);
$token = csrf_token();
$logPath = $ticket === null ? '' : ticket_agent_file($key, 'log');
$raw = $logPath !== '' && is_file($logPath) ? (string) file_get_contents($logPath) : '';
$entries = ticket_chat_entries($raw);
$back = 'index.php' . ($projectId > 0 ? '?project=' . $projectId : '') . '#card-' . rawurlencode($key);
$roles = ['agent' => 'Agent', 'you' => 'You', 'tool' => 'Tool', 'note' => 'Note'];

?>
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta name="robots" content="noindex">
    <title><?= $ticket === null ? 'Chat' : e($key) . ' chat' ?></title>
    <link rel="stylesheet" href="style.css">
</head>
<body class="app">
<?php chrome_begin($projects, $project, 'board', $token); ?>
<main class="page">
    <a class="back-link" href="<?= e($back) ?>">Back to board</a>
    <?php if ($ticket === null): ?>
        <h1>No such ticket</h1>
    <?php else: ?>
        <h1><?= e($key) ?> chat</h1>
        <p class="lede"><?= e((string) $ticket['summary']) ?></p>
        <?php if ($entries === []): ?>
            <p class="hint">No conversation yet.</p>
        <?php else: ?>
            <div class="chat">
                <?php foreach ($entries as $entry): ?>
                    <article class="chat-turn chat-<?= e($entry['role']) ?>">
                        <p class="chat-role"><?= e($roles[$entry['role']] ?? 'Note') ?></p>
                        <p class="chat-body"><?= nl2br(e($entry['text']), false) ?></p>
                    </article>
                <?php endforeach; ?>
            </div>
        <?php endif; ?>
    <?php endif; ?>
</main>
<?php chrome_end(); ?>
</body>
</html>
