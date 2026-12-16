<?php

declare(strict_types=1);

// Requirements: the project's requirement catalogue, the tickets that deliver each requirement, the
// acceptance criteria that prove it, and how far along it is. Login required.
// Requirements can be added, edited and deleted here, and ticked requirements can be sent to the local
// agent, which drafts tickets (or links to existing ones) for a person to accept. The runner starts the
// agent; this page only queues the request.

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
    echo '<!DOCTYPE html><html lang="en"><meta charset="utf-8"><title>Requirements</title><p>This app is not configured.</p></html>';
    exit;
}
if (!(isset($_SESSION['user']) && same($username, (string) $_SESSION['user']))) {
    header('Location: index.php', true, 302);
    exit;
}
try {
    reconcile_runner($db);
} catch (RuntimeException) {
    // The board shows a start failure. This page still lists the catalogue.
}

$project = current_project($db);
$projectId = $project === null ? 0 : (int) $project['id'];

function req_redirect(int $projectId, string $fragment = ''): void
{
    $target = 'requirements.php' . ($projectId > 0 ? '?project=' . $projectId : '');
    if ($fragment !== '' && preg_match('/\A[A-Za-z0-9_-]+\z/', $fragment) === 1) {
        $target .= '#' . $fragment;
    }
    header('Location: ' . $target, true, 303);
    exit;
}

if (($_SERVER['REQUEST_METHOD'] ?? 'GET') === 'POST') {
    $fragment = '';
    if (!csrf_ok()) {
        $_SESSION['req_error'] = 'The form expired. Try again.';
        req_redirect($projectId);
    }
    $action = (string) ($_POST['action'] ?? '');
    $rid = strtoupper(trim((string) ($_POST['rid'] ?? '')));
    $draftId = (int) ($_POST['draft'] ?? 0);
    try {
        switch ($action) {
            case 'add_requirement':
                $new = add_requirement($db, $projectId, $_POST);
                $_SESSION['req_notice'] = 'Added ' . $new . '.';
                $fragment = 'req-' . $new;
                break;
            case 'update_requirement':
                update_requirement($db, $projectId, $rid, $_POST);
                $_SESSION['req_notice'] = 'Saved ' . $rid . '.';
                $fragment = 'req-' . $rid;
                break;
            case 'delete_requirement':
                delete_requirement($db, $projectId, $rid);
                $_SESSION['req_notice'] = 'Deleted ' . $rid . '.';
                break;
            case 'queue_draft':
                $queued = queue_draft($db, $projectId, $_POST['ids'] ?? [], (string) ($_POST['note'] ?? ''));
                $_SESSION['req_notice'] = 'Draft ' . $queued . ' is queued. The runner starts the agent on its next check.';
                $fragment = 'draft-' . $queued;
                break;
            case 'accept_draft':
                $created = accept_draft($db, $draftId, $projectId);
                $_SESSION['req_notice'] = 'Draft ' . $draftId . ' accepted.' . ($created === [] ? '' : ' Added ' . implode(', ', $created) . ' to the board as to do.');
                $fragment = 'draft-' . $draftId;
                break;
            case 'discard_draft':
                discard_draft($db, $draftId, $projectId);
                $_SESSION['req_notice'] = 'Draft ' . $draftId . ' discarded.';
                break;
            case 'retry_draft':
                retry_draft($db, $draftId, $projectId);
                $_SESSION['req_notice'] = 'Draft ' . $draftId . ' is queued again.';
                $fragment = 'draft-' . $draftId;
                break;
            default:
                $_SESSION['req_error'] = 'Unknown action.';
        }
    } catch (InvalidArgumentException $e) {
        $_SESSION['req_error'] = $e->getMessage();
        $_SESSION['req_form'] = ['action' => $action, 'post' => array_intersect_key($_POST, array_flip(['id', 'area', 'kind', 'priority', 'text', 'source', 'note', 'rid']))];
    } catch (Throwable) {
        $_SESSION['req_error'] = 'That did not work. Nothing was changed.';
    }
    req_redirect($projectId, $fragment);
}

