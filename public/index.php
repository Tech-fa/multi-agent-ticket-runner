<?php

declare(strict_types=1);

require dirname(__DIR__) . '/src/bootstrap.php';
require dirname(__DIR__) . '/src/web.php';
require_once dirname(__DIR__) . '/src/chrome.php';

boot();
web_start();

function redirect_self(string $fragment = ''): void
{
    $path = parse_url($_SERVER['REQUEST_URI'] ?? '/', PHP_URL_PATH);
    $target = is_string($path) && $path !== '' ? $path : '/';
    $query = [];
    $epic = $_POST['epic'] ?? '';
    if (is_string($epic) && preg_match('/\A[A-Za-z][A-Za-z0-9_-]{0,19}\z/', $epic) === 1) {
        $query['epic'] = $epic;
    }
    $project = $_POST['project'] ?? '';
    if (is_scalar($project) && (int) $project > 0) {
        $query['project'] = (int) $project;
    }
    if ($query !== []) {
        $target .= '?' . http_build_query($query);
    }
    if ($fragment !== '' && preg_match('/\A[A-Za-z0-9_-]+\z/', $fragment) === 1) {
        $target .= '#' . $fragment;
    }
    header('Location: ' . $target, true, 303);
    exit;
}

function epic_input(string $epic): string
{
    if ($epic === '' || preg_match('/\A[A-Za-z][A-Za-z0-9_-]{0,19}\z/', $epic) !== 1) {
        return '';
    }
    return '<input type="hidden" name="epic" value="' . e($epic) . '">';
}

function edit_href(string $key, string $epic, int $projectId = 0): string
{
    $params = ['edit' => $key];
    if ($projectId > 0) {
        $params = ['project' => $projectId, 'edit' => $key];
    }
    if ($epic !== '') {
        $params['epic'] = $epic;
    }
    return 'index.php?' . http_build_query($params) . '#editor';
}

function linkify_note(string $text): string
{
    $escaped = e($text);
    $linked = preg_replace(
        '#(https://(?:github\.com|bitbucket\.org)/[^\s<]+)#',
        '<a href="$1">$1</a>',
        $escaped
    );
    return is_string($linked) ? $linked : $escaped;
}

function pr_chips(string $prUrls): string
{
    $items = [];
    foreach (preg_split('/\R/', $prUrls) ?: [] as $url) {
        $url = trim($url);
        if ($url === '') {
            continue;
        }
        $number = forge_pr_number($url);
        if ($number !== null) {
            $items[] = '<a href="' . e($url) . '" title="' . e(forge_label(forge_kind($url))) . '">PR ' . $number . '</a>';
        } elseif (preg_match('#\Ahttps://(?:github\.com|bitbucket\.org)/#', $url) === 1) {
            $items[] = '<a href="' . e($url) . '">Pull request</a>';
        } else {
            $items[] = '<span>' . e($url) . '</span>';
        }
    }
    return $items === [] ? '' : '<span class="prs">' . implode(' ', $items) . '</span>';
}

function board_href(int $projectId): string
{
    return $projectId > 0 ? 'index.php?project=' . $projectId : 'index.php';
}

function epic_href(int $projectId, string $epicId): string
{
    $params = ['epic' => $epicId];
    if ($projectId > 0) {
        $params['project'] = $projectId;
    }
    return 'index.php?' . http_build_query($params);
}

function card_href(int $projectId, string $key): string
{
    return board_href($projectId) . '#card-' . rawurlencode($key);
}

function pr_comments_html(string $json): string
{
    $items = [];
    foreach (pr_comments_list($json) as $row) {
        $body = trim((string) ($row['body'] ?? ''));
        if ($body === '') {
            continue;
        }
        $author = trim((string) ($row['author'] ?? ''));
        $url = (string) ($row['url'] ?? '');
        $text = '<strong>' . e($author !== '' ? $author : 'Comment') . '</strong> ' . nl2br(e($body), false);
        if (preg_match('#\Ahttps://(?:github\.com|bitbucket\.org)/#', $url) === 1) {
            $text .= ' <a href="' . e($url) . '">on the pull request</a>';
        }
        $items[] = '<li>' . $text . '</li>';
    }
    if ($items === []) {
        return '';
    }
    return '<p class="evidence-label">Pull request comments</p><ul class="comments">' . implode('', $items) . '</ul>';
}

$error = '';
$notice = '';
$createFailed = false;
$failedEditKey = '';
$failedInput = null;
$openDialog = '';
$uploadTooLarge = ($_SERVER['REQUEST_METHOD'] ?? '') === 'POST'
    && $_POST === []
    && str_contains((string) ($_SERVER['CONTENT_TYPE'] ?? ''), 'multipart/form-data');
try {
    $db = open_database();
    $username = env_value('APP_USERNAME');
    $password = env_value('APP_PASSWORD');
} catch (Throwable $e) {
    http_response_code(500);
    echo '<!DOCTYPE html><html lang="en"><meta charset="utf-8"><title>Ticket runner</title><p>This app is not configured. Copy .env.example to .env and set the login.</p></html>';
    exit;
}

