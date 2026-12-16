<?php

declare(strict_types=1);

require dirname(__DIR__) . '/src/bootstrap.php';
require dirname(__DIR__) . '/src/web.php';
require_once dirname(__DIR__) . '/src/chrome.php';

boot();
web_start();

function redirect_project(int $id = 0): void
{
    header('Location: project.php' . ($id > 0 ? '?id=' . $id : ''), true, 303);
    exit;
}

try {
    $db = open_database();
    $username = env_value('APP_USERNAME');
} catch (Throwable) {
    http_response_code(500);
    echo '<!DOCTYPE html><html lang="en"><meta charset="utf-8"><title>Project</title><p>This app is not configured.</p></html>';
    exit;
}
if (!(isset($_SESSION['user']) && same($username, (string) $_SESSION['user']))) {
    header('Location: index.php', true, 302);
    exit;
}

$error = '';
$notice = '';
$id = (int) ($_GET['id'] ?? $_POST['id'] ?? 0);
if (($_SERVER['REQUEST_METHOD'] ?? 'GET') === 'POST') {
    if (!csrf_ok()) {
        $error = 'The form expired. Try again.';
    } else {
        $action = (string) ($_POST['action'] ?? '');
        try {
            if ($action === 'create') {
                $project = create_project(
                    $db,
                    (string) ($_POST['name'] ?? ''),
                    (string) ($_POST['directory'] ?? ''),
                    (string) ($_POST['base_branch'] ?? 'main'),
                    (string) ($_POST['checkout_skill'] ?? ''),
                    (string) ($_POST['key_prefix'] ?? 'T'),
                    false,
                    (string) ($_POST['cypress_directory'] ?? '')
                );
                if (($_POST['auto_approve'] ?? '') === '1') {
                    set_project_auto_approve($db, (int) $project['id'], true);
                }
                if (isset($_POST['parallel'])) {
                    set_project_parallel($db, (int) $project['id'], (string) $_POST['parallel']);
                }
                $_SESSION['project_id'] = (int) $project['id'];
                $_SESSION['notice'] = 'Created ' . $project['name'] . '.';
                header('Location: index.php?project=' . (int) $project['id'], true, 303);
                exit;
            }
            if ($action === 'save') {
                update_project(
                    $db,
                    (int) ($_POST['id'] ?? 0),
                    (string) ($_POST['name'] ?? ''),
                    (string) ($_POST['directory'] ?? ''),
                    (string) ($_POST['base_branch'] ?? 'main'),
                    (string) ($_POST['checkout_skill'] ?? ''),
                    (string) ($_POST['key_prefix'] ?? 'T'),
                    (string) ($_POST['cypress_directory'] ?? '')
                );
                set_project_auto_approve($db, (int) ($_POST['id'] ?? 0), ($_POST['auto_approve'] ?? '') === '1');
                set_project_parallel($db, (int) ($_POST['id'] ?? 0), (string) ($_POST['parallel'] ?? '1'));
                $_SESSION['notice'] = 'Saved the project.';
                redirect_project((int) ($_POST['id'] ?? 0));
            }
            if ($action === 'save-doc') {
                $projectId = (int) ($_POST['id'] ?? 0);
                save_project_document(
                    $db,
                    $projectId,
                    (int) ($_POST['doc_id'] ?? 0),
                    (string) ($_POST['role'] ?? ''),
                    (string) ($_POST['title'] ?? ''),
                    (string) ($_POST['body'] ?? '')
                );
                $_SESSION['notice'] = 'Saved the document.';
                redirect_project($projectId);
            }
            if ($action === 'delete-doc') {
                $projectId = (int) ($_POST['id'] ?? 0);
                if (($_POST['confirm'] ?? '') !== 'yes') {
                    throw new InvalidArgumentException('Tick the box to delete the document.');
                }
                delete_project_document($db, $projectId, (int) ($_POST['doc_id'] ?? 0));
                $_SESSION['notice'] = 'Deleted the document.';
                redirect_project($projectId);
            }
            if ($action === 'save-style') {
                $projectId = (int) ($_POST['id'] ?? 0);
                $remove = ($_POST['remove'] ?? '') === 'yes';
                save_project_style($db, $projectId, $remove ? '' : (string) ($_POST['style'] ?? ''));
                $_SESSION['notice'] = $remove ? 'Removed the style page.' : 'Saved the style page.';
                header('Location: project.php?id=' . $projectId . '#style', true, 303);
                exit;
            }
            if ($action === 'delete') {
                $projectId = (int) ($_POST['id'] ?? 0);
                if (($_POST['confirm'] ?? '') !== 'yes') {
                    throw new InvalidArgumentException('Tick the box to delete the project.');
                }
                delete_project($db, $projectId);
                if (active_project_ids($db) === []) {
                    stop_runner(runner_pid_path());
                }
                unset($_SESSION['project_id']);
                $_SESSION['notice'] = 'Deleted the project.';
                header('Location: index.php', true, 303);
                exit;
            }
        } catch (InvalidArgumentException $e) {
            $error = $e->getMessage();
            $id = (int) ($_POST['id'] ?? $id);
        }
    }
}