$notice = is_string($_SESSION['req_notice'] ?? null) ? $_SESSION['req_notice'] : '';
$error = is_string($_SESSION['req_error'] ?? null) ? $_SESSION['req_error'] : '';
$retained = is_array($_SESSION['req_form'] ?? null) ? $_SESSION['req_form'] : [];
unset($_SESSION['req_notice'], $_SESSION['req_error'], $_SESSION['req_form']);
$addPost = ($retained['action'] ?? '') === 'add_requirement' ? (array) $retained['post'] : [];
$draftNote = ($retained['action'] ?? '') === 'queue_draft' ? (string) ($retained['post']['note'] ?? '') : '';

$catalogue = requirement_catalogue($db, $projectId);
$stmt = $db->prepare('SELECT ticket_key, status, spec FROM tickets WHERE project_id = :project');
$stmt->execute(['project' => $projectId]);
$coverage = requirement_coverage($catalogue, $stmt->fetchAll(PDO::FETCH_ASSOC));
$drafts = $projectId > 0 ? list_drafts($db, $projectId) : [];
$inDraft = array_fill_keys(open_draft_requirement_ids($db, $projectId), true);
$runnerOn = $project !== null && project_runner_on($project) && runner_alive(runner_pid_path());
$hasDirectory = $project !== null && trim((string) $project['directory']) !== '';

$states = [
    'none' => 'No ticket',
    'todo' => 'Not started',
    'in_progress' => 'In progress',
    'in_review' => 'In review',
    'done' => 'Done',
];
$counts = array_fill_keys(array_keys($states), 0);
$unproved = 0;
foreach ($coverage as $rid => $row) {
    $counts[$row['state']]++;
    $isUnproved = $row['tickets'] !== [] && array_merge(...array_column($row['tickets'], 'criteria')) === [];
    $coverage[$rid]['unproved'] = $isUnproved;
    $unproved += $isUnproved ? 1 : 0;
}
$filter = (string) ($_GET['state'] ?? '');
$kindFilter = (string) ($_GET['kind'] ?? '');
$kinds = [];
foreach ($coverage as $row) {
    $kind = (string) ($row['requirement']['kind'] ?? '');
    if ($kind !== '') {
        $kinds[$kind] = true;
    }
}
$shown = array_filter($coverage, function (array $row) use ($filter, $kindFilter): bool {
    if ($kindFilter !== '' && ($row['requirement']['kind'] ?? '') !== $kindFilter) {
        return false;
    }
    if ($filter === 'unproved') {
        return $row['unproved'];
    }
    return $filter === '' || $row['state'] === $filter;
});

function req_href(int $projectId, string $state, string $kind): string
{
    $q = ['project' => $projectId];
    if ($state !== '') {
        $q['state'] = $state;
    }
    if ($kind !== '') {
        $q['kind'] = $kind;
    }
    return 'requirements.php?' . http_build_query($q);
}

function kind_label(string $kind): string
{
    return requirement_kinds()[$kind] ?? ucfirst($kind);
}

/** @param array<string, string> $options */
function select_options(array $options, string $selected, string $blank = ''): string
{
    $html = $blank === '' ? '' : '<option value="">' . e($blank) . '</option>';
    if ($selected !== '' && !isset($options[$selected])) {
        $options = [$selected => ucfirst($selected)] + $options;
    }
    foreach ($options as $value => $label) {
        $html .= '<option value="' . e($value) . '"' . ($value === $selected ? ' selected' : '') . '>' . e($label) . '</option>';
    }
    return $html;
}

$draftStates = [
    'queued' => 'Queued',
    'running' => 'Agent working',
    'ready' => 'Ready for review',
    'failed' => 'Failed',
    'accepted' => 'Accepted',
    'discarded' => 'Discarded',
];