if ($uploadTooLarge) {
    $error = 'The upload was too large.';
    if ((string) ($_GET['edit'] ?? '') === '') {
        $openDialog = 'import-dialog';
    }
} elseif (($_SERVER['REQUEST_METHOD'] ?? 'GET') === 'POST') {
    if (!csrf_ok()) {
        $error = 'The form expired. Try again.';
    } elseif (($_POST['action'] ?? '') === 'logout') {
        $_SESSION = [];
        session_destroy();
        redirect_self();
    } elseif (($_POST['action'] ?? '') === 'stop-ticket' && isset($_SESSION['user'])) {
        try {
            stop_running_ticket($db, (string) ($_POST['key'] ?? ''));
            redirect_self('card-' . (string) ($_POST['key'] ?? ''));
        } catch (InvalidArgumentException $e) {
            $error = $e->getMessage();
        }
    } elseif (($_POST['action'] ?? '') === 'requeue' && isset($_SESSION['user'])) {
        try {
            requeue_ticket($db, (string) ($_POST['key'] ?? ''), (string) ($_POST['answer'] ?? ''));
            redirect_self();
        } catch (InvalidArgumentException $e) {
            $error = $e->getMessage();
        }
    } elseif (($_POST['action'] ?? '') === 'import' && isset($_SESSION['user'])) {
        try {
            $upload = $_FILES['work_items'] ?? null;
            if (!is_array($upload) || (int) ($upload['error'] ?? UPLOAD_ERR_NO_FILE) !== UPLOAD_ERR_OK || !is_uploaded_file((string) $upload['tmp_name'])) {
                throw new InvalidArgumentException('Choose a work items JSON file.');
            }
            if ((int) $upload['size'] > 4 * 1024 * 1024) {
                throw new InvalidArgumentException('The work items file must be 4MB or smaller.');
            }
            $doc = parse_work_items_json((string) file_get_contents((string) $upload['tmp_name']));
            $project = current_project($db);
            if ($project === null) {
                throw new InvalidArgumentException('Create a project first.');
            }
            $_SESSION['notice'] = import_summary(import_work_items($db, $doc, (int) $project['id']));
            redirect_self();
        } catch (InvalidArgumentException $e) {
            $error = $e->getMessage();
            $openDialog = 'import-dialog';
        } catch (PDOException) {
            $error = 'Could not save the work items.';
            $openDialog = 'import-dialog';
        }
    } elseif (($_POST['action'] ?? '') === 'create' && isset($_SESSION['user'])) {
        try {
            $project = current_project($db);
            if ($project === null) {
                throw new InvalidArgumentException('Create a project first.');
            }
            $failedInput = ticket_input_from_post($_POST);
            $newKey = create_ticket_from_form($db, $failedInput, (string) $project['key_prefix'], (int) $project['id']);
            save_uploaded_files($db, $newKey, $_FILES['files'] ?? [], app_root() . '/data/attachments');
            $_SESSION['notice'] = 'Added ' . $newKey . '.';
            redirect_self('card-' . $newKey);
        } catch (InvalidArgumentException $e) {
            $error = $e->getMessage();
            $createFailed = true;
        } catch (PDOException) {
            $error = 'Could not save the ticket.';
            $createFailed = true;
        }
    } elseif (($_POST['action'] ?? '') === 'update' && isset($_SESSION['user'])) {
        $failedEditKey = (string) ($_POST['key'] ?? '');
        $failedInput = ticket_input_from_post($_POST);
        try {
            save_ticket_edit($db, $failedEditKey, $failedInput);
            save_uploaded_files($db, $failedEditKey, $_FILES['files'] ?? [], app_root() . '/data/attachments');
            redirect_self('card-' . $failedEditKey);
        } catch (InvalidArgumentException $e) {
            $error = $e->getMessage();
        } catch (PDOException) {
            $error = 'Could not save the ticket.';
        }
    } elseif (($_POST['action'] ?? '') === 'delete' && isset($_SESSION['user'])) {
        $key = (string) ($_POST['key'] ?? '');
        try {
            if (($_POST['confirm'] ?? '') !== 'yes') {
                throw new InvalidArgumentException('Tick the box to delete the ticket.');
            }
            $affected = delete_ticket($db, $key, app_root() . '/data/attachments');
            $note = 'Deleted ' . $key . '.';
            if ($affected !== []) {
                $note .= ' Removed it from the dependencies of ' . implode(', ', $affected) . '.';
            }
            $_SESSION['notice'] = $note;
            redirect_self();
        } catch (InvalidArgumentException $e) {
            $error = $e->getMessage();
        }
    } elseif (($_POST['action'] ?? '') === 'move' && isset($_SESSION['user'])) {
        $key = (string) ($_POST['key'] ?? '');
        try {
            $position = null;
            if (isset($_POST['position']) && (string) $_POST['position'] !== '') {
                if (preg_match('/\A\d{1,4}\z/', (string) $_POST['position']) !== 1) {
                    throw new InvalidArgumentException('Position must be a whole number.');
                }
                $position = (int) $_POST['position'];
            }
            move_ticket($db, $key, (string) ($_POST['direction'] ?? ''), $position);
            redirect_self('card-' . $key);
        } catch (InvalidArgumentException $e) {
            $error = $e->getMessage();
        }
    } elseif (($_POST['action'] ?? '') === 'remove-file' && isset($_SESSION['user'])) {
        try {
            delete_attachment($db, (int) ($_POST['id'] ?? 0), app_root() . '/data/attachments');
            redirect_self();
        } catch (InvalidArgumentException $e) {
            $error = $e->getMessage();
        }
    } elseif (($_POST['action'] ?? '') === 'start' && isset($_SESSION['user'])) {
        try {
            start_project($db, (int) ($_POST['project'] ?? 0));
            redirect_self();
        } catch (InvalidArgumentException | RuntimeException $e) {
            $error = $e->getMessage();
        }
    } elseif (($_POST['action'] ?? '') === 'stop' && isset($_SESSION['user'])) {
        try {
            stop_project($db, (int) ($_POST['project'] ?? 0));
            redirect_self();
        } catch (InvalidArgumentException | RuntimeException $e) {
            $error = $e->getMessage();
        }
    } elseif (($_POST['action'] ?? '') === 'parallel' && isset($_SESSION['user'])) {
        try {
            set_project_parallel($db, (int) ($_POST['project'] ?? 0), (string) ($_POST['parallel'] ?? ''));
            redirect_self();
        } catch (InvalidArgumentException $e) {
            $error = $e->getMessage();
        }
    } elseif (($_POST['action'] ?? '') === 'auto-approve' && isset($_SESSION['user'])) {
        try {
            set_project_auto_approve($db, (int) ($_POST['project'] ?? 0), ($_POST['auto_approve'] ?? '') === '1');
            redirect_self();
        } catch (InvalidArgumentException $e) {
            $error = $e->getMessage();
        }
    } elseif (($_POST['action'] ?? '') === 'login') {
        $userOk = same($username, (string) ($_POST['username'] ?? ''));
        $passOk = same($password, (string) ($_POST['password'] ?? ''));
        if ($userOk && $passOk) {
            session_regenerate_id(true);
            $_SESSION['user'] = $username;
            unset($_SESSION['csrf']);
            redirect_self();
        }
        $error = 'Invalid login.';
    }
}

$signedIn = isset($_SESSION['user']) && same($username, (string) $_SESSION['user']);
if ($signedIn) {
    try {
        reconcile_runner($db);
    } catch (RuntimeException $e) {
        if ($error === '') {
            $error = $e->getMessage();
        }
    }
}
if ($signedIn && isset($_SESSION['notice']) && is_string($_SESSION['notice'])) {
    $notice = $_SESSION['notice'];
    unset($_SESSION['notice']);
}
$projects = $signedIn ? list_projects($db) : [];
$project = $signedIn ? current_project($db) : null;
$projectId = $project === null ? 0 : (int) $project['id'];
$allTickets = $signedIn && $project !== null ? list_tickets($db, $projectId) : [];
$epics = $signedIn && $project !== null ? list_epics($db, $projectId) : [];
$statusByKey = [];
$epicProgress = [];
foreach ($allTickets as $ticket) {
    $statusByKey[$ticket['ticket_key']] = $ticket['status'];
    if ($ticket['epic'] !== '') {
        $epicProgress[$ticket['epic']]['total'] = ($epicProgress[$ticket['epic']]['total'] ?? 0) + 1;
        if ($ticket['status'] === 'done') {
            $epicProgress[$ticket['epic']]['done'] = ($epicProgress[$ticket['epic']]['done'] ?? 0) + 1;
        }
    }
}
$requirementText = [];
foreach (json_decode(($signedIn && $project !== null ? work_item_meta($db, $projectId) : [])['requirements'] ?? '{}', true) ?: [] as $rid => $req) {
    if (is_array($req)) {
        $requirementText[(string) $rid] = (string) ($req['text'] ?? '');
    }
}
$glossaryByTerm = [];
foreach (json_decode(($signedIn && $project !== null ? work_item_meta($db, $projectId) : [])['glossary'] ?? '[]', true) ?: [] as $entry) {
    if (is_array($entry) && isset($entry['term'], $entry['definition'])) {
        $glossaryByTerm[(string) $entry['term']] = (string) $entry['definition'];
    }
}
$epicFilter = (string) ($_GET['epic'] ?? '');
if ($epicFilter !== '' && !isset($epics[$epicFilter])) {
    $epicFilter = '';
}
$columns = [];
foreach ($allTickets as $ticket) {
    if ($epicFilter !== '' && $ticket['epic'] !== $epicFilter) {
        continue;
    }
    $columns[$ticket['status']][] = $ticket;
}
$token = csrf_token();
$filesByTicket = $signedIn ? attachments_by_ticket($db) : [];
$runnerOn = $signedIn && $project !== null && project_runner_on($project);
$runnerStopping = $signedIn && $project !== null && project_runner_stopping($project);
$autoApprove = $signedIn && $project !== null && project_auto_approve($project);
$parallel = $project === null ? 1 : project_parallel_limit($project);
$editKey = $failedEditKey !== '' ? $failedEditKey : (string) ($_GET['edit'] ?? '');
$editTicket = null;
if ($signedIn && $editKey !== '') {
    foreach ($allTickets as $candidate) {
        if ((string) $candidate['ticket_key'] === $editKey) {
            $editTicket = $candidate;
            break;
        }
    }
}
$isNew = $signedIn && $project !== null && $editTicket === null && ($createFailed || isset($_GET['new']));
if ($isNew) {
    // The full form for a ticket that does not exist yet.
    $editTicket = ['ticket_key' => '', 'status' => 'todo', 'summary' => '', 'description' => '', 'epic' => $epicFilter, 'priority' => '',
        'phase' => null, 'estimate_days' => null, 'depends_on' => '', 'spec' => ''];
}
$editInput = null;
if ($editTicket !== null && $editTicket['status'] !== 'in_progress') {
    $editInput = $failedInput ?? ticket_input_from_row($editTicket);
    // "Report a bug" opens a new ticket that points at the ticket the bug is in.
    $bugParam = trim((string) ($_GET['bug_of'] ?? ''));
    if ($isNew && $failedInput === null && $bugParam !== '') {
        foreach ($allTickets as $candidate) {
            if ((string) $candidate['ticket_key'] === $bugParam) {
                $editInput['bug_of'] = $bugParam;
                $editInput['summary'] = 'Bug in ' . $bugParam . ': ';
                break;
            }
        }
    }
}
$bugLink = ($editTicket !== null && !$isNew && $project !== null)
    ? 'index.php?' . http_build_query(['project' => $projectId, 'new' => 1, 'bug_of' => (string) $editTicket['ticket_key']])
    : '';
