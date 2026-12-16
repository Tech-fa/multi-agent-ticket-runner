<?php

declare(strict_types=1);

/*
 * A project is one checkout and one board. Its skills and knowledge hub are stored
 * here and written out as files the agent reads. They are not the fixed docs in
 * ticket-runner/docs.
 */

function migrate_projects(PDO $db): void
{
    $db->exec(
        'CREATE TABLE IF NOT EXISTS projects (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            directory TEXT NOT NULL DEFAULT "",
            base_branch TEXT NOT NULL DEFAULT "main",
            checkout_skill TEXT NOT NULL DEFAULT "",
            key_prefix TEXT NOT NULL DEFAULT "T",
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )'
    );
    // Added later: the project's Cypress test checkout, outside the project directory. Empty = no Cypress step.
    $projectColumns = [];
    foreach ($db->query('PRAGMA table_info(projects)')->fetchAll(PDO::FETCH_ASSOC) as $col) {
        $projectColumns[(string) $col['name']] = true;
    }
    if (!isset($projectColumns['cypress_directory'])) {
        $db->exec('ALTER TABLE projects ADD COLUMN cypress_directory TEXT NOT NULL DEFAULT ""');
    }
    if (!isset($projectColumns['runner_on'])) {
        $db->exec('ALTER TABLE projects ADD COLUMN runner_on INTEGER NOT NULL DEFAULT 0');
    }
    if (!isset($projectColumns['auto_approve'])) {
        $db->exec('ALTER TABLE projects ADD COLUMN auto_approve INTEGER NOT NULL DEFAULT 0');
    }
    if (!isset($projectColumns['parallel'])) {
        $db->exec('ALTER TABLE projects ADD COLUMN parallel INTEGER NOT NULL DEFAULT 1');
    }
    $db->exec(
        'CREATE TABLE IF NOT EXISTS project_documents (
            id INTEGER PRIMARY KEY,
            project_id INTEGER NOT NULL,
            role TEXT NOT NULL,
            title TEXT NOT NULL,
            body TEXT NOT NULL DEFAULT "",
            sort_order INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL
        )'
    );
    // Added later: an optional style page per project (one HTML document the agent matches when it builds UI).
    $db->exec(
        'CREATE TABLE IF NOT EXISTS project_styles (
            project_id INTEGER PRIMARY KEY,
            body TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )'
    );
    ensure_project_column($db, 'tickets');
    rebuild_scoped_table($db, 'epics', '
        CREATE TABLE epics (
            project_id INTEGER NOT NULL DEFAULT 0,
            epic_id TEXT NOT NULL,
            name TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT "",
            sort_order INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (project_id, epic_id)
        )', 'epic_id, name, description, sort_order');
    rebuild_scoped_table($db, 'work_item_meta', '
        CREATE TABLE work_item_meta (
            project_id INTEGER NOT NULL DEFAULT 0,
            meta_key TEXT NOT NULL,
            value TEXT NOT NULL,
            PRIMARY KEY (project_id, meta_key)
        )', 'meta_key, value');
    adopt_existing_board($db);
}

function ensure_project_column(PDO $db, string $table): void
{
    $columns = [];
    foreach ($db->query('PRAGMA table_info(' . $table . ')')->fetchAll(PDO::FETCH_ASSOC) as $col) {
        $columns[(string) $col['name']] = true;
    }
    if (!isset($columns['project_id'])) {
        $db->exec('ALTER TABLE ' . $table . ' ADD COLUMN project_id INTEGER NOT NULL DEFAULT 0');
    }
}

/** Rebuild a reference table so each project can have its own rows. Existing rows stay on project 0. */
function rebuild_scoped_table(PDO $db, string $table, string $createSql, string $columns): void
{
    $sql = (string) $db->query("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = " . $db->quote($table))->fetchColumn();
    if ($sql === '' || str_contains($sql, 'project_id')) {
        return;
    }
    $old = $table . '_old';
    $db->exec('ALTER TABLE ' . $table . ' RENAME TO ' . $old);
    $db->exec($createSql);
    $db->exec('INSERT INTO ' . $table . ' (project_id, ' . $columns . ') SELECT 0, ' . $columns . ' FROM ' . $old);
    $db->exec('DROP TABLE ' . $old);
}

/** The first time the app opens a board that already has tickets, that board becomes a project. */
function adopt_existing_board(PDO $db): void
{
    $projects = (int) $db->query('SELECT COUNT(*) FROM projects')->fetchColumn();
    $tickets = (int) $db->query('SELECT COUNT(*) FROM tickets WHERE project_id = 0')->fetchColumn();
    if ($projects > 0 || $tickets < 1) {
        return;
    }
    $directory = getenv('REPO_PATH');
    $directory = is_string($directory) && $directory !== '' && is_dir($directory) ? $directory : '';
    $branch = getenv('BASE_BRANCH');
    $branch = is_string($branch) && $branch !== '' ? $branch : 'main';
    $prefix = getenv('TICKET_PREFIX');
    $prefix = is_string($prefix) && $prefix !== '' ? $prefix : 'T';
    $skill = '';
    if (function_exists('env_value') && function_exists('project_skill_path')) {
        $skill = project_skill_path();
    }
    $name = $directory !== '' ? basename(rtrim($directory, '/')) : 'Project';
    $project = create_project($db, $name, $directory, $branch, $skill, $prefix, true);
    $id = (int) $project['id'];
    $db->prepare('UPDATE tickets SET project_id = :id WHERE project_id = 0')->execute(['id' => $id]);
    $db->prepare('UPDATE epics SET project_id = :id WHERE project_id = 0')->execute(['id' => $id]);
    $db->prepare('UPDATE work_item_meta SET project_id = :id WHERE project_id = 0')->execute(['id' => $id]);
}

/** @return list<array<string, mixed>> */
function list_projects(PDO $db): array
{
    return $db->query('SELECT * FROM projects ORDER BY name COLLATE NOCASE ASC, id ASC')->fetchAll();
}

function project_by_id(PDO $db, int $id): ?array
{
    $stmt = $db->prepare('SELECT * FROM projects WHERE id = :id');
    $stmt->execute(['id' => $id]);
    $row = $stmt->fetch(PDO::FETCH_ASSOC);
    return $row === false ? null : $row;
}

/** The project the signed-in board is showing. The choice is remembered in the session. */
function current_project(PDO $db): ?array
{
    $projects = list_projects($db);
    if ($projects === []) {
        return null;
    }
    $requested = 0;
    foreach (['project'] as $source) {
        $bag = $source === 'project' ? array_merge($_GET, $_POST) : [];
        if (isset($bag['project']) && is_scalar($bag['project']) && (string) $bag['project'] !== '') {
            $requested = (int) $bag['project'];
            break;
        }
    }
    if ($requested < 1 && isset($_SESSION['project_id'])) {
        $requested = (int) $_SESSION['project_id'];
    }
    foreach ($projects as $project) {
        if ((int) $project['id'] === $requested) {
            $_SESSION['project_id'] = (int) $project['id'];
            return $project;
        }
    }
    $_SESSION['project_id'] = (int) $projects[0]['id'];
    return $projects[0];
}

function project_input(int $projectId): string
{
    if ($projectId < 1) {
        return '';
    }
    return '<input type="hidden" name="project" value="' . $projectId . '">';
}

function project_runner_state(array $project): int
{
    return (int) ($project['runner_on'] ?? 0);
}

function project_runner_on(array $project): bool
{
    return project_runner_state($project) === 1;
}

function project_runner_stopping(array $project): bool
{
    return project_runner_state($project) === 2;
}

/** @return list<int> */
function running_project_ids(PDO $db): array
{
    return project_ids_in_states($db, [1]);
}

/** Projects that are running or waiting for an in-progress ticket to finish. */
function active_project_ids(PDO $db): array
{
    return project_ids_in_states($db, [1, 2]);
}

/** @param list<int> $states @return list<int> */
function project_ids_in_states(PDO $db, array $states): array
{
    if ($states === []) {
        return [];
    }
    [$in, $params] = sql_int_in('state', $states);
    $stmt = $db->prepare('SELECT id FROM projects WHERE runner_on IN (' . $in . ') ORDER BY id ASC');
    $stmt->execute($params);
    $ids = [];
    foreach ($stmt->fetchAll(PDO::FETCH_ASSOC) as $row) {
        $ids[] = (int) $row['id'];
    }
    return $ids;
}

function set_project_runner(PDO $db, int $projectId, bool $on): void
{
    set_project_runner_state($db, $projectId, $on ? 1 : 0);
}

function set_project_runner_state(PDO $db, int $projectId, int $state): void
{
    if (!in_array($state, [0, 1, 2], true)) {
        throw new InvalidArgumentException('Unknown runner state.');
    }
    if (project_by_id($db, $projectId) === null) {
        throw new InvalidArgumentException('That project does not exist.');
    }
    $db->prepare('UPDATE projects SET runner_on = :on, updated_at = :now WHERE id = :id')
        ->execute(['on' => $state, 'now' => gmdate('c'), 'id' => $projectId]);
}

function project_auto_approve(array $project): bool
{
    return (int) ($project['auto_approve'] ?? 0) === 1;
}

function set_project_auto_approve(PDO $db, int $projectId, bool $on): void
{
    if (project_by_id($db, $projectId) === null) {
        throw new InvalidArgumentException('That project does not exist.');
    }
    $db->prepare('UPDATE projects SET auto_approve = :on, updated_at = :now WHERE id = :id')
        ->execute(['on' => $on ? 1 : 0, 'now' => gmdate('c'), 'id' => $projectId]);
}

function project_parallel_limit(array $project): int
{
    $n = (int) ($project['parallel'] ?? 1);
    if ($n < 1) {
        return 1;
    }
    return $n > 8 ? 8 : $n;
}

/** How many of this project's tickets may be in progress at once. A ticket with no project stays at one. */
function project_parallel(PDO $db, int $projectId): int
{
    if ($projectId < 1) {
        return 1;
    }
    $project = project_by_id($db, $projectId);
    return $project === null ? 1 : project_parallel_limit($project);
}

function set_project_parallel(PDO $db, int $projectId, string $raw): void
{
    if (project_by_id($db, $projectId) === null) {
        throw new InvalidArgumentException('That project does not exist.');
    }
    $raw = trim($raw);
    if (preg_match('/\A[1-8]\z/', $raw) !== 1) {
        throw new InvalidArgumentException('Tickets at a time must be a whole number from 1 to 8.');
    }
    $db->prepare('UPDATE projects SET parallel = :n, updated_at = :now WHERE id = :id')
        ->execute(['n' => (int) $raw, 'now' => gmdate('c'), 'id' => $projectId]);
}

/**
 * Placeholders and bound ints for an IN list.
 *
 * @param list<mixed> $ids
 * @return array{0: string, 1: array<string, int>}
 */
function sql_int_in(string $prefix, array $ids): array
{
    $holders = [];
    $params = [];
    $i = 0;
    foreach ($ids as $id) {
        $name = $prefix . $i;
        $holders[] = ':' . $name;
        $params[$name] = (int) $id;
        $i++;
    }
    return [implode(', ', $holders), $params];
}

/**
 * @return array<string, mixed>
 */
function create_project(PDO $db, string $name, string $directory, string $baseBranch, string $checkoutSkill, string $prefix, bool $copyStaticKnowledge = false, string $cypressDirectory = ''): array
{
    $fields = clean_project_fields($name, $directory, $baseBranch, $checkoutSkill, $prefix, $cypressDirectory);
    $now = gmdate('c');
    $stmt = $db->prepare(
        'INSERT INTO projects (name, directory, base_branch, checkout_skill, key_prefix, cypress_directory, created_at, updated_at)
         VALUES (:name, :directory, :base, :skill, :prefix, :cypress, :created, :updated)'
    );
    $stmt->execute([
        'name' => $fields['name'],
        'directory' => $fields['directory'],
        'base' => $fields['base_branch'],
        'skill' => $fields['checkout_skill'],
        'prefix' => $fields['key_prefix'],
        'cypress' => $fields['cypress_directory'],
        'created' => $now,
        'updated' => $now,
    ]);
    $id = (int) $db->lastInsertId();
    seed_project_documents($db, $id, $copyStaticKnowledge);
    $project = project_by_id($db, $id);
    if ($project === null) {
        throw new RuntimeException('Could not create the project.');
    }
    materialize_project_documents($db, $id);
    return $project;
}

/** $cypressDirectory null keeps the stored value, so callers that do not know the field do not clear it. */
function update_project(PDO $db, int $id, string $name, string $directory, string $baseBranch, string $checkoutSkill, string $prefix, ?string $cypressDirectory = null): void
{
    $existing = project_by_id($db, $id);
    if ($existing === null) {
        throw new InvalidArgumentException('That project does not exist.');
    }
    $fields = clean_project_fields($name, $directory, $baseBranch, $checkoutSkill, $prefix, $cypressDirectory ?? (string) ($existing['cypress_directory'] ?? ''));
    $stmt = $db->prepare(
        'UPDATE projects SET name = :name, directory = :directory, base_branch = :base, checkout_skill = :skill,
            key_prefix = :prefix, cypress_directory = :cypress, updated_at = :updated
         WHERE id = :id'
    );
    $stmt->execute([
        'name' => $fields['name'],
        'directory' => $fields['directory'],
        'base' => $fields['base_branch'],
        'skill' => $fields['checkout_skill'],
        'prefix' => $fields['key_prefix'],
        'cypress' => $fields['cypress_directory'],
        'updated' => gmdate('c'),
        'id' => $id,
    ]);
}

function delete_project(PDO $db, int $id): void
{
    if (project_by_id($db, $id) === null) {
        throw new InvalidArgumentException('That project does not exist.');
    }
    $stmt = $db->prepare("SELECT COUNT(*) FROM tickets WHERE project_id = :id AND status = 'in_progress'");
    $stmt->execute(['id' => $id]);
    if ((int) $stmt->fetchColumn() > 0) {
        throw new InvalidArgumentException('A ticket on this project is in progress.');
    }
    $count = $db->prepare('SELECT COUNT(*) FROM tickets WHERE project_id = :id');
    $count->execute(['id' => $id]);
    if ((int) $count->fetchColumn() > 0) {
        throw new InvalidArgumentException('Delete the tickets on this project first.');
    }
    $db->prepare('DELETE FROM project_documents WHERE project_id = :id')->execute(['id' => $id]);
    $db->prepare('DELETE FROM project_styles WHERE project_id = :id')->execute(['id' => $id]);
    $db->prepare('DELETE FROM epics WHERE project_id = :id')->execute(['id' => $id]);
    $db->prepare('DELETE FROM work_item_meta WHERE project_id = :id')->execute(['id' => $id]);
    $db->prepare('DELETE FROM projects WHERE id = :id')->execute(['id' => $id]);
    $dir = project_storage_dir($id);
    if (is_dir($dir)) {
        foreach (['skills', 'knowledge'] as $role) {
            foreach (glob($dir . '/' . $role . '/*.md') ?: [] as $file) {
                if (is_file($file)) {
                    unlink($file);
                }
            }
        }
        if (is_file(project_style_path($id))) {
            unlink(project_style_path($id));
        }
    }
}

/** @return array{name:string,directory:string,base_branch:string,checkout_skill:string,key_prefix:string,cypress_directory:string} */
function clean_project_fields(string $name, string $directory, string $baseBranch, string $checkoutSkill, string $prefix, string $cypressDirectory = ''): array
{
    $name = trim(preg_replace('/\s+/', ' ', $name) ?? $name);
    if ($name === '' || text_length($name) > 80) {
        throw new InvalidArgumentException('A project needs a name of 1 to 80 characters.');
    }
    $directory = trim($directory);
    if ($directory !== '') {
        if (!is_dir($directory)) {
            throw new InvalidArgumentException('The project directory was not found.');
        }
        $real = realpath($directory);
        if ($real === false || !is_dir($real)) {
            throw new InvalidArgumentException('The project directory was not found.');
        }
        $directory = $real;
    }
    $baseBranch = trim($baseBranch);
    if ($baseBranch === '') {
        $baseBranch = 'main';
    }
    if (preg_match('/\A[A-Za-z0-9._\/-]{1,100}\z/', $baseBranch) !== 1) {
        throw new InvalidArgumentException('The base branch must be a branch name.');
    }
    $checkoutSkill = trim($checkoutSkill);
    if ($checkoutSkill !== '' && (str_contains($checkoutSkill, '..') || str_starts_with($checkoutSkill, '/') || preg_match('/\A[A-Za-z0-9._\/-]{1,160}\z/', $checkoutSkill) !== 1)) {
        throw new InvalidArgumentException('The checkout skill must be a path inside the project directory, or empty.');
    }
    $prefix = trim($prefix);
    if ($prefix === '') {
        $prefix = 'T';
    }
    if (!ticket_prefix_ok($prefix)) {
        throw new InvalidArgumentException('Ticket prefix must start with a letter and use only letters and digits.');
    }
    $cypressDirectory = trim($cypressDirectory);
    if ($cypressDirectory !== '') {
        $realCypress = is_dir($cypressDirectory) ? realpath($cypressDirectory) : false;
        if ($realCypress === false || !is_dir($realCypress)) {
            throw new InvalidArgumentException('The Cypress tests directory was not found.');
        }
        if ($directory !== '' && ($realCypress === $directory || str_starts_with($realCypress, rtrim($directory, '/') . '/'))) {
            throw new InvalidArgumentException('The Cypress tests directory must be outside the project directory.');
        }
        $cypressDirectory = $realCypress;
    }
    return [
        'name' => $name,
        'directory' => $directory,
        'base_branch' => $baseBranch,
        'checkout_skill' => $checkoutSkill,
        'key_prefix' => $prefix,
        'cypress_directory' => $cypressDirectory,
    ];
}

function seed_project_documents(PDO $db, int $projectId, bool $copyStaticKnowledge): void
{
    $root = dirname(__DIR__);
    $skill = is_file($root . '/docs/skill.md') ? (string) file_get_contents($root . '/docs/skill.md') : "Branch name is the ticket key. Open one pull request and report with report.php.\n";
    save_project_document($db, $projectId, 0, 'skill', 'Ticket skill', $skill);
    if ($copyStaticKnowledge) {
        if (is_file($root . '/docs/project-plan.md')) {
            save_project_document($db, $projectId, 0, 'knowledge', 'Project plan', (string) file_get_contents($root . '/docs/project-plan.md'));
        }
        if (is_file($root . '/docs/big-picture.md')) {
            save_project_document($db, $projectId, 0, 'knowledge', 'Big picture', (string) file_get_contents($root . '/docs/big-picture.md'));
        }
        return;
    }
    save_project_document($db, $projectId, 0, 'knowledge', 'Big picture', "What this project is, how it is built, and the words it uses.\n");
}

/** @return list<array<string, mixed>> */
function list_project_documents(PDO $db, int $projectId, string $role = ''): array
{
    $sql = 'SELECT * FROM project_documents WHERE project_id = :project';
    $params = ['project' => $projectId];
    if ($role !== '') {
        $sql .= ' AND role = :role';
        $params['role'] = $role;
    }
    $sql .= ' ORDER BY sort_order ASC, id ASC';
    $stmt = $db->prepare($sql);
    $stmt->execute($params);
    return $stmt->fetchAll();
}

function save_project_document(PDO $db, int $projectId, int $id, string $role, string $title, string $body): int
{
    if (project_by_id($db, $projectId) === null) {
        throw new InvalidArgumentException('That project does not exist.');
    }
    if ($role !== 'skill' && $role !== 'knowledge') {
        throw new InvalidArgumentException('A document is a skill or knowledge.');
    }
    $title = trim(preg_replace('/\s+/', ' ', $title) ?? $title);
    if ($title === '' || text_length($title) > 120) {
        throw new InvalidArgumentException('A document needs a title of 1 to 120 characters.');
    }
    $body = str_replace("\r\n", "\n", $body);
    if (text_length($body) > 400000) {
        throw new InvalidArgumentException('A document must be 400000 characters or fewer.');
    }
    $now = gmdate('c');
    if ($id > 0) {
        $stmt = $db->prepare(
            'UPDATE project_documents SET role = :role, title = :title, body = :body, updated_at = :updated
             WHERE id = :id AND project_id = :project'
        );
        $stmt->execute([
            'role' => $role,
            'title' => $title,
            'body' => $body,
            'updated' => $now,
            'id' => $id,
            'project' => $projectId,
        ]);
        if ($stmt->rowCount() !== 1) {
            $check = $db->prepare('SELECT id FROM project_documents WHERE id = :id AND project_id = :project');
            $check->execute(['id' => $id, 'project' => $projectId]);
            if ($check->fetchColumn() === false) {
                throw new InvalidArgumentException('That document does not exist.');
            }
        }
    } else {
        $sort = (int) $db->query('SELECT COALESCE(MAX(sort_order), -1) + 1 FROM project_documents WHERE project_id = ' . $projectId)->fetchColumn();
        $stmt = $db->prepare(
            'INSERT INTO project_documents (project_id, role, title, body, sort_order, updated_at)
             VALUES (:project, :role, :title, :body, :sort, :updated)'
        );
        $stmt->execute([
            'project' => $projectId,
            'role' => $role,
            'title' => $title,
            'body' => $body,
            'sort' => $sort,
            'updated' => $now,
        ]);
        $id = (int) $db->lastInsertId();
    }
    materialize_project_documents($db, $projectId);
    return $id;
}

function delete_project_document(PDO $db, int $projectId, int $id): void
{
    $stmt = $db->prepare('DELETE FROM project_documents WHERE id = :id AND project_id = :project');
    $stmt->execute(['id' => $id, 'project' => $projectId]);
    if ($stmt->rowCount() !== 1) {
        throw new InvalidArgumentException('That document does not exist.');
    }
    foreach (['skills', 'knowledge'] as $role) {
        $path = project_document_path($projectId, $id, $role);
        if (is_file($path)) {
            unlink($path);
        }
    }
}

function project_storage_dir(int $projectId): string
{
    $override = getenv('PROJECT_STORAGE');
    $base = is_string($override) && $override !== '' ? $override : dirname(__DIR__) . '/data/projects';
    return rtrim($base, '/') . '/' . $projectId;
}

function project_document_path(int $projectId, int $id, string $role): string
{
    $folder = $role === 'knowledge' ? 'knowledge' : 'skills';
    return project_storage_dir($projectId) . '/' . $folder . '/' . $id . '.md';
}

/**
 * Write the project's skills and knowledge where the agent can read them.
 *
 * @return list<array{role:string,title:string,path:string}>
 */
function materialize_project_documents(PDO $db, int $projectId): array
{
    $written = [];
    $keep = ['skills' => [], 'knowledge' => []];
    foreach (list_project_documents($db, $projectId) as $doc) {
        $role = (string) $doc['role'] === 'knowledge' ? 'knowledge' : 'skills';
        $path = project_document_path($projectId, (int) $doc['id'], $role);
        $dir = dirname($path);
        if (!is_dir($dir) && !mkdir($dir, 0700, true) && !is_dir($dir)) {
            throw new RuntimeException('Could not store the project documents.');
        }
        if (file_put_contents($path, (string) $doc['body']) === false) {
            throw new RuntimeException('Could not store the project documents.');
        }
        $keep[$role][(string) $doc['id']] = true;
        $written[] = [
            'role' => $role === 'knowledge' ? 'knowledge' : 'skill',
            'title' => (string) $doc['title'],
            'path' => $path,
        ];
    }
    $root = project_storage_dir($projectId);
    foreach (['skills', 'knowledge'] as $role) {
        foreach (glob($root . '/' . $role . '/*.md') ?: [] as $file) {
            $id = basename($file, '.md');
            if (!isset($keep[$role][$id]) && is_file($file)) {
                unlink($file);
            }
        }
    }
    return $written;
}

/** The project's style page, or '' when it has none. It is optional. */
function project_style(PDO $db, int $projectId): string
{
    $stmt = $db->prepare('SELECT body FROM project_styles WHERE project_id = :project');
    $stmt->execute(['project' => $projectId]);
    $body = $stmt->fetchColumn();
    return is_string($body) ? $body : '';
}

function project_style_path(int $projectId): string
{
    return project_storage_dir($projectId) . '/style/style.html';
}

/** Save the style page. An empty body removes it. */
function save_project_style(PDO $db, int $projectId, string $body): void
{
    if (project_by_id($db, $projectId) === null) {
        throw new InvalidArgumentException('That project does not exist.');
    }
    $body = str_replace("\r\n", "\n", $body);
    if (trim($body) === '') {
        $db->prepare('DELETE FROM project_styles WHERE project_id = :project')->execute(['project' => $projectId]);
    } else {
        if (strlen($body) > 2000000) {
            throw new InvalidArgumentException('The style page must be 2 MB or smaller. Link large images instead of embedding them.');
        }
        $db->prepare(
            'INSERT INTO project_styles (project_id, body, updated_at) VALUES (:project, :body, :updated)
             ON CONFLICT(project_id) DO UPDATE SET body = excluded.body, updated_at = excluded.updated_at'
        )->execute(['project' => $projectId, 'body' => $body, 'updated' => gmdate('c')]);
    }
    materialize_project_style($db, $projectId);
}

/** Write the style page where the agent can read it. Returns its path, or '' when the project has none. */
function materialize_project_style(PDO $db, int $projectId): string
{
    $path = project_style_path($projectId);
    $body = project_style($db, $projectId);
    if ($body === '') {
        if (is_file($path)) {
            unlink($path);
        }
        return '';
    }
    $dir = dirname($path);
    if (!is_dir($dir) && !mkdir($dir, 0700, true) && !is_dir($dir)) {
        throw new RuntimeException('Could not store the style page.');
    }
    if (file_put_contents($path, $body) === false) {
        throw new RuntimeException('Could not store the style page.');
    }
    return $path;
}

/** Agent settings for one project. Skills and knowledge are files, not the app's fixed docs. */
function agent_config_for_project(PDO $db, array $project): array
{
    $root = dirname(__DIR__);
    $documents = materialize_project_documents($db, (int) $project['id']);
    $skillPath = $root . '/docs/skill.md';
    foreach ($documents as $doc) {
        if ($doc['role'] === 'skill') {
            $skillPath = $doc['path'];
            break;
        }
    }
    $agent = getenv('AGENT_BIN');
    return [
        'agent_bin' => is_string($agent) && $agent !== '' ? $agent : 'agent',
        'php_binary' => PHP_BINARY,
        'app_root' => $root,
        'repo_path' => (string) $project['directory'],
        'base_branch' => (string) $project['base_branch'],
        'skill_path' => $skillPath,
        'project_skill' => (string) $project['checkout_skill'],
        'cypress_path' => (string) ($project['cypress_directory'] ?? ''),
        'style_path' => materialize_project_style($db, (int) $project['id']),
        'skill_template' => $root . '/templates/project-skill/SKILL.md',
        'plan_path' => '',
        'big_picture_path' => '',
        'documents' => $documents,
        'log_path' => $root . '/data/agent.log',
        'pid_path' => $root . '/data/agent.pid',
        'auto_approve' => project_auto_approve($project),
    ];
}