$projects = list_projects($db);
$token = csrf_token();
$board = $projectId > 0 ? 'index.php?project=' . $projectId : 'index.php';
?>
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta name="robots" content="noindex">
    <title>Requirements · Ticket runner</title>
    <link rel="stylesheet" href="style.css">
</head>
<body class="app">
<?php chrome_begin($projects, $project, 'requirements', $token); ?>
<main class="requirements">
    <h1>Requirements</h1>
    <?php if ($notice !== ''): ?><p class="notice" role="status"><?= e($notice) ?></p><?php endif; ?>
    <?php if ($error !== ''): ?><p class="error" role="alert"><?= e($error) ?></p><?php endif; ?>

<?php if ($projectId < 1): ?>
    <p class="lede">Create or choose a project first. Requirements belong to a project.</p>
<?php else: ?>
    <p class="lede">Every requirement of the project, the tickets that deliver it and the acceptance criteria that prove it. A requirement is done when every ticket that delivers it is done. Tick requirements and ask the agent to draft tickets for them; you accept or discard what it proposes.</p>

    <details class="req-add"<?= $addPost !== [] || $catalogue === [] ? ' open' : '' ?>>
        <summary>Add a requirement</summary>
        <form method="post" class="req-form">
            <input type="hidden" name="csrf" value="<?= e($token) ?>">
            <input type="hidden" name="action" value="add_requirement">
            <label>Type
                <select name="kind" required><?= select_options(requirement_kinds(), (string) ($addPost['kind'] ?? 'functional')) ?></select>
            </label>
            <label>Priority
                <select name="priority"><?= select_options(requirement_priorities(), (string) ($addPost['priority'] ?? ''), 'None') ?></select>
            </label>
            <label>Area <span class="hint">optional, like RSK</span>
                <input name="area" maxlength="10" value="<?= e((string) ($addPost['area'] ?? '')) ?>" placeholder="RSK">
            </label>
            <label>Id <span class="hint">empty = next free, like FR-RSK-12</span>
                <input name="id" maxlength="40" value="<?= e((string) ($addPost['id'] ?? '')) ?>" placeholder="FR-RSK-12">
            </label>
            <label class="span-all">Requirement
                <textarea name="text" rows="3" maxlength="2000" required placeholder="The platform shall ..."><?= e((string) ($addPost['text'] ?? '')) ?></textarea>
            </label>
            <label class="span-all">Source <span class="hint">optional: document, section, person</span>
                <input name="source" maxlength="200" value="<?= e((string) ($addPost['source'] ?? '')) ?>">
            </label>
            <div class="span-all"><button type="submit">Add requirement</button></div>
        </form>
    </details>

    <?php if ($drafts !== []): ?>
    <section class="drafts" aria-labelledby="drafts-title">
        <h2 id="drafts-title">Agent drafts</h2>
        <?php if (!$runnerOn && array_filter($drafts, fn (array $d): bool => in_array($d['status'], ['queued', 'running'], true)) !== []): ?>
            <p class="error">This project is stopped. Start it on the board; that starts the agent for queued drafts.</p>
        <?php endif; ?>
        <?php foreach ($drafts as $draft):
            $did = (int) $draft['id'];
            $status = (string) $draft['status'];
            $result = json_decode((string) $draft['result'], true);
            $plan = is_array($result['plan'] ?? null) ? $result['plan'] : null;
            ?>
            <article class="draft draft-<?= e($status) ?>" id="draft-<?= $did ?>">
                <header>
                    <strong>Draft <?= $did ?></strong>
                    <span class="req-state draft-state-<?= e($status) ?>"><?= e($draftStates[$status] ?? $status) ?></span>
                    <span class="draft-reqs"><?= e(implode(', ', draft_requirement_ids($draft))) ?></span>
                    <span class="hint"><?= e(substr((string) $draft['created_at'], 0, 16)) ?></span>
                </header>
                <?php if (trim((string) $draft['note']) !== ''): ?><p class="draft-note"><?= nl2br(e((string) $draft['note']), false) ?></p><?php endif; ?>
                <?php if ($status === 'queued'): ?><p class="hint">Waiting for the runner.</p><?php endif; ?>
                <?php if ($status === 'running'): ?><p class="hint">The agent is reading the project (read-only). This page shows the result when it ends; reload to check.</p><?php endif; ?>
                <?php if ($status === 'failed'): ?><p class="error"><?= e((string) $draft['error']) ?></p><?php endif; ?>
                <?php if ($status === 'accepted' && trim((string) $draft['created_keys']) !== ''): ?>
                    <p>Tickets: <?php foreach (array_filter(explode(',', (string) $draft['created_keys'])) as $k): ?><a href="<?= e($board . '#card-' . rawurlencode($k)) ?>"><?= e($k) ?></a> <?php endforeach; ?></p>
                <?php endif; ?>
                <?php if ($plan !== null && in_array($status, ['ready', 'accepted'], true)): ?>
                    <?php if (($plan['summary'] ?? '') !== ''): ?><p><?= e((string) $plan['summary']) ?></p><?php endif; ?>
                    <?php foreach (($plan['links'] ?? []) as $link): ?>
                        <div class="draft-item">
                            <p><strong>Link to <a href="<?= e($board . '#card-' . rawurlencode((string) $link['ticket'])) ?>"><?= e((string) $link['ticket']) ?></a></strong>: adds <?= e(implode(', ', (array) $link['requirements'])) ?></p>
                            <?php if (($link['reason'] ?? '') !== ''): ?><p class="hint"><?= e((string) $link['reason']) ?></p><?php endif; ?>
                        </div>
                    <?php endforeach; ?>
                    <?php foreach (($plan['tickets'] ?? []) as $t): ?>
                        <details class="draft-item spec">
                            <summary>New ticket: <?= e((string) $t['summary']) ?>
                                <?php if (($t['priority'] ?? '') !== ''): ?><span class="chip chip-<?= e((string) $t['priority']) ?>"><?= e((string) $t['priority']) ?></span><?php endif; ?>
                                <?php if (($t['epic'] ?? '') !== ''): ?><span class="chip"><?= e((string) $t['epic']) ?></span><?php endif; ?>
                                <?php if (($t['estimate'] ?? '') !== ''): ?><span class="chip"><?= e((string) $t['estimate']) ?> d</span><?php endif; ?>
                            </summary>
                            <p><?= nl2br(e((string) $t['description']), false) ?></p>
                            <p><strong>Requirements:</strong> <?= e(str_replace("\n", ', ', (string) $t['requirements'])) ?><?php if (($t['depends_on'] ?? []) !== []): ?> · <strong>Depends on:</strong> <?= e(implode(', ', (array) $t['depends_on'])) ?><?php endif; ?></p>
                            <?php if (trim((string) ($t['scope_in'] ?? '')) !== ''): ?><p><strong>In scope</strong></p><ul><?php foreach (explode("\n", (string) $t['scope_in']) as $line): ?><li><?= e($line) ?></li><?php endforeach; ?></ul><?php endif; ?>
                            <?php if (trim((string) ($t['scope_out'] ?? '')) !== ''): ?><p><strong>Out of scope</strong></p><ul><?php foreach (explode("\n", (string) $t['scope_out']) as $line): ?><li><?= e($line) ?></li><?php endforeach; ?></ul><?php endif; ?>
                            <p><strong>Acceptance criteria</strong></p>
                            <ul>
                            <?php foreach ((array) ($t['criteria'] ?? []) as $ac): ?>
                                <li><strong><?= e((string) $ac['id']) ?></strong> <?= e((string) $ac['criterion']) ?> <span class="hint">(<?= e((string) $ac['verification']) ?>; <?= e((string) $ac['threshold']) ?><?= ($ac['covers'] ?? '') !== '' ? '; proves ' . e((string) $ac['covers']) : '' ?>)</span></li>
                            <?php endforeach; ?>
                            </ul>
                        </details>
                    <?php endforeach; ?>
                <?php endif; ?>
                <?php if (in_array($status, ['ready', 'failed', 'queued'], true)): ?>
                <div class="draft-actions">
                    <?php if ($status === 'ready'): ?>
                    <form method="post"><input type="hidden" name="csrf" value="<?= e($token) ?>"><input type="hidden" name="action" value="accept_draft"><input type="hidden" name="draft" value="<?= $did ?>"><button type="submit">Accept: add to the board</button></form>
                    <?php endif; ?>
                    <?php if ($status === 'failed'): ?>
                    <form method="post"><input type="hidden" name="csrf" value="<?= e($token) ?>"><input type="hidden" name="action" value="retry_draft"><input type="hidden" name="draft" value="<?= $did ?>"><button type="submit" class="secondary">Retry</button></form>
                    <?php endif; ?>
                    <form method="post"><input type="hidden" name="csrf" value="<?= e($token) ?>"><input type="hidden" name="action" value="discard_draft"><input type="hidden" name="draft" value="<?= $did ?>"><button type="submit" class="ghost">Discard</button></form>
                </div>
                <?php endif; ?>
            </article>
        <?php endforeach; ?>
    </section>
    <?php endif; ?>

    <?php if ($coverage === []): ?>
    <p class="lede">No requirements yet. Add one above, or import a work items file with a <code>requirements</code> list.</p>
    <?php else: ?>
    <nav class="req-filters" aria-label="Filter requirements">
        <a href="<?= e(req_href($projectId, '', $kindFilter)) ?>"<?= $filter === '' ? ' aria-current="page"' : '' ?>>All <span class="count"><?= count($coverage) ?></span></a>
        <?php foreach ($states as $key => $label): ?>
            <a href="<?= e(req_href($projectId, $key, $kindFilter)) ?>"<?= $filter === $key ? ' aria-current="page"' : '' ?>><?= e($label) ?> <span class="count"><?= $counts[$key] ?></span></a>
        <?php endforeach; ?>
        <a href="<?= e(req_href($projectId, 'unproved', $kindFilter)) ?>"<?= $filter === 'unproved' ? ' aria-current="page"' : '' ?> title="A ticket delivers it, but no acceptance criterion proves it">No criterion proves it <span class="count"><?= $unproved ?></span></a>
    </nav>
    <?php if (count($kinds) > 1): ?>
    <nav class="req-filters" aria-label="Filter by type">
        <a href="<?= e(req_href($projectId, $filter, '')) ?>"<?= $kindFilter === '' ? ' aria-current="page"' : '' ?>>Every type</a>
        <?php foreach (array_keys($kinds) as $kind): ?>
            <a href="<?= e(req_href($projectId, $filter, $kind)) ?>"<?= $kindFilter === $kind ? ' aria-current="page"' : '' ?>><?= e(kind_label($kind)) ?></a>
        <?php endforeach; ?>
    </nav>
    <?php endif; ?>

    <form method="post" id="draft-form" class="draft-form">
        <input type="hidden" name="csrf" value="<?= e($token) ?>">
        <input type="hidden" name="action" value="queue_draft">
        <label>Note for the agent <span class="hint">optional: grouping, priorities, what to avoid</span>
            <textarea name="note" rows="2" maxlength="4000"><?= e($draftNote) ?></textarea>
        </label>
        <button type="submit"<?= $hasDirectory ? '' : ' disabled title="Set the project directory first"' ?>>Draft tickets for the ticked requirements</button>
        <span class="hint">The agent links them to existing tickets or drafts new ones. Nothing reaches the board until you accept.</span>
    </form>

    <table class="req-table">
        <thead><tr><th scope="col"><span class="visually-hidden">Pick</span></th><th scope="col">Requirement</th><th scope="col">Text</th><th scope="col">Tickets and the criteria that prove it</th><th scope="col">State</th></tr></thead>
        <tbody>
        <?php if ($shown === []): ?>
            <tr><td colspan="5" class="empty">Nothing matches.</td></tr>
        <?php endif; ?>
        <?php foreach ($shown as $rid => $row): $rid = (string) $rid; $req = $row['requirement']; $inCatalogue = isset($catalogue[$rid]); ?>
            <tr id="req-<?= e($rid) ?>">
                <td><?php if ($inCatalogue): ?><input type="checkbox" form="draft-form" name="ids[]" value="<?= e($rid) ?>" aria-label="Pick <?= e($rid) ?>"><?php endif; ?></td>
                <th scope="row"><?= e($rid) ?>
                    <?php if (($req['kind'] ?? '') !== ''): ?><br><span class="chip"><?= e(kind_label((string) $req['kind'])) ?></span><?php endif; ?>
                    <?php if (($req['priority'] ?? '') !== ''): ?><br><span class="chip chip-<?= e((string) $req['priority']) ?>"><?= e((string) $req['priority']) ?></span><?php endif; ?>
                    <?php if (isset($inDraft[$rid])): ?><br><span class="chip chip-priority">in a draft</span><?php endif; ?>
                </th>
                <td>
                    <?= e((string) ($req['text'] ?? '')) ?>
                    <?php if (($req['source'] ?? '') !== ''): ?><br><span class="hint"><?= e((string) $req['source']) ?></span><?php endif; ?>
                    <?php if ($inCatalogue): ?>
                    <details class="req-edit">
                        <summary>Edit</summary>
                        <form method="post" class="req-form">
                            <input type="hidden" name="csrf" value="<?= e($token) ?>">
                            <input type="hidden" name="action" value="update_requirement">
                            <input type="hidden" name="rid" value="<?= e($rid) ?>">
                            <label>Type <select name="kind"><?= select_options(requirement_kinds(), (string) ($req['kind'] ?? '')) ?></select></label>
                            <label>Priority <select name="priority"><?= select_options(requirement_priorities(), (string) ($req['priority'] ?? ''), 'None') ?></select></label>
                            <label class="span-all">Requirement <textarea name="text" rows="3" maxlength="2000" required><?= e((string) ($req['text'] ?? '')) ?></textarea></label>
                            <label class="span-all">Source <input name="source" maxlength="200" value="<?= e((string) ($req['source'] ?? '')) ?>"></label>
                            <div class="span-all"><button type="submit">Save</button></div>
                        </form>
                        <?php if ($row['tickets'] === [] && !isset($inDraft[$rid])): ?>
                        <form method="post" class="req-delete">
                            <input type="hidden" name="csrf" value="<?= e($token) ?>">
                            <input type="hidden" name="action" value="delete_requirement">
                            <input type="hidden" name="rid" value="<?= e($rid) ?>">
                            <button type="submit" class="danger">Delete <?= e($rid) ?></button>
                        </form>
                        <?php endif; ?>
                    </details>
                    <?php endif; ?>
                </td>
                <td>
                    <?php if ($row['tickets'] === []): ?><span class="req-gap">No ticket delivers it</span><?php endif; ?>
                    <ul class="req-tickets">
                    <?php foreach ($row['tickets'] as $t): ?>
                        <li><a href="<?= e($board . '#card-' . rawurlencode($t['key'])) ?>"><?= e($t['key']) ?></a>
                            <span class="status-<?= e($t['status']) ?>">(<?= e(str_replace('_', ' ', $t['status'])) ?>)</span>
                            <?php if ($t['criteria'] === []): ?><span class="req-gap">no criterion</span><?php else: ?><?= e(implode(', ', $t['criteria'])) ?><?php endif; ?>
                        </li>
                    <?php endforeach; ?>
                    </ul>
                </td>
                <td><span class="req-state req-state-<?= e($row['state']) ?>"><?= e($states[$row['state']]) ?></span></td>
            </tr>
        <?php endforeach; ?>
        </tbody>
    </table>
    <?php endif; ?>
<?php endif; ?>
</main>
<?php chrome_end(); ?>
</body>
</html>