$dialogError = '';
if ($openDialog !== '' && $error !== '') {
    $dialogError = $error;
    $error = '';
}
$pageTitle = 'Ticket runner';
if ($signedIn && $project !== null) {
    $pageTitle = (string) $project['name'];
    if ($editTicket !== null) {
        $pageTitle = ($isNew ? 'New ticket' : (string) $editTicket['ticket_key']) . ' · ' . $pageTitle;
    } elseif ($epicFilter !== '' && isset($epics[$epicFilter])) {
        $pageTitle = (string) $epics[$epicFilter]['name'] . ' · ' . $pageTitle;
    }
}
$editBack = board_href($projectId);
if ($editTicket !== null && !$isNew) {
    $backQuery = [];
    if ($projectId > 0) {
        $backQuery['project'] = $projectId;
    }
    if ($epicFilter !== '') {
        $backQuery['epic'] = $epicFilter;
    }
    $editBack = 'index.php' . ($backQuery === [] ? '' : '?' . http_build_query($backQuery))
        . '#card-' . rawurlencode((string) $editTicket['ticket_key']);
}

?>
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta name="robots" content="noindex">
    <title><?= e($pageTitle) ?></title>
    <link rel="stylesheet" href="style.css">
</head>
<body class="<?= $signedIn ? 'app' : 'gate' ?>"<?= $signedIn && $openDialog !== '' ? ' data-dialog="' . e($openDialog) . '"' : '' ?>>
<?php if (!$signedIn): ?>
<main class="login">
    <h1>Ticket runner</h1>
    <p class="lede">One login. Tickets are created on the board.</p>
    <?php if ($error !== ''): ?><p class="error" role="alert"><?= e($error) ?></p><?php endif; ?>
    <form method="post">
        <input type="hidden" name="csrf" value="<?= e($token) ?>">
        <input type="hidden" name="action" value="login">
        <label for="username">Username</label>
        <input id="username" name="username" autocomplete="username" required>
        <label for="password">Password</label>
        <input id="password" name="password" type="password" autocomplete="current-password" required>
        <button type="submit">Log in</button>
    </form>