if (isset($_SESSION['notice']) && is_string($_SESSION['notice'])) {
    $notice = $_SESSION['notice'];
    unset($_SESSION['notice']);
}
$project = $id > 0 ? project_by_id($db, $id) : null;
$documents = $project === null ? [] : list_project_documents($db, (int) $project['id']);
$style = $project === null ? '' : project_style($db, (int) $project['id']);
$projects = list_projects($db);
$token = csrf_token();

?>
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta name="robots" content="noindex">
    <title><?= $project === null ? 'New project' : e((string) $project['name']) ?> · Ticket runner</title>
    <link rel="stylesheet" href="style.css">
</head>
<body class="app">
<?php chrome_begin($projects, $project, $project === null ? 'new' : 'project', $token); ?>
<main class="page">
    <h1><?= $project === null ? 'New project' : 'Project settings' ?></h1>
    <?php if ($error !== ''): ?><p class="error" role="alert"><?= e($error) ?></p><?php endif; ?>
    <?php if ($notice !== ''): ?><p class="notice" role="status"><?= e($notice) ?></p><?php endif; ?>
    <p class="lede">A project is one directory and one board. Skills are instructions the agent follows. The knowledge hub is what the agent reads so it understands the project. Both are saved with the project and handed to the agent as files.</p>
    <section class="editor" id="settings">
        <h2><?= $project === null ? 'Create' : 'Directory and board' ?></h2>
        <form method="post" class="edit">
            <input type="hidden" name="csrf" value="<?= e($token) ?>">
            <input type="hidden" name="action" value="<?= $project === null ? 'create' : 'save' ?>">
            <?php if ($project !== null): ?><input type="hidden" name="id" value="<?= (int) $project['id'] ?>"><?php endif; ?>
            <div class="editor-grid">
                <label for="name">Name
                    <input id="name" name="name" maxlength="80" required value="<?= e((string) ($project['name'] ?? '')) ?>">
                </label>
                <label for="prefix">Ticket prefix
                    <input id="prefix" name="key_prefix" maxlength="10" value="<?= e((string) ($project['key_prefix'] ?? 'T')) ?>">
                </label>
                <label class="span-2" for="directory">Directory
                    <input id="directory" name="directory" value="<?= e((string) ($project['directory'] ?? '')) ?>" placeholder="/path/to/checkout">
                </label>
                <label for="base">Base branch
                    <input id="base" name="base_branch" value="<?= e((string) ($project['base_branch'] ?? 'main')) ?>">
                </label>
                <label for="checkout-skill">Checkout skill
                    <input id="checkout-skill" name="checkout_skill" value="<?= e((string) ($project['checkout_skill'] ?? '')) ?>" placeholder=".cursor/skills/project/SKILL.md">
                </label>
                <label class="span-2" for="cypress-directory">Cypress tests directory
                    <input id="cypress-directory" name="cypress_directory" value="<?= e((string) ($project['cypress_directory'] ?? '')) ?>" placeholder="/path/to/project-cypress (optional)">
                </label>
                <label for="parallel">Tickets at a time
                    <input id="parallel" name="parallel" type="number" min="1" max="8" required value="<?= (int) ($project === null ? 1 : project_parallel_limit($project)) ?>">
                </label>
                <label class="check span-2" for="auto-approve">
                    <input id="auto-approve" name="auto_approve" type="checkbox" value="1"<?= $project !== null && project_auto_approve($project) ? ' checked' : '' ?>>
                    Auto-approve finished tickets
                </label>
            </div>
            <p class="hint">The directory is the checkout the agent edits. The checkout skill is a path inside that directory. Leave it empty to skip the check that the branch changes it. The agent still reads the skills and knowledge below.</p>
            <p class="hint">Auto-approve merges a ticket's pull request as soon as its checks pass, and marks the ticket done. Leave it off and the ticket waits in review until the pull request is approved.</p>
            <p class="hint">Tickets at a time is how many of this project's tickets can run together. Each one works in its own worktree. When the ticket is done, that branch is merged into the project directory and the worktree is removed. A ticket still waits until every dependency is done.</p>
            <?php if ($project !== null): foreach (['directory' => 'Project directory', 'cypress_directory' => 'Cypress tests directory'] as $dirField => $dirLabel):
                $dirValue = (string) ($project[$dirField] ?? '');
                if ($dirValue === '') { continue; }
                $dirProblem = forge_checkout_problem($dirValue);
                $dirKind = forge_kind((string) forge_remote($dirValue));
            ?>
            <p class="<?= $dirProblem === '' ? 'hint' : 'banner' ?>"><?= e($dirLabel) ?>: <?= $dirProblem === '' ? 'pull requests go to ' . e(forge_label($dirKind)) . ', with the token in its origin URL.' : e('it ' . $dirProblem . '.') ?></p>
            <?php endforeach; endif; ?>
            <p class="hint">Pull requests go to the host of each checkout's origin remote, GitHub or Bitbucket, with the token that origin URL carries. Set it with <code>git remote set-url origin https://x-token-auth:TOKEN@bitbucket.org/WORKSPACE/REPO.git</code> or <code>https://x-access-token:TOKEN@github.com/OWNER/REPO.git</code>.</p>
            <p class="hint">The Cypress tests directory is a separate checkout, outside the project directory. When it is set, every ticket that can be fully tested in a browser gets Cypress specs written from its requirements, and report.php runs them before the ticket can go to review. Leave it empty to skip Cypress for this project.</p>
            <button type="submit"><?= $project === null ? 'Create project' : 'Save' ?></button>
        </form>
    </section>
    <?php if ($project !== null): ?>
    <section class="editor" id="documents">
        <h2>Skills and knowledge</h2>
        <?php if ($documents === []): ?><p class="hint">No documents yet.</p><?php endif; ?>
        <?php foreach ($documents as $doc): ?>
        <form method="post" class="edit doc">
            <input type="hidden" name="csrf" value="<?= e($token) ?>">
            <input type="hidden" name="action" value="save-doc">
            <input type="hidden" name="id" value="<?= (int) $project['id'] ?>">
            <input type="hidden" name="doc_id" value="<?= (int) $doc['id'] ?>">
            <div class="editor-grid">
                <label for="title-<?= (int) $doc['id'] ?>">Title
                    <input id="title-<?= (int) $doc['id'] ?>" name="title" maxlength="120" required value="<?= e((string) $doc['title']) ?>">
                </label>
                <label for="role-<?= (int) $doc['id'] ?>">Kind
                    <select id="role-<?= (int) $doc['id'] ?>" name="role">
                        <option value="skill"<?= $doc['role'] === 'skill' ? ' selected' : '' ?>>Skill</option>
                        <option value="knowledge"<?= $doc['role'] === 'knowledge' ? ' selected' : '' ?>>Knowledge</option>
                    </select>
                </label>
                <label class="span-2" for="body-<?= (int) $doc['id'] ?>">Text
                    <textarea id="body-<?= (int) $doc['id'] ?>" name="body" rows="12"><?= e((string) $doc['body']) ?></textarea>
                </label>
            </div>
            <button type="submit">Save document</button>
        </form>
        <form method="post" class="delete">
            <input type="hidden" name="csrf" value="<?= e($token) ?>">
            <input type="hidden" name="action" value="delete-doc">
            <input type="hidden" name="id" value="<?= (int) $project['id'] ?>">
            <input type="hidden" name="doc_id" value="<?= (int) $doc['id'] ?>">
            <label class="check"><input type="checkbox" name="confirm" value="yes" required> Delete <?= e((string) $doc['title']) ?></label>
            <button type="submit" class="danger">Delete document</button>
        </form>
        <?php endforeach; ?>
        <h2>Add a document</h2>
        <form method="post" class="edit">
            <input type="hidden" name="csrf" value="<?= e($token) ?>">
            <input type="hidden" name="action" value="save-doc">
            <input type="hidden" name="id" value="<?= (int) $project['id'] ?>">
            <input type="hidden" name="doc_id" value="0">
            <div class="editor-grid">
                <label for="new-title">Title
                    <input id="new-title" name="title" maxlength="120" required>
                </label>
                <label for="new-role">Kind
                    <select id="new-role" name="role">
                        <option value="skill">Skill</option>
                        <option value="knowledge">Knowledge</option>
                    </select>
                </label>
                <label class="span-2" for="new-body">Text
                    <textarea id="new-body" name="body" rows="8"></textarea>
                </label>
            </div>
            <button type="submit">Add document</button>
        </form>
    </section>
    <section class="editor" id="style">
        <h2>Style page <span class="hint">(optional)</span></h2>
        <p class="hint">One HTML page that shows how this project looks: colours, type, spacing, components and screen layouts. The agent reads it before it builds any UI and makes its work match. Edit it here; every ticket started after you save uses the new version. Leave it empty if the project has no UI.</p>
        <?php if ($style !== ''): ?>
        <p><a href="style-page.php?project=<?= (int) $project['id'] ?>" target="_blank" rel="noopener">Open the style page in a new tab</a></p>
        <iframe class="style-preview" title="Style page preview" src="style-page.php?project=<?= (int) $project['id'] ?>"></iframe>
        <?php endif; ?>
        <form method="post" class="edit">
            <input type="hidden" name="csrf" value="<?= e($token) ?>">
            <input type="hidden" name="action" value="save-style">
            <input type="hidden" name="id" value="<?= (int) $project['id'] ?>">
            <label for="style-body">HTML
                <textarea id="style-body" name="style" rows="16" spellcheck="false" class="code"><?= e($style) ?></textarea>
            </label>
            <button type="submit">Save style page</button>
        </form>
        <?php if ($style !== ''): ?>
        <form method="post" class="delete">
            <input type="hidden" name="csrf" value="<?= e($token) ?>">
            <input type="hidden" name="action" value="save-style">
            <input type="hidden" name="id" value="<?= (int) $project['id'] ?>">
            <input type="hidden" name="remove" value="yes">
            <label class="check"><input type="checkbox" name="confirm" value="yes" required> Remove the style page</label>
            <button type="submit" class="danger">Remove style page</button>
        </form>
        <?php endif; ?>
    </section>
    <section class="editor">
        <h2>Delete project</h2>
        <p class="hint">You can delete a project after its tickets are gone, and not while one is in progress.</p>
        <form method="post" class="delete">
            <input type="hidden" name="csrf" value="<?= e($token) ?>">
            <input type="hidden" name="action" value="delete">
            <input type="hidden" name="id" value="<?= (int) $project['id'] ?>">
            <label class="check"><input type="checkbox" name="confirm" value="yes" required> Delete this project</label>
            <button type="submit" class="danger">Delete project</button>
        </form>
    </section>
    <?php endif; ?>
</main>
<?php chrome_end(); ?>
</body>
</html>