</main>
<?php else:
    ob_start();
    if ($project !== null): ?>
    <form method="post" action="index.php" class="runner">
        <input type="hidden" name="csrf" value="<?= e($token) ?>">
        <?= project_input($projectId) ?>
        <?= epic_input($epicFilter) ?>
        <?php if ($runnerOn): ?>
            <input type="hidden" name="action" value="stop">
            <p title="This project only. Other projects start and stop on their own. Up to the number set beside this can run at once. A ticket still waits until its dependencies are done.">Running</p>
            <button type="submit" class="danger">Stop</button>
        <?php elseif ($runnerStopping): ?>
            <input type="hidden" name="action" value="start">
            <p title="The ticket already running will finish. No further ticket from this project will start.">Stopping</p>
            <button type="submit" class="secondary">Start</button>
        <?php else: ?>
            <input type="hidden" name="action" value="start">
            <p title="This project only. Other projects start and stop on their own. Up to the number set beside this can run at once. A ticket still waits until its dependencies are done.">Stopped</p>
            <button type="submit" class="secondary">Start</button>
        <?php endif; ?>
    </form>
    <form method="post" action="index.php" class="runner">
        <input type="hidden" name="csrf" value="<?= e($token) ?>">
        <?= project_input($projectId) ?>
        <?= epic_input($epicFilter) ?>
        <input type="hidden" name="action" value="auto-approve">
        <input type="hidden" name="auto_approve" value="<?= $autoApprove ? '0' : '1' ?>">
        <?php if ($autoApprove): ?>
            <p title="A finished ticket is merged and marked done. It does not wait for review.">Auto-approve</p>
            <button type="submit" class="secondary">Review</button>
        <?php else: ?>
            <p title="A finished ticket waits in review until the pull request is approved.">Review</p>
            <button type="submit" class="secondary">Auto-approve</button>
        <?php endif; ?>
    </form>
    <form method="post" action="index.php" class="runner">
        <input type="hidden" name="csrf" value="<?= e($token) ?>">
        <?= project_input($projectId) ?>
        <?= epic_input($epicFilter) ?>
        <input type="hidden" name="action" value="parallel">
        <label for="parallel" title="How many of this project's tickets can run at once. Each one works in its own worktree. A ticket still waits until every dependency is done.">At a time
            <input id="parallel" name="parallel" type="number" min="1" max="8" required value="<?= (int) $parallel ?>">
        </label>
        <button type="submit" class="secondary">Set</button>
    </form>
    <button type="button" class="secondary" data-open-dialog="import-dialog">Import</button>
    <a class="create-btn button-link" href="<?= e('index.php?' . http_build_query(array_filter(['project' => $projectId ?: null, 'epic' => $epicFilter ?: null, 'new' => 1]))) ?>" aria-label="Add ticket" title="Add ticket">
        <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" width="16" height="16" aria-hidden="true" focusable="false"><path d="M8 3v10M3 8h10" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round"/></svg>
    </a>
    <?php endif;
    chrome_begin($projects, $project, 'board', $token, (string) ob_get_clean());
    ?>
    <?php if ($error !== ''): ?><p class="banner" role="alert"><?= e($error) ?></p><?php endif; ?>
    <?php if ($project !== null && $editTicket === null): foreach (['directory' => 'project directory', 'cypress_directory' => 'Cypress tests directory'] as $dirField => $dirLabel):
        $dirValue = (string) ($project[$dirField] ?? '');
        $dirProblem = $dirValue === '' ? '' : forge_checkout_problem($dirValue);
        if ($dirProblem !== ''): ?><p class="banner" role="alert">Pull requests cannot be opened: the <?= e($dirLabel) ?> <?= e($dirProblem) ?>. <a href="project.php?id=<?= $projectId ?>">Open project settings</a>.</p><?php endif; endforeach; endif; ?>
    <?php if ($notice !== ''): ?><p class="notice" role="status"><?= e($notice) ?></p><?php endif; ?>
    <?php if ($project !== null && (string) $project['directory'] === '' && $editTicket === null): ?><p class="banner" role="alert">Set this project's directory before the agent can work. <a href="project.php?id=<?= $projectId ?>">Open project settings</a>.</p><?php endif; ?>
    <?php if ($editTicket !== null): ?>
    <div class="issue-view">
        <a class="back-link" href="<?= e($editBack) ?>">Back to board</a>
    <section class="editor" id="editor">
        <?php if ($editInput === null): ?>
            <h1><?= e((string) $editTicket['ticket_key']) ?> is in progress</h1>
            <p class="issue-summary"><?= e((string) $editTicket['summary']) ?></p>
            <p>It cannot be edited, reordered, or deleted until it finishes or needs help.</p>
            <?php if ($bugLink !== ''): ?><p><a class="button-link" href="<?= e($bugLink) ?>">Report a bug in this ticket</a></p><?php endif; ?>
        <?php else:
            $criteriaRows = $editInput['criteria'];
            $lastCriterion = $criteriaRows === [] ? null : $criteriaRows[count($criteriaRows) - 1];
            $criterionBlank = $lastCriterion === null || ($lastCriterion['id'] === '' && $lastCriterion['criterion'] === '' && $lastCriterion['verification'] === '' && $lastCriterion['threshold'] === '' && ($lastCriterion['covers'] ?? '') === '');
            if (!$criterionBlank || $criteriaRows === []) {
                $criteriaRows[] = ['id' => '', 'criterion' => '', 'verification' => '', 'threshold' => '', 'covers' => ''];
            }
            $metricRows = $editInput['metrics'];
            $lastMetric = $metricRows === [] ? null : $metricRows[count($metricRows) - 1];
            $metricBlank = $lastMetric === null || ($lastMetric['name'] === '' && $lastMetric['target'] === '' && $lastMetric['how'] === '');
            if (!$metricBlank || $metricRows === []) {
                $metricRows[] = ['name' => '', 'target' => '', 'how' => ''];
            }
            $depChoices = [];
            foreach ($allTickets as $candidate) {
                if ((string) $candidate['ticket_key'] === (string) $editTicket['ticket_key']) {
                    continue;
                }
                $depChoices[] = $candidate;
            }
            usort($depChoices, fn (array $a, array $b): int => strnatcasecmp((string) $a['ticket_key'], (string) $b['ticket_key']));
            $knownKeys = array_map(fn (array $candidate): string => (string) $candidate['ticket_key'], $depChoices);
            $missingDeps = array_values(array_filter(
                $editInput['depends_on'],
                fn (string $dep): bool => !in_array($dep, $knownKeys, true)
            ));
            $depGroups = [];
            foreach ($depChoices as $candidate) {
                $group = $candidate['epic'] !== '' ? (string) $candidate['epic'] : 'Other tickets';
                $depGroups[$group][] = $candidate;
            }
            $priorityNow = (string) $editInput['priority'];
            $priorities = ['must', 'should', 'could'];
            if ($priorityNow !== '' && !in_array($priorityNow, $priorities, true)) {
                $priorities[] = $priorityNow;
            }
            $detailsOpen = $isNew || ticket_spec($editTicket) !== null || ticket_form_has_details($editInput);
            $needed = [];
            $savedSpec = ticket_spec($editTicket);
            $savedContext = is_array($savedSpec) && is_array($savedSpec['context'] ?? null) ? $savedSpec['context'] : [];
            foreach (is_array($savedContext['needed_by'] ?? null) ? $savedContext['needed_by'] : [] as $entry) {
                if (is_array($entry) && isset($entry['id'])) {
                    $needed[] = (string) $entry['id'] . ((($entry['title'] ?? '') !== '') ? ' ' . $entry['title'] : '');
                }
            }
        ?>
            <h1><?= $isNew ? 'Add ticket' : 'Edit ' . e((string) $editTicket['ticket_key']) ?></h1>
            <?php if ($bugLink !== ''): ?><p><a class="button-link" href="<?= e($bugLink) ?>">Report a bug in this ticket</a></p><?php endif; ?>
            <form method="post" enctype="multipart/form-data" class="edit">
                <input type="hidden" name="csrf" value="<?= e($token) ?>">
                <input type="hidden" name="action" value="<?= $isNew ? 'create' : 'update' ?>">
                <?php if (!$isNew): ?><input type="hidden" name="key" value="<?= e((string) $editTicket['ticket_key']) ?>"><?php endif; ?>
                <?= epic_input($epicFilter) ?>
                <?= project_input($projectId) ?>
                <div class="editor-grid">
                    <label class="span-2" for="edit-summary">Title
                        <input id="edit-summary" name="summary" maxlength="250" required value="<?= e((string) $editInput['summary']) ?>">
                    </label>
                    <?php $bugNow = (string) ($editInput['bug_of'] ?? ''); ?>
                    <label class="span-2" for="edit-bug-of">Bug in ticket
                        <select id="edit-bug-of" name="bug_of">
                            <option value="">None, this is not a bug in another ticket</option>
                            <?php if ($bugNow !== '' && !in_array($bugNow, $knownKeys, true)): ?><option value="<?= e($bugNow) ?>" selected><?= e($bugNow) ?></option><?php endif; ?>
                            <?php foreach ($depChoices as $candidate): ?>
                                <option value="<?= e((string) $candidate['ticket_key']) ?>"<?= $bugNow === (string) $candidate['ticket_key'] ? ' selected' : '' ?>><?= e($candidate['ticket_key'] . ' ' . $candidate['summary']) ?></option>
                            <?php endforeach; ?>
                        </select>
                    </label>
                    <p class="hint span-2">The agent gets that ticket's agent log, pull requests and commits, so it can see what was changed and why.</p>
                    <div class="meta-4 span-2">
                        <label for="edit-epic">Epic
                            <?php if ($epics === []): ?>
                                <input id="edit-epic" name="epic" maxlength="20" value="<?= e((string) $editInput['epic']) ?>">
                            <?php else: ?>
                                <select id="edit-epic" name="epic">
                                    <option value="">None</option>
                                    <?php if ($editInput['epic'] !== '' && !isset($epics[$editInput['epic']])): ?>
                                        <option value="<?= e((string) $editInput['epic']) ?>" selected><?= e((string) $editInput['epic']) ?></option>
                                    <?php endif; ?>
                                    <?php foreach ($epics as $epicId => $epic): ?>
                                        <option value="<?= e((string) $epicId) ?>"<?= $editInput['epic'] === $epicId ? ' selected' : '' ?>><?= e($epicId . ' ' . $epic['name']) ?></option>
                                    <?php endforeach; ?>
                                </select>
                            <?php endif; ?>
                        </label>
                        <label for="edit-phase">Phase
                            <input id="edit-phase" name="phase" inputmode="numeric" maxlength="2" value="<?= e((string) $editInput['phase']) ?>">
                        </label>
                        <label for="edit-priority">Priority
                            <select id="edit-priority" name="priority">
                                <option value="">None</option>
                                <?php foreach ($priorities as $priority): ?>
                                    <option value="<?= e($priority) ?>"<?= $priorityNow === $priority ? ' selected' : '' ?>><?= e($priority) ?></option>
                                <?php endforeach; ?>
                            </select>
                        </label>
                        <label for="edit-estimate">Estimate, days
                            <input id="edit-estimate" name="estimate" inputmode="decimal" value="<?= e((string) $editInput['estimate']) ?>">
                        </label>
                        <label for="edit-max-minutes">Time limit, minutes
                            <input id="edit-max-minutes" name="max_minutes" inputmode="numeric" maxlength="4" placeholder="<?= e((string) ((int) env_value('WATCHDOG_MAX_MINUTES', '45') ?: 45)) ?>" value="<?= e((string) ($editInput['max_minutes'] ?? '')) ?>">
                        </label>
                    </div>
                    <label class="span-2" for="edit-description">Details
                        <textarea id="edit-description" name="description" rows="6" maxlength="8000"><?= e((string) $editInput['description']) ?></textarea>
                    </label>
                    <label for="edit-short">Short name
                        <input id="edit-short" name="short_name" maxlength="120" value="<?= e((string) $editInput['short_name']) ?>">
                    </label>
                    <label for="edit-goal">Goal
                        <textarea id="edit-goal" name="goal" rows="3" maxlength="8000"><?= e((string) $editInput['goal']) ?></textarea>
                    </label>
                    <label for="edit-why">Why it exists
                        <textarea id="edit-why" name="why" rows="3" maxlength="8000"><?= e((string) $editInput['why']) ?></textarea>
                    </label>
                    <label for="edit-provides">What it provides
                        <textarea id="edit-provides" name="provides" rows="3" maxlength="8000"><?= e((string) $editInput['provides']) ?></textarea>
                    </label>
                    <label class="span-2" for="edit-deps">Dependencies
                        <select id="edit-deps" name="depends_on[]" multiple size="<?= min(10, max(3, count($depChoices) + count($missingDeps))) ?>">
                            <?php if ($missingDeps !== []): ?>
                                <optgroup label="Not on the board">
                                    <?php foreach ($missingDeps as $missing): ?>
                                        <option value="<?= e($missing) ?>" selected><?= e($missing) ?></option>
                                    <?php endforeach; ?>
                                </optgroup>
                            <?php endif; ?>
                            <?php if ($epics === []): ?>
                                <?php foreach ($depChoices as $candidate): ?>
                                    <option value="<?= e((string) $candidate['ticket_key']) ?>"<?= in_array($candidate['ticket_key'], $editInput['depends_on'], true) ? ' selected' : '' ?>><?= e($candidate['ticket_key'] . ' ' . $candidate['summary']) ?></option>
                                <?php endforeach; ?>
                            <?php else: foreach ($depGroups as $group => $groupTickets): ?>
                                <optgroup label="<?= e($group . (isset($epics[$group]) ? ' ' . $epics[$group]['name'] : '')) ?>">
                                    <?php foreach ($groupTickets as $candidate): ?>
                                        <option value="<?= e((string) $candidate['ticket_key']) ?>"<?= in_array($candidate['ticket_key'], $editInput['depends_on'], true) ? ' selected' : '' ?>><?= e($candidate['ticket_key'] . ' ' . $candidate['summary']) ?></option>
                                    <?php endforeach; ?>
                                </optgroup>
                            <?php endforeach; endif; ?>
                        </select>
                    </label>
                </div>
                <p class="hint">The ticket runs only after every dependency is done. Ones already listed keep their order; a new one is added at the end. Hold Command or Ctrl to select more than one.<?= $editInput['depends_on'] !== [] ? ' Order now: ' . e(implode(', ', $editInput['depends_on'])) . '.' : '' ?></p>
                <?php if ($needed !== []): ?><p class="hint">Needed by <?= e(implode('; ', $needed)) ?>. Change that on those tickets.</p><?php endif; ?>
                <?php
                    $reqIdsNow = array_values(array_filter(preg_split('/[\s,]+/', strtoupper((string) $editInput['requirements'])) ?: [], fn (string $r): bool => $r !== ''));
                ?>
                <label for="edit-requirements">Requirements this ticket delivers, one id per line
                    <textarea id="edit-requirements" name="requirements" rows="3" spellcheck="false" placeholder="FR-REG-04"><?= e((string) $editInput['requirements']) ?></textarea>
                </label>
                <?php if ($reqIdsNow !== []): ?>
                <ul class="req-preview">
                    <?php foreach ($reqIdsNow as $rid): ?>
                    <li><strong><?= e($rid) ?></strong> <?= isset($requirementText[$rid]) ? e($requirementText[$rid]) : '<span class="hint">not in the requirements list</span>' ?></li>
                    <?php endforeach; ?>
                </ul>
                <?php endif; ?>
                <p class="hint"><?php if ($requirementText !== []): ?>Use ids from the <a href="requirements.php?project=<?= $projectId ?>" target="_blank" rel="noopener">requirements list</a>. Each acceptance criterion below says which of them it proves, and the pull request must name them all.<?php else: ?>This project has no requirements list yet; it comes with the work items file. You can still type ids like FR-REG-04.<?php endif; ?></p>
                <details class="editor-more"<?= $detailsOpen ? ' open' : '' ?>>
                    <summary>Scope, acceptance criteria, decisions, and definition of done</summary>
                    <div class="editor-grid">
                        <label for="edit-terms">Terms, one per line
                            <textarea id="edit-terms" name="terms" rows="3"><?= e((string) $editInput['terms']) ?></textarea>
                        </label>
                        <label for="edit-tools">Tools this item registers, one per line
                            <textarea id="edit-tools" name="tools" rows="3"><?= e((string) $editInput['tools']) ?></textarea>
                        </label>
                        <label for="edit-in">In scope, one per line
                            <textarea id="edit-in" name="scope_in" rows="5"><?= e((string) $editInput['scope_in']) ?></textarea>
                        </label>
                        <label for="edit-out">Out of scope, one per line
                            <textarea id="edit-out" name="scope_out" rows="5"><?= e((string) $editInput['scope_out']) ?></textarea>
                        </label>
                        <label for="edit-deliver">Deliverables, one per line
                            <textarea id="edit-deliver" name="deliverables" rows="4"><?= e((string) $editInput['deliverables']) ?></textarea>
                        </label>
                        <label for="edit-entities">Persisted entities, one per line
                            <textarea id="edit-entities" name="entities" rows="4"><?= e((string) $editInput['entities']) ?></textarea>
                        </label>
                        <label for="edit-decisions">Decisions already made, one per line
                            <textarea id="edit-decisions" name="decisions" rows="4"><?= e((string) $editInput['decisions']) ?></textarea>
                        </label>
                        <label for="edit-looks">What done looks like, one per line
                            <textarea id="edit-looks" name="looks" rows="4"><?= e((string) $editInput['looks']) ?></textarea>
                        </label>
                        <label for="edit-checks">Human checks, one per line
                            <textarea id="edit-checks" name="checks" rows="4"><?= e((string) $editInput['checks']) ?></textarea>
                        </label>
                        <label for="edit-dod">Definition of done, one per line
                            <textarea id="edit-dod" name="dod" rows="4"><?= e((string) $editInput['dod']) ?></textarea>
                        </label>
                    </div>
                    <fieldset>
                        <legend>Acceptance criteria</legend>
                        <p class="hint">Leave a row blank to remove it. The empty row at the end adds another.</p>
                        <?php foreach ($criteriaRows as $i => $ac): ?>
                            <div class="ac">
                                <label for="ac-id-<?= $i ?>">Id
                                    <input id="ac-id-<?= $i ?>" name="ac_id[]" maxlength="20" value="<?= e($ac['id']) ?>" placeholder="AC-1">
                                </label>
                                <label for="ac-text-<?= $i ?>">Criterion
                                    <textarea id="ac-text-<?= $i ?>" name="ac_criterion[]" rows="3" maxlength="8000"><?= e($ac['criterion']) ?></textarea>
                                </label>
                                <label for="ac-verify-<?= $i ?>">Verification
                                    <input id="ac-verify-<?= $i ?>" name="ac_verification[]" maxlength="8000" value="<?= e($ac['verification']) ?>">
                                </label>
                                <label for="ac-threshold-<?= $i ?>">Threshold
                                    <input id="ac-threshold-<?= $i ?>" name="ac_threshold[]" maxlength="8000" value="<?= e($ac['threshold']) ?>">
                                </label>
                                <label for="ac-covers-<?= $i ?>">Proves requirements
                                    <input id="ac-covers-<?= $i ?>" name="ac_covers[]" maxlength="2000" value="<?= e($ac['covers'] ?? '') ?>" placeholder="FR-REG-04, NFR-SEC-01">
                                </label>
                            </div>
                        <?php endforeach; ?>
                    </fieldset>
                    <fieldset>
                        <legend>Metrics</legend>
                        <?php foreach ($metricRows as $i => $metric): ?>
                            <div class="metric">
                                <label for="metric-name-<?= $i ?>">Name
                                    <input id="metric-name-<?= $i ?>" name="metric_name[]" maxlength="200" value="<?= e($metric['name']) ?>">
                                </label>
                                <label for="metric-target-<?= $i ?>">Target
                                    <input id="metric-target-<?= $i ?>" name="metric_target[]" maxlength="8000" value="<?= e($metric['target']) ?>">
                                </label>
                                <label for="metric-how-<?= $i ?>">How it is measured
                                    <input id="metric-how-<?= $i ?>" name="metric_how[]" maxlength="8000" value="<?= e($metric['how']) ?>">
                                </label>
                            </div>
                        <?php endforeach; ?>
                    </fieldset>
                </details>
                <label for="edit-files">Add files</label>
                <input id="edit-files" type="file" name="files[]" multiple>
                <p class="hint"><?= $isNew ? 'The ticket goes to To do and runs once its dependencies are done. Everything here is what the agent reads.' : 'Files already on the card can be removed there. Saving changes what the agent reads the next time this ticket runs. Importing the work items file again replaces a to-do or blocked work item.' ?></p>
                <div class="editor-actions">
                    <button type="submit"><?= $isNew ? 'Add ticket' : 'Save' ?></button>
                    <a href="<?= e($editBack) ?>">Cancel</a>
                </div>
            </form>
            <?php if (!$isNew): ?>
            <form method="post" class="delete">
                <input type="hidden" name="csrf" value="<?= e($token) ?>">
                <input type="hidden" name="action" value="delete">
                <input type="hidden" name="key" value="<?= e((string) $editTicket['ticket_key']) ?>">
                <?= epic_input($epicFilter) ?>
                <?= project_input($projectId) ?>
                <label class="check"><input type="checkbox" name="confirm" value="yes" required> Delete <?= e((string) $editTicket['ticket_key']) ?></label>
                <button type="submit" class="danger">Delete ticket</button>
            </form>
            <?php endif; ?>
        <?php endif; ?>
    </section>
    </div>
    <?php else: ?>
    <?php if ($project === null): ?>
    <div class="empty-state">
        <h1>Create a project</h1>
        <p class="lede">Each project has its own directory, board, skills, and knowledge hub. The agent reads that project's skills and knowledge, and works in that directory.</p>
        <a class="button-link" href="project.php">Create project</a>
    </div>
    <?php else: ?>
    <?php if ($epicFilter !== '' && isset($epics[$epicFilter])):
        $epic = $epics[$epicFilter];
        $progress = $epicProgress[$epicFilter] ?? ['total' => 0, 'done' => 0];
    ?>
    <header class="epic-banner">
        <p class="epic-kicker"><a href="<?= e(board_href($projectId)) ?>">Board</a></p>
        <div class="epic-title">
            <span class="epic-link" data-hue="<?= chrome_hue($epicFilter) ?>"><?= e($epicFilter) ?></span>
            <h1><?= e((string) $epic['name']) ?></h1>
        </div>
        <?php if ((string) $epic['description'] !== ''): ?><p class="lede"><?= e((string) $epic['description']) ?></p><?php endif; ?>
        <p class="epic-progress"><?= (int) ($progress['done'] ?? 0) ?> of <?= (int) ($progress['total'] ?? 0) ?> done</p>
    </header>
    <?php else: ?>
    <h1 class="visually-hidden"><?= e((string) $project['name']) ?> board</h1>
    <?php endif; ?>
    <?php if ($allTickets === []): ?><p class="lede">No tickets yet. Use the plus button to add one, or import a work items file.</p><?php endif; ?>
    <div class="board<?= $epicFilter !== '' ? ' has-epic' : '' ?>">
    <?php foreach (ticket_columns() as $column => $label): $cards = order_column($columns[$column] ?? [], $column); ?>
        <section class="column column-<?= e($column) ?>" aria-label="<?= e($label) ?>">
            <h2><span class="status-dot" aria-hidden="true"></span><?= e($label) ?> <span class="count"><?= count($cards) ?></span></h2>
            <?php if ($column === 'todo'): ?><p class="hint"><?php if ($epicFilter === ''): ?>Runs in this order once dependencies are done. Review feedback stays first.<?php else: ?>Reorder this column on the <a href="<?= e(board_href($projectId)) ?>">board</a>.<?php endif; ?></p><?php endif; ?>
            <?php if ($cards === []): ?><p class="empty">Nothing here.</p><?php endif; ?>
            <?php foreach ($cards as $index => $ticket):
                $ticketFiles = $filesByTicket[$ticket['ticket_key']] ?? [];
                $boosted = (int) ($ticket['claim_boost'] ?? 0) > 0;
                $prev = $cards[$index - 1] ?? null;
                $next = $cards[$index + 1] ?? null;
                $upOff = $prev === null || ($column === 'todo' && !$boosted && (int) ($prev['claim_boost'] ?? 0) > 0);
                $downOff = $next === null || ($column === 'todo' && $boosted && (int) ($next['claim_boost'] ?? 0) === 0);
            ?>
            <?php
                $spec = ticket_spec($ticket);
                $ctx = is_array($spec['context'] ?? null) ? $spec['context'] : [];
                $commentHtml = pr_comments_html((string) ($ticket['pr_comments'] ?? ''));
                $issueHref = edit_href((string) $ticket['ticket_key'], $epicFilter, $projectId);
                $blockers = $ticket['status'] === 'todo' ? dependency_blockers($ticket, $statusByKey) : [];
                $priority = (string) $ticket['priority'];
                $hasMore = $ticket['description'] !== '' || $spec !== null || $ticketFiles !== [] || $commentHtml !== '' || $ticket['evidence'] !== '';
                $moreLabel = 'Details';
                if ($commentHtml !== '' && $ticket['evidence'] !== '') {
                    $moreLabel = 'Details, comments, and test output';
                } elseif ($commentHtml !== '') {
                    $moreLabel = 'Details and comments';
                } elseif ($ticket['evidence'] !== '') {
                    $moreLabel = 'Details and test output';
                }
            ?>
            <article class="card" id="card-<?= e($ticket['ticket_key']) ?>">
                <?php if ($ticket['status'] === 'todo' && $boosted): ?>
                    <span class="chip chip-priority" title="Review comments sent this ticket to the front of the queue">Review first</span>
                <?php endif; ?>
                <?php if ($ticket['status'] === 'in_progress'): ?>
                    <span class="summary"><?= e((string) $ticket['summary']) ?></span>
                <?php else: ?>
                    <a class="summary" href="<?= e($issueHref) ?>"><?= e((string) $ticket['summary']) ?></a>
                <?php endif; ?>
                <?php if ($ticket['epic'] !== '' || $ticket['phase'] !== null || $priority !== '' || $ticket['estimate_days'] !== null): ?>
                <div class="card-meta">
                    <?php if ($ticket['epic'] !== ''):
                        $epicName = (string) ($epics[$ticket['epic']]['name'] ?? $ticket['epic']);
                        $epicTitle = (string) $ticket['epic'];
                        if (isset($epics[$ticket['epic']]['description']) && (string) $epics[$ticket['epic']]['description'] !== '') {
                            $epicTitle .= ' — ' . $epics[$ticket['epic']]['description'];
                        }
                    ?>
                    <a class="epic-link" data-hue="<?= chrome_hue((string) $ticket['epic']) ?>" href="<?= e(epic_href($projectId, (string) $ticket['epic'])) ?>" title="<?= e($epicTitle) ?>"><?= e($epicName) ?></a>
                    <?php endif; ?>
                    <?php if ($ticket['phase'] !== null): ?><span class="chip">Phase <?= (int) $ticket['phase'] ?></span><?php endif; ?>
                    <?php if ($priority !== ''): ?><span class="chip<?= in_array($priority, ['must', 'should', 'could'], true) ? ' chip-' . e($priority) : '' ?>"><?= e($priority) ?></span><?php endif; ?>
                    <?php if ($ticket['estimate_days'] !== null): ?><span class="chip"><?= e(estimate_input($ticket['estimate_days'])) ?>d</span><?php endif; ?>
                </div>
                <?php endif; ?>
                <?php if ($blockers !== []): ?>
                    <p class="waiting">Waiting on <?php
                        $bits = [];
                        foreach ($blockers as $depKey => $depStatus) {
                            $bits[] = '<a href="' . e(card_href($projectId, (string) $depKey)) . '">' . e((string) $depKey) . '</a> (' . e(str_replace('_', ' ', (string) $depStatus)) . ')';
                        }
                        echo implode(', ', $bits);
                    ?></p>
                <?php elseif (ticket_dependencies($ticket) !== []): ?>
                    <p class="deps">Depends on <?php
                        $bits = [];
                        foreach (ticket_dependencies($ticket) as $depKey) {
                            $bits[] = '<a href="' . e(card_href($projectId, (string) $depKey)) . '">' . e((string) $depKey) . '</a>';
                        }
                        echo implode(', ', $bits);
                    ?></p>
                <?php endif; ?>
                <?php if ($ticket['help_note'] !== ''): ?>
                    <p class="note"><?= linkify_note($ticket['help_note']) ?></p>
                <?php endif; ?>
                <?php if ($ticket['status'] === 'in_progress'): ?>
                    <div class="requeue">
                        <button type="button" class="danger" data-stop-key="<?= e($ticket['ticket_key']) ?>">Stop and return to to do</button>
                    </div>
                <?php endif; ?>
                <?php if ($ticket['status'] === 'need_help'): ?>
                    <form method="post" class="requeue">
                        <input type="hidden" name="csrf" value="<?= e($token) ?>">
                        <input type="hidden" name="action" value="requeue">
                        <input type="hidden" name="key" value="<?= e($ticket['ticket_key']) ?>">
                        <?= epic_input($epicFilter) ?>
                        <?= project_input($projectId) ?>
                        <textarea name="answer" rows="2" placeholder="Answer for the agent (optional)" aria-label="Answer for the agent"></textarea>
                        <button type="submit">Move to to do</button>
                    </form>
                <?php endif; ?>
                <div class="card-foot">
                    <span class="key"><?php if ($ticket['status'] === 'in_progress'): ?><?= e($ticket['ticket_key']) ?><?php else: ?><a href="<?= e($issueHref) ?>"><?= e($ticket['ticket_key']) ?></a><?php endif; ?></span>
                    <span class="card-foot-end">
                        <?php
                            $chatLog = ticket_agent_file((string) $ticket['ticket_key'], 'log');
                            if (is_file($chatLog) && (int) filesize($chatLog) > 0):
                        ?>
                            <a class="chat-link" href="chat.php?key=<?= rawurlencode((string) $ticket['ticket_key']) ?>">Chat</a>
                        <?php endif; ?>
                        <?php if ($ticket['pr_urls'] !== ''): ?><?= pr_chips($ticket['pr_urls']) ?><?php endif; ?>
                        <time class="meta" datetime="<?= e($ticket['updated_at']) ?>"><?= e(substr((string) $ticket['updated_at'], 0, 10)) ?></time>
                    </span>
                </div>
                <?php if ($ticket['status'] !== 'in_progress' && $epicFilter === ''): ?>
                <div class="card-actions">
                    <form method="post" class="move">
                        <input type="hidden" name="csrf" value="<?= e($token) ?>">
                        <input type="hidden" name="action" value="move">
                        <input type="hidden" name="key" value="<?= e($ticket['ticket_key']) ?>">
                        <?= epic_input($epicFilter) ?>
                        <?= project_input($projectId) ?>
                        <button type="submit" name="direction" value="up" class="text"<?= $upOff ? ' disabled' : '' ?>>Up</button>
                        <button type="submit" name="direction" value="down" class="text"<?= $downOff ? ' disabled' : '' ?>>Down</button>
                    </form>
                    <form method="post" class="move">
                        <input type="hidden" name="csrf" value="<?= e($token) ?>">
                        <input type="hidden" name="action" value="move">
                        <input type="hidden" name="direction" value="place">
                        <input type="hidden" name="key" value="<?= e($ticket['ticket_key']) ?>">
                        <?= epic_input($epicFilter) ?>
                        <?= project_input($projectId) ?>
                        <label class="visually-hidden" for="pos-<?= e($ticket['ticket_key']) ?>">Position of <?= e($ticket['ticket_key']) ?></label>
                        <input id="pos-<?= e($ticket['ticket_key']) ?>" name="position" type="number" min="1" max="<?= count($cards) ?>" value="<?= $index + 1 ?>">
                        <button type="submit" class="text">Move</button>
                    </form>
                </div>
                <?php endif; ?>
                <?php if ($hasMore): ?><details class="card-more"><summary><?= e($moreLabel) ?></summary>
                        <?php if (is_array($spec) && is_string($spec['goal'] ?? null) && $spec['goal'] !== ''): ?><p class="why"><strong>Goal:</strong> <?= e($spec['goal']) ?></p><?php endif; ?>
                        <?php if (($ctx['why'] ?? '') !== ''): ?><p class="why"><strong>Why:</strong> <?= e((string) $ctx['why']) ?></p><?php endif; ?>
                        <?php if ($spec !== null && $ctx !== []): ?>
                        <details class="spec">
                            <summary>Where it fits</summary>
                            <?php if (($ctx['provides'] ?? '') !== ''): ?><p><strong>Provides:</strong> <?= e((string) $ctx['provides']) ?></p><?php endif; ?>
                            <?php if (!empty($ctx['builds_on'])): ?>
                                <p class="dod-label">Builds on</p>
                                <ul><?php foreach ($ctx['builds_on'] as $b): ?><li><a href="<?= e(card_href($projectId, (string) ($b['id'] ?? ''))) ?>"><?= e((string) ($b['id'] ?? '')) ?></a> <?= e((string) ($b['title'] ?? '')) ?> <span class="status-<?= e($statusByKey[(string) ($b['id'] ?? '')] ?? 'missing') ?>">(<?= e(str_replace('_', ' ', $statusByKey[(string) ($b['id'] ?? '')] ?? 'missing')) ?>)</span></li><?php endforeach; ?></ul>
                            <?php endif; ?>
                            <?php if (!empty($ctx['needed_by'])): ?>
                                <p class="dod-label">Needed by</p>
                                <ul><?php foreach ($ctx['needed_by'] as $u): ?><li><a href="<?= e(card_href($projectId, (string) ($u['id'] ?? ''))) ?>"><?= e((string) ($u['id'] ?? '')) ?></a> <?= e((string) ($u['title'] ?? '')) ?></li><?php endforeach; ?></ul>
                            <?php endif; ?>
                            <?php if (!empty($ctx['terms'])): ?>
                                <p class="dod-label">Terms</p>
                                <ul class="terms"><?php foreach ($ctx['terms'] as $term): ?><li title="<?= e($glossaryByTerm[(string) $term] ?? '') ?>"><?= e((string) $term) ?></li><?php endforeach; ?></ul>
                            <?php endif; ?>
                        </details>
                        <?php endif; ?>
                        <?php $cardReqs = is_array($spec) ? item_requirement_ids($spec) : []; if ($cardReqs !== []): ?>
                        <details class="spec">
                            <summary>Requirements (<?= count($cardReqs) ?>)</summary>
                            <ul>
                            <?php foreach ($cardReqs as $rid):
                                $provedBy = [];
                                foreach (($spec['acceptance_criteria'] ?? []) as $ac) {
                                    if (is_array($ac) && in_array($rid, criterion_covers($ac), true)) {
                                        $provedBy[] = (string) $ac['id'];
                                    }
                                }
                            ?>
                                <li><a href="requirements.php?project=<?= $projectId ?>#req-<?= e($rid) ?>"><strong><?= e($rid) ?></strong></a> <?= e($requirementText[$rid] ?? '') ?><br><?php if ($provedBy === []): ?><span class="req-gap">No criterion proves it</span><?php else: ?><span class="verify">Proved by <?= e(implode(', ', $provedBy)) ?></span><?php endif; ?></li>
                            <?php endforeach; ?>
                            </ul>
                        </details>
                        <?php endif; ?>
                        <?php if (is_array($spec)): foreach (['decisions' => 'Decisions already made', 'done_looks_like' => 'What done looks like', 'human_checks' => 'Human checks'] as $field => $fieldLabel): if (!empty($spec[$field]) && is_array($spec[$field])): ?>
                        <details class="spec">
                            <summary><?= e($fieldLabel) ?> (<?= count($spec[$field]) ?>)</summary>
                            <ul><?php foreach ($spec[$field] as $line): ?><li><?= e((string) $line) ?></li><?php endforeach; ?></ul>
                        </details>
                        <?php endif; endforeach; endif; ?>
                        <?php if (is_array($spec) && ((($spec['acceptance_criteria'] ?? []) !== []) || !empty($spec['definition_of_done']))): ?>
                        <details class="spec">
                            <summary>Acceptance criteria (<?= count($spec['acceptance_criteria'] ?? []) ?>)</summary>
                            <ul>
                            <?php foreach (($spec['acceptance_criteria'] ?? []) as $ac): ?>
                                <li><strong><?= e((string) $ac['id']) ?></strong><?php $acCovers = criterion_covers($ac); if ($acCovers !== []): ?> <span class="verify">proves <?= e(implode(', ', $acCovers)) ?></span><?php endif; ?> <?= e((string) $ac['criterion']) ?><br><span class="threshold">Threshold: <?= e((string) $ac['threshold']) ?></span> <span class="verify">· <?= e((string) $ac['verification']) ?></span></li>
                            <?php endforeach; ?>
                            </ul>
                            <?php if (!empty($spec['definition_of_done'])): ?>
                                <p class="dod-label">Definition of done</p>
                                <ul><?php foreach ($spec['definition_of_done'] as $d): ?><li><?= e((string) $d) ?></li><?php endforeach; ?></ul>
                            <?php endif; ?>
                        </details>
                        <?php endif; ?>
                    <?php if ($ticket['description'] !== ''): ?>
                        <p class="desc"><?= e($ticket['description']) ?></p>
                    <?php endif; ?>
                <?php if ($ticketFiles !== []): ?>
                    <ul class="files">
                    <?php foreach ($ticketFiles as $file): ?>
                        <li>
                            <?php if (attachment_is_image((string) $file['mime'])): ?>
                                <img src="file.php?id=<?= (int) $file['id'] ?>" alt="<?= e((string) $file['filename']) ?>">
                            <?php endif; ?>
                            <div class="file-row">
                                <a href="file.php?id=<?= (int) $file['id'] ?>"><?= e((string) $file['filename']) ?></a>
                                <?php if ($ticket['status'] !== 'in_progress'): ?>
                                    <form method="post">
                                        <input type="hidden" name="csrf" value="<?= e($token) ?>">
                                        <input type="hidden" name="action" value="remove-file">
                                        <input type="hidden" name="id" value="<?= (int) $file['id'] ?>">
                                        <?= epic_input($epicFilter) ?>
                <?= project_input($projectId) ?>
                                        <button type="submit" class="text">Remove</button>
                                    </form>
                                <?php endif; ?>
                            </div>
                        </li>
                    <?php endforeach; ?>
                    </ul>
                <?php endif; ?>
                <?php if ($commentHtml !== ''): ?>
                    <?= $commentHtml ?>
                <?php endif; ?>
                <?php if ($ticket['evidence'] !== ''): ?>
                    <p class="evidence-label">Captured test output</p>
                    <pre class="evidence"><?= e($ticket['evidence']) ?></pre>
                <?php endif; ?>
                </details><?php endif; ?>
            </article>
            <?php endforeach; ?>
        </section>
    <?php endforeach; ?>
    </div>
    <?php endif; ?>
    <?php endif; ?>
    <?php chrome_end(); ?>
    <?php if ($project !== null): ?>
    <dialog id="import-dialog" class="modal" aria-labelledby="import-title">
        <form method="post" action="index.php" class="modal-form" enctype="multipart/form-data">
            <div class="modal-head">
                <h2 id="import-title">Import tickets</h2>
                <button type="button" class="icon" data-close-dialog aria-label="Close">×</button>
            </div>
            <div class="modal-body">
                <?php if ($openDialog === 'import-dialog' && $dialogError !== ''): ?><p class="error" role="alert"><?= e($dialogError) ?></p><?php endif; ?>
                <input type="hidden" name="csrf" value="<?= e($token) ?>">
                <?= project_input($projectId) ?>
                <input type="hidden" name="action" value="import">
                <label for="work_items">Work items file
                    <input id="work_items" type="file" name="work_items" accept="application/json,.json" required>
                </label>
                <p class="hint">Re-importing is safe. New items become to do. To do and blocked items take the new text. In progress, in review, and done items stay as they are. A position you set on the board is kept. The full picture is on the <a href="map.php?project=<?= $projectId ?>">map</a>.</p>
                <div class="modal-actions">
                    <button type="button" class="ghost" data-close-dialog>Cancel</button>
                    <button type="submit">Import</button>
                </div>
            </div>
        </form>
    </dialog>
    <?php endif; ?>
    <dialog id="stop-dialog" class="modal" aria-labelledby="stop-title">
        <form method="post" action="index.php" class="modal-form">
            <div class="modal-head">
                <h2 id="stop-title">Stop this ticket?</h2>
                <button type="button" class="icon" data-close-dialog aria-label="Close">×</button>
            </div>
            <div class="modal-body">
                <p>The agent stops now and <strong data-stop-name></strong> goes back to to do. The conversation is kept. If this project is still running, the ticket can be picked up again.</p>
                <input type="hidden" name="csrf" value="<?= e($token) ?>">
                <input type="hidden" name="action" value="stop-ticket">
                <input type="hidden" name="key" value="">
                <?= epic_input($epicFilter) ?>
                <?= project_input($projectId) ?>
                <div class="modal-actions">
                    <button type="button" class="ghost" data-close-dialog data-autofocus>Cancel</button>
                    <button type="submit" class="danger">Stop and return to to do</button>
                </div>
            </div>
        </form>
    </dialog>
    <script src="board.js"></script>
<?php endif; ?>
</body>
</html>
