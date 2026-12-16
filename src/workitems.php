<?php

declare(strict_types=1);

/*
 * Work items: tickets imported from a backlog JSON file (see docs/spec.md, "Work items").
 * A work item ticket uses the work item id as its key (for example WI-007) and keeps the
 * full item as JSON in tickets.spec. Epics are stored for reference and display only.
 * Dependencies gate the claim: a work item runs only when every item it depends on is done.
 */

function migrate_work_items(PDO $db): void
{
    $columns = [];
    foreach ($db->query('PRAGMA table_info(tickets)')->fetchAll(PDO::FETCH_ASSOC) as $col) {
        $columns[(string) $col['name']] = true;
    }
    $add = [
        'work_item_id' => 'TEXT NOT NULL DEFAULT ""',
        'epic' => 'TEXT NOT NULL DEFAULT ""',
        'phase' => 'INTEGER',
        'priority' => 'TEXT NOT NULL DEFAULT ""',
        'estimate_days' => 'REAL',
        'depends_on' => 'TEXT NOT NULL DEFAULT ""',
        'sort_order' => 'INTEGER',
        'queue_order' => 'INTEGER',
        'spec' => 'TEXT NOT NULL DEFAULT ""',
    ];
    foreach ($add as $name => $ddl) {
        if (!isset($columns[$name])) {
            $db->exec('ALTER TABLE tickets ADD COLUMN ' . $name . ' ' . $ddl);
        }
    }
    $db->exec(
        'CREATE TABLE IF NOT EXISTS epics (
            epic_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT "",
            sort_order INTEGER NOT NULL DEFAULT 0
        )'
    );
    $db->exec(
        'CREATE TABLE IF NOT EXISTS work_item_meta (
            meta_key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )'
    );
}

function work_item_id_ok(string $id): bool
{
    return preg_match('/\AWI-\d{3,}\z/', $id) === 1;
}

function epic_id_ok(string $id): bool
{
    return preg_match('/\A[A-Za-z][A-Za-z0-9_-]{0,19}\z/', $id) === 1;
}

/** True when the value is a list of non-empty strings. */
function string_list_ok(mixed $value): bool
{
    if (!is_array($value) || !array_is_list($value)) {
        return false;
    }
    foreach ($value as $entry) {
        if (!is_string($entry) || trim($entry) === '') {
            return false;
        }
    }
    return true;
}

/**
 * Check a decoded work items document. Empty means it can be imported.
 *
 * @param array<string, mixed> $doc
 * @return string[]
 */
/** A requirement id such as FR-REG-04, NFR-SEC-01 or TR-01. */
function requirement_id_ok(string $id): bool
{
    return preg_match('/\A[A-Z][A-Z0-9]{0,9}(?:-[A-Z0-9]{1,10}){1,3}\z/', $id) === 1;
}

/**
 * The document's requirement catalogue: id => {text, kind, priority, source}. Empty when the document has none.
 *
 * @return array<string, array<string, string>>
 */
function work_items_requirements(array $doc): array
{
    $out = [];
    $catalogue = $doc['requirements'] ?? [];
    if (!is_array($catalogue) || array_is_list($catalogue)) {
        return [];
    }
    foreach ($catalogue as $id => $req) {
        if (!is_array($req)) {
            continue;
        }
        $out[(string) $id] = [
            'text' => trim((string) ($req['text'] ?? '')),
            'kind' => trim((string) ($req['kind'] ?? '')),
            'priority' => trim((string) ($req['priority'] ?? '')),
            'source' => trim((string) ($req['source'] ?? '')),
        ];
    }
    return $out;
}

/** @return list<string> The requirement ids a work item delivers. */
function item_requirement_ids(array $spec): array
{
    $ids = [];
    foreach (is_array($spec['requirements'] ?? null) ? $spec['requirements'] : [] as $id) {
        if (is_string($id) && $id !== '') {
            $ids[] = $id;
        }
    }
    return $ids;
}

/** @return list<string> The requirement ids an acceptance criterion proves. */
function criterion_covers(array $ac): array
{
    $ids = [];
    foreach (is_array($ac['covers'] ?? null) ? $ac['covers'] : [] as $id) {
        if (is_string($id) && $id !== '') {
            $ids[] = $id;
        }
    }
    return $ids;
}

function work_items_problems(array $doc): array
{
    $problems = [];
    $catalogue = [];
    if (isset($doc['requirements'])) {
        if (!is_array($doc['requirements']) || (array_is_list($doc['requirements']) && $doc['requirements'] !== [])) {
            $problems[] = 'requirements must be an object of requirement id to requirement.';
        } else {
            foreach ($doc['requirements'] as $rid => $req) {
                $rid = (string) $rid;
                if (!requirement_id_ok($rid)) {
                    $problems[] = 'Requirement ' . $rid . ' needs an id like FR-REG-04.';
                } elseif (!is_array($req) || !is_string($req['text'] ?? null) || trim($req['text']) === '') {
                    $problems[] = 'Requirement ' . $rid . ' needs a text.';
                }
                $catalogue[$rid] = true;
            }
        }
    }
    $epicIds = [];
    $epics = $doc['epics'] ?? [];
    if (!is_array($epics) || !array_is_list($epics)) {
        $problems[] = 'epics must be a list.';
        $epics = [];
    }
    foreach ($epics as $n => $epic) {
        $id = is_array($epic) ? (string) ($epic['id'] ?? '') : '';
        if (!epic_id_ok($id)) {
            $problems[] = 'Epic #' . ($n + 1) . ' needs an id of letters, digits, _ or - (max 20).';
            continue;
        }
        if (isset($epicIds[$id])) {
            $problems[] = 'Epic ' . $id . ' is listed twice.';
        }
        if (trim((string) ($epic['name'] ?? '')) === '') {
            $problems[] = 'Epic ' . $id . ' needs a name.';
        }
        $epicIds[$id] = true;
    }

    if (isset($doc['tech_stack']) && (!is_array($doc['tech_stack']) || !is_array($doc['tech_stack']['choices'] ?? null))) {
        $problems[] = 'tech_stack must be an object with a choices list.';
    }
    if (isset($doc['overview']) && (!is_array($doc['overview']) || (array_is_list($doc['overview']) && $doc['overview'] !== []))) {
        $problems[] = 'overview must be an object.';
    }
    $glossary = $doc['glossary'] ?? [];
    if (!is_array($glossary) || !array_is_list($glossary)) {
        $problems[] = 'glossary must be a list.';
    } else {
        foreach ($glossary as $n => $entry) {
            if (!is_array($entry) || trim((string) ($entry['term'] ?? '')) === '' || trim((string) ($entry['definition'] ?? '')) === '') {
                $problems[] = 'Glossary entry #' . ($n + 1) . ' needs a term and a definition.';
            }
        }
    }

    $items = $doc['work_items'] ?? null;
    if (!is_array($items) || !array_is_list($items) || $items === []) {
        $problems[] = 'work_items must be a non-empty list.';
        return $problems;
    }
    $ids = [];
    foreach ($items as $item) {
        if (is_array($item) && is_string($item['id'] ?? null)) {
            $ids[$item['id']] = ($ids[$item['id']] ?? 0) + 1;
        }
    }
    foreach ($items as $n => $item) {
        if (!is_array($item)) {
            $problems[] = 'Work item #' . ($n + 1) . ' is not an object.';
            continue;
        }
        $id = (string) ($item['id'] ?? '');
        $label = work_item_id_ok($id) ? $id : 'Work item #' . ($n + 1);
        if (!work_item_id_ok($id)) {
            $problems[] = $label . ' needs an id like WI-001.';
        } elseif (($ids[$id] ?? 0) > 1) {
            $problems[] = $id . ' is listed more than once.';
        }
        $title = trim((string) ($item['title'] ?? ''));
        if ($title === '' || text_length($title) > 250) {
            $problems[] = $label . ' needs a title of 1 to 250 characters.';
        }
        if (text_length(trim((string) ($item['description'] ?? ''))) > 8000) {
            $problems[] = $label . ' description must be 8000 characters or fewer.';
        }
        $epic = (string) ($item['epic'] ?? '');
        if ($epic !== '' && $epicIds !== [] && !isset($epicIds[$epic])) {
            $problems[] = $label . ' names unknown epic ' . $epic . '.';
        }
        if (isset($item['phase']) && (!is_int($item['phase']) || $item['phase'] < 0)) {
            $problems[] = $label . ' phase must be a whole number of 0 or more.';
        }
        if (isset($item['estimate_days']) && !is_int($item['estimate_days']) && !is_float($item['estimate_days'])) {
            $problems[] = $label . ' estimate_days must be a number.';
        }
        $deps = $item['depends_on'] ?? [];
        if (!is_array($deps) || !array_is_list($deps)) {
            $problems[] = $label . ' depends_on must be a list.';
            $deps = [];
        }
        foreach ($deps as $dep) {
            if (!is_string($dep) || !isset($ids[$dep])) {
                $problems[] = $label . ' depends on unknown item ' . (is_string($dep) ? $dep : '?') . '.';
            } elseif ($dep === $id) {
                $problems[] = $label . ' depends on itself.';
            }
        }
        $itemReqs = [];
        if (isset($item['requirements'])) {
            if (!string_list_ok($item['requirements']) && $item['requirements'] !== []) {
                $problems[] = $label . ' requirements must be a list of requirement ids.';
            } else {
                foreach ($item['requirements'] as $rid) {
                    if (!requirement_id_ok($rid)) {
                        $problems[] = $label . ' requirement ' . $rid . ' is not a requirement id.';
                    } elseif ($catalogue !== [] && !isset($catalogue[$rid])) {
                        $problems[] = $label . ' names requirement ' . $rid . ', which is not in the requirements list.';
                    } elseif (isset($itemReqs[$rid])) {
                        $problems[] = $label . ' lists requirement ' . $rid . ' twice.';
                    }
                    $itemReqs[$rid] = true;
                }
            }
        }
        $criteria = $item['acceptance_criteria'] ?? null;
        if (!is_array($criteria) || !array_is_list($criteria) || $criteria === []) {
            $problems[] = $label . ' needs at least one acceptance criterion.';
            $criteria = [];
        }
        $acIds = [];
        foreach ($criteria as $c => $ac) {
            $acLabel = $label . ' criterion #' . ($c + 1);
            if (!is_array($ac)) {
                $problems[] = $acLabel . ' is not an object.';
                continue;
            }
            $acId = (string) ($ac['id'] ?? '');
            if (preg_match('/\AAC-\d+\z/', $acId) !== 1) {
                $problems[] = $acLabel . ' needs an id like AC-1.';
            } elseif (isset($acIds[$acId])) {
                $problems[] = $label . ' lists ' . $acId . ' twice.';
            }
            $acIds[$acId] = true;
            foreach (['criterion', 'verification', 'threshold'] as $field) {
                if (!is_string($ac[$field] ?? null) || trim($ac[$field]) === '') {
                    $problems[] = $acLabel . ' needs a ' . $field . '.';
                }
            }
            if (isset($ac['covers'])) {
                if (!string_list_ok($ac['covers']) && $ac['covers'] !== []) {
                    $problems[] = $acLabel . ' covers must be a list of requirement ids.';
                } else {
                    foreach ($ac['covers'] as $rid) {
                        if (!isset($itemReqs[$rid])) {
                            $problems[] = $label . ' ' . $acId . ' covers ' . $rid . ', which is not one of the item\'s requirements.';
                        }
                    }
                }
            }
        }
        if (isset($item['context'])) {
            $context = $item['context'];
            if (!is_array($context) || array_is_list($context) && $context !== []) {
                $problems[] = $label . ' context must be an object.';
            } else {
                foreach (['short_name', 'why', 'provides'] as $field) {
                    if (isset($context[$field]) && !is_string($context[$field])) {
                        $problems[] = $label . ' context.' . $field . ' must be text.';
                    }
                }
                if (isset($context['terms']) && !string_list_ok($context['terms'])) {
                    $problems[] = $label . ' context.terms must be a list of terms.';
                }
            }
        }
        if (isset($item['goal']) && !is_string($item['goal'])) {
            $problems[] = $label . ' goal must be text.';
        }
        foreach (['decisions', 'done_looks_like', 'human_checks'] as $field) {
            if (isset($item[$field]) && !string_list_ok($item[$field]) && $item[$field] !== []) {
                $problems[] = $label . ' ' . $field . ' must be a list of text.';
            }
        }
        if (isset($item['definition_of_done']) && !is_array($item['definition_of_done'])) {
            $problems[] = $label . ' definition_of_done must be a list.';
        }
    }
    if ($problems === []) {
        $cycle = work_item_cycle($items);
        if ($cycle !== null) {
            $problems[] = 'Dependency cycle: ' . implode(' -> ', $cycle) . '.';
        }
    }
    return $problems;
}

/**
 * @param list<array<string, mixed>> $items
 * @return list<string>|null The cycle path, or null when there is none.
 */
function work_item_cycle(array $items): ?array
{
    $deps = [];
    foreach ($items as $item) {
        $deps[(string) $item['id']] = array_values(array_map('strval', $item['depends_on'] ?? []));
    }
    $state = [];
    $path = [];
    $visit = function (string $id) use (&$visit, &$state, &$path, $deps): ?array {
        if (($state[$id] ?? 0) === 1) {
            $start = array_search($id, $path, true);
            return array_merge(array_slice($path, (int) $start), [$id]);
        }
        if (($state[$id] ?? 0) === 2) {
            return null;
        }
        $state[$id] = 1;
        $path[] = $id;
        foreach ($deps[$id] ?? [] as $dep) {
            $found = $visit($dep);
            if ($found !== null) {
                return $found;
            }
        }
        array_pop($path);
        $state[$id] = 2;
        return null;
    };
    foreach (array_keys($deps) as $id) {
        $found = $visit((string) $id);
        if ($found !== null) {
            return $found;
        }
    }
    return null;
}

/** @return array<string, mixed> */
function parse_work_items_json(string $json): array
{
    try {
        $doc = json_decode($json, true, 64, JSON_THROW_ON_ERROR);
    } catch (JsonException $e) {
        throw new InvalidArgumentException('The work items file is not valid JSON: ' . $e->getMessage());
    }
    if (!is_array($doc)) {
        throw new InvalidArgumentException('The work items file must be a JSON object.');
    }
    $problems = work_items_problems($doc);
    if ($problems !== []) {
        $shown = array_slice($problems, 0, 20);
        $more = count($problems) > 20 ? ' (and ' . (count($problems) - 20) . ' more)' : '';
        throw new InvalidArgumentException('The work items file was not imported. ' . implode(' ', $shown) . $more);
    }
    return $doc;
}

/**
 * Create or refresh work item tickets from a checked document. One transaction.
 * New items become todo. Items that are todo or need_help get the new content and keep their status.
 * Items that are in_progress, in_review, or done are left alone. Nothing is deleted.
 *
 * @param array<string, mixed> $doc
 * @return array{created:list<string>,updated:list<string>,unchanged:list<string>,skipped:array<string,string>,missing:list<string>,epics:int}
 */
function import_work_items(PDO $db, array $doc, int $projectId = 0): array
{
    $problems = work_items_problems($doc);
    if ($problems !== []) {
        throw new InvalidArgumentException(implode(' ', array_slice($problems, 0, 20)));
    }
    $result = ['created' => [], 'updated' => [], 'unchanged' => [], 'skipped' => [], 'missing' => [], 'epics' => 0];
    $now = gmdate('c');
    $db->exec('BEGIN IMMEDIATE');
    try {
        $epicStmt = $db->prepare(
            'INSERT INTO epics (project_id, epic_id, name, description, sort_order) VALUES (:project, :id, :name, :description, :sort)
             ON CONFLICT(project_id, epic_id) DO UPDATE SET name = excluded.name, description = excluded.description, sort_order = excluded.sort_order'
        );
        foreach (array_values($doc['epics'] ?? []) as $n => $epic) {
            $epicStmt->execute([
                'project' => $projectId,
                'id' => (string) $epic['id'],
                'name' => trim((string) $epic['name']),
                'description' => trim((string) ($epic['description'] ?? '')),
                'sort' => $n,
            ]);
            $result['epics']++;
        }

        $meta = [
            'project' => (string) ($doc['project'] ?? ''),
            'version' => (string) ($doc['version'] ?? ''),
            'conventions' => json_encode($doc['conventions'] ?? new stdClass(), JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE),
            'global_definition_of_done' => json_encode(array_values($doc['global_definition_of_done'] ?? []), JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE),
            'glossary' => json_encode(array_values($doc['glossary'] ?? []), JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE),
            'overview' => json_encode($doc['overview'] ?? new stdClass(), JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE),
            'tech_stack' => json_encode($doc['tech_stack'] ?? new stdClass(), JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE),
            'requirements' => json_encode(merge_imported_requirements(work_items_requirements($doc), requirement_catalogue($db, $projectId)) ?: new stdClass(), JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE),
            'imported_at' => $now,
        ];
        $metaStmt = $db->prepare(
            'INSERT INTO work_item_meta (project_id, meta_key, value) VALUES (:project, :k, :v)
             ON CONFLICT(project_id, meta_key) DO UPDATE SET value = excluded.value'
        );
        foreach ($meta as $k => $v) {
            $metaStmt->execute(['project' => $projectId, 'k' => $k, 'v' => (string) $v]);
        }

        $find = $db->prepare('SELECT status, spec, summary, description FROM tickets WHERE ticket_key = :key AND project_id = :project');
        $elsewhere = $db->prepare('SELECT project_id FROM tickets WHERE ticket_key = :key AND project_id != :project');
        $insert = $db->prepare(
            'INSERT INTO tickets (
                ticket_key, summary, description, status, help_note, pr_urls, evidence, created_at, updated_at, project_id,
                work_item_id, epic, phase, priority, estimate_days, depends_on, sort_order, spec
            ) VALUES (
                :key, :summary, :description, "todo", "", "", "", :now, :now, :project,
                :key, :epic, :phase, :priority, :estimate, :depends, :sort, :spec
            )'
        );
        $update = $db->prepare(
            'UPDATE tickets SET summary = :summary, description = :description, updated_at = :now,
                work_item_id = :key, epic = :epic, phase = :phase, priority = :priority, estimate_days = :estimate,
                depends_on = :depends, sort_order = :sort, spec = :spec
             WHERE ticket_key = :key AND project_id = :project AND status IN ("todo", "need_help")'
        );
        $seen = [];
        foreach (array_values($doc['work_items']) as $n => $item) {
            $key = (string) $item['id'];
            $seen[$key] = true;
            $spec = json_encode($item, JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE | JSON_THROW_ON_ERROR);
            $fields = [
                'key' => $key,
                'summary' => trim(preg_replace('/\s+/', ' ', (string) $item['title']) ?? (string) $item['title']),
                'description' => trim((string) ($item['description'] ?? '')),
                'now' => $now,
                'epic' => (string) ($item['epic'] ?? ''),
                'phase' => isset($item['phase']) ? (int) $item['phase'] : null,
                'priority' => (string) ($item['priority'] ?? ''),
                'estimate' => isset($item['estimate_days']) ? (float) $item['estimate_days'] : null,
                'depends' => implode(',', array_map('strval', $item['depends_on'] ?? [])),
                'sort' => $n,
                'spec' => $spec,
                'project' => $projectId,
            ];
            $elsewhere->execute(['key' => $key, 'project' => $projectId]);
            if ($elsewhere->fetch(PDO::FETCH_ASSOC)) {
                throw new InvalidArgumentException($key . ' is already on another project.');
            }
            $find->execute(['key' => $key, 'project' => $projectId]);
            $existing = $find->fetch(PDO::FETCH_ASSOC);
            if (!$existing) {
                $insert->execute($fields);
                $result['created'][] = $key;
                continue;
            }
            $status = (string) $existing['status'];
            if ($status !== 'todo' && $status !== 'need_help') {
                $result['skipped'][$key] = $status;
                continue;
            }
            if ($existing['spec'] === $spec && $existing['summary'] === $fields['summary'] && $existing['description'] === $fields['description']) {
                $result['unchanged'][] = $key;
                continue;
            }
            $update->execute($fields);
            $result['updated'][] = $key;
        }
        $missingStmt = $db->prepare('SELECT ticket_key FROM tickets WHERE work_item_id != "" AND project_id = :project ORDER BY sort_order ASC');
        $missingStmt->execute(['project' => $projectId]);
        foreach ($missingStmt->fetchAll(PDO::FETCH_ASSOC) as $row) {
            if (!isset($seen[$row['ticket_key']])) {
                $result['missing'][] = (string) $row['ticket_key'];
            }
        }
        $db->exec('COMMIT');
    } catch (Throwable $e) {
        if ($db->inTransaction()) {
            $db->exec('ROLLBACK');
        }
        throw $e;
    }
    return $result;
}

function import_summary(array $result): string
{
    $parts = [
        count($result['created']) . ' created',
        count($result['updated']) . ' updated',
        count($result['unchanged']) . ' unchanged',
        count($result['skipped']) . ' left alone (in progress, in review, or done)',
        $result['epics'] . ' epics',
    ];
    $text = 'Imported work items: ' . implode(', ', $parts) . '.';
    if ($result['missing'] !== []) {
        $text .= ' Not in the file but still on the board: ' . implode(', ', $result['missing']) . '.';
    }
    return $text;
}

/** @return list<string> */
function ticket_dependencies(array $ticket): array
{
    $raw = trim((string) ($ticket['depends_on'] ?? ''));
    if ($raw === '') {
        return [];
    }
    return array_values(array_filter(array_map('trim', explode(',', $raw)), fn (string $d): bool => $d !== ''));
}

/**
 * Dependencies of $ticket that are not done, as key => status ('missing' when no such ticket).
 *
 * @param array<string, string> $statusByKey
 * @return array<string, string>
 */
function dependency_blockers(array $ticket, array $statusByKey): array
{
    $blockers = [];
    foreach (ticket_dependencies($ticket) as $dep) {
        $status = $statusByKey[$dep] ?? 'missing';
        if ($status !== 'done') {
            $blockers[$dep] = $status;
        }
    }
    return $blockers;
}

/** @return array<string, string> */
function ticket_status_map(PDO $db): array
{
    $map = [];
    foreach ($db->query('SELECT ticket_key, status FROM tickets')->fetchAll(PDO::FETCH_ASSOC) as $row) {
        $map[(string) $row['ticket_key']] = (string) $row['status'];
    }
    return $map;
}

/** @return array<string, array{epic_id:string,name:string,description:string}> */
function list_epics(PDO $db, int $projectId = 0): array
{
    $epics = [];
    $stmt = $db->prepare('SELECT epic_id, name, description FROM epics WHERE project_id = :project ORDER BY sort_order ASC, epic_id ASC');
    $stmt->execute(['project' => $projectId]);
    foreach ($stmt->fetchAll(PDO::FETCH_ASSOC) as $row) {
        $epics[(string) $row['epic_id']] = $row;
    }
    return $epics;
}

/** @return array<string, string> */
function work_item_meta(PDO $db, int $projectId = 0): array
{
    $meta = [];
    $stmt = $db->prepare('SELECT meta_key, value FROM work_item_meta WHERE project_id = :project');
    $stmt->execute(['project' => $projectId]);
    foreach ($stmt->fetchAll(PDO::FETCH_ASSOC) as $row) {
        $meta[(string) $row['meta_key']] = (string) $row['value'];
    }
    return $meta;
}

/** @return array<string, mixed>|null */
function ticket_spec(array $ticket): ?array
{
    $spec = (string) ($ticket['spec'] ?? '');
    if ($spec === '') {
        return null;
    }
    $decoded = json_decode($spec, true);
    return is_array($decoded) ? $decoded : null;
}

/** @return list<string> */
function ticket_acceptance_ids(array $ticket): array
{
    $spec = ticket_spec($ticket);
    $ids = [];
    foreach (($spec['acceptance_criteria'] ?? []) as $ac) {
        if (is_array($ac) && is_string($ac['id'] ?? null)) {
            $ids[] = $ac['id'];
        }
    }
    return $ids;
}

/**
 * Everything the agent needs about a work item: the item, its epic, and the backlog-wide rules.
 * Used to build the prompt. Pure, no database.
 *
 * @param array<string, mixed> $spec
 * @param array{epic_id:string,name:string,description:string}|null $epic
 * @param array<string, string> $meta
 */
function work_item_prompt_block(array $spec, ?array $epic, array $meta): string
{
    $lines = [];
    $id = (string) ($spec['id'] ?? '');
    $lines[] = "This ticket is work item {$id} from the backlog" . (($meta['project'] ?? '') !== '' ? ' of ' . $meta['project'] : '') . '.';
    if ($epic !== null) {
        $lines[] = 'Epic (for reference only, it does not change what to build): ' . $epic['epic_id'] . ' ' . $epic['name']
            . ($epic['description'] !== '' ? ' - ' . $epic['description'] : '');
    }
    $facts = [];
    if (isset($spec['phase'])) {
        $facts[] = 'phase ' . (int) $spec['phase'];
    }
    if (($spec['priority'] ?? '') !== '') {
        $facts[] = 'priority ' . (string) $spec['priority'];
    }
    if (isset($spec['estimate_days'])) {
        $facts[] = 'estimate ' . $spec['estimate_days'] . ' days';
    }
    if ($facts !== []) {
        $lines[] = ucfirst(implode(', ', $facts)) . '.';
    }
    if (is_string($spec['goal'] ?? null) && $spec['goal'] !== '') {
        $lines[] = '';
        $lines[] = 'Goal (what exists when this ticket is done): ' . $spec['goal'];
    }
    $context = is_array($spec['context'] ?? null) ? $spec['context'] : [];
    if (($context['why'] ?? '') !== '') {
        $lines[] = '';
        $lines[] = 'Why this item exists: ' . $context['why'];
    }
    if (($context['provides'] ?? '') !== '') {
        $lines[] = 'What it must hand to later items: ' . $context['provides'];
    }
    $builds = is_array($context['builds_on'] ?? null) ? $context['builds_on'] : [];
    if ($builds !== []) {
        $lines[] = '';
        $lines[] = 'Builds on (these items are done; use what they provide instead of rebuilding it):';
        foreach ($builds as $b) {
            if (is_array($b)) {
                $lines[] = '- ' . ($b['id'] ?? '') . ' ' . ($b['title'] ?? '') . ': ' . ($b['provides'] ?? '');
            }
        }
    } else {
        $deps = $spec['depends_on'] ?? [];
        if (is_array($deps) && $deps !== []) {
            $lines[] = 'Depends on (all done): ' . implode(', ', $deps) . '.';
        }
    }
    $needed = is_array($context['needed_by'] ?? null) ? $context['needed_by'] : [];
    if ($needed !== []) {
        $lines[] = '';
        $lines[] = 'Needed by (later items that rely on this one, so keep its interfaces usable by them):';
        foreach ($needed as $u) {
            if (is_array($u)) {
                $lines[] = '- ' . ($u['id'] ?? '') . ' ' . ($u['title'] ?? '');
            }
        }
    }
    $terms = is_array($context['terms'] ?? null) ? $context['terms'] : [];
    $glossary = json_decode($meta['glossary'] ?? '[]', true);
    if ($terms !== [] && is_array($glossary)) {
        $defs = [];
        foreach ($glossary as $entry) {
            if (is_array($entry) && in_array($entry['term'] ?? null, $terms, true)) {
                $defs[] = $entry['term'] . ': ' . ($entry['definition'] ?? '');
            }
        }
        if ($defs !== []) {
            $lines[] = '';
            $lines[] = 'Terms used in this item:';
            foreach ($defs as $def) {
                $lines[] = '- ' . $def;
            }
        }
    }
    $list = function (string $title, mixed $values) use (&$lines): void {
        if (!is_array($values) || $values === []) {
            return;
        }
        $lines[] = '';
        $lines[] = $title . ':';
        foreach ($values as $value) {
            $lines[] = '- ' . (is_string($value) ? $value : json_encode($value, JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE));
        }
    };
    $reqIds = item_requirement_ids($spec);
    if ($reqIds !== []) {
        $catalogue = json_decode($meta['requirements'] ?? '{}', true);
        $catalogue = is_array($catalogue) ? $catalogue : [];
        $lines[] = '';
        $lines[] = 'Requirements this item delivers, from the specification. Build each one completely; the acceptance criteria below say how each is proved:';
        foreach ($reqIds as $rid) {
            $text = is_array($catalogue[$rid] ?? null) ? (string) ($catalogue[$rid]['text'] ?? '') : '';
            $lines[] = '- ' . $rid . ($text !== '' ? ': ' . $text : '');
        }
        $lines[] = 'The pull request body must have a `## Requirements` section that names every requirement ('
            . implode(', ', $reqIds) . ') and says how it is met and which criterion proves it. report.php refuses done without it.';
    }
    $list('Decisions already made (follow them; if one cannot work, stop with need_help and say why instead of choosing something else)', $spec['decisions'] ?? []);
    $list('In scope', $spec['scope']['in'] ?? []);
    $list('Out of scope (do not build)', $spec['scope']['out'] ?? []);
    $list('Deliverables', $spec['deliverables'] ?? []);
    $list('Agent tools this item registers', $spec['registers_tools'] ?? []);
    $list('Persisted entities this item adds', $spec['persists_entities'] ?? []);

    $lines[] = '';
    $lines[] = 'Acceptance criteria. Each one must be verified by its stated method and meet its threshold:';
    foreach (($spec['acceptance_criteria'] ?? []) as $ac) {
        $covers = criterion_covers($ac);
        $lines[] = '- ' . $ac['id'] . ($covers !== [] ? ' (proves ' . implode(', ', $covers) . ')' : '') . ': ' . $ac['criterion'];
        $lines[] = '  Verification: ' . $ac['verification'];
        $lines[] = '  Threshold: ' . $ac['threshold'];
    }
    $metrics = [];
    foreach (($spec['metrics'] ?? []) as $m) {
        if (is_array($m)) {
            $metrics[] = ($m['name'] ?? '') . ': ' . ($m['target'] ?? '') . (isset($m['how_measured']) ? ' (measured by ' . $m['how_measured'] . ')' : '');
        }
    }
    $list('What done looks like (a reviewer will run these)', $spec['done_looks_like'] ?? []);
    $list('Human checks (a person does these after your pull request; prepare exactly what each one asks for, then report done; they do not block done)', $spec['human_checks'] ?? []);
    $list('Metrics', $metrics);
    $list('Definition of done for this item', $spec['definition_of_done'] ?? []);
    $global = json_decode($meta['global_definition_of_done'] ?? '[]', true);
    $list('Definition of done for every item', is_array($global) ? $global : []);
    $stack = json_decode($meta['tech_stack'] ?? '{}', true);
    if (is_array($stack) && is_array($stack['choices'] ?? null) && $stack['choices'] !== []) {
        $lines[] = '';
        $lines[] = 'Project tech stack (fixed for every ticket' . (isset($stack['note']) ? '. ' . $stack['note'] : '') . '):';
        foreach ($stack['choices'] as $choice) {
            if (is_array($choice)) {
                $lines[] = '- ' . ($choice['area'] ?? '') . ': ' . ($choice['choice'] ?? '');
            }
        }
    }
    $conventions = json_decode($meta['conventions'] ?? '{}', true);
    if (is_array($conventions) && $conventions !== []) {
        $lines[] = '';
        $lines[] = 'Backlog conventions (reference hardware, verification methods, dataset and threshold rules):';
        $lines[] = json_encode($conventions, JSON_PRETTY_PRINT | JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE);
    }
    return implode("\n", $lines) . "\n";
}

/**
 * Pull request body rule for a work item: a "## Acceptance criteria" heading and every AC id mentioned.
 *
 * @param list<string> $acIds
 * @param string[] $bodies
 * @return string[]
 */
function acceptance_body_problems(array $acIds, array $bodies): array
{
    if ($acIds === []) {
        return [];
    }
    foreach ($bodies as $body) {
        $body = (string) $body;
        if (preg_match('/^## Acceptance criteria[ \t\r]*$/mi', $body) !== 1) {
            continue;
        }
        $missing = [];
        foreach ($acIds as $acId) {
            if (preg_match('/(?<![A-Za-z0-9-])' . preg_quote($acId, '/') . '(?![0-9])/', $body) !== 1) {
                $missing[] = $acId;
            }
        }
        if ($missing === []) {
            return [];
        }
        return ['The ## Acceptance criteria section must say how each criterion was verified. Missing: ' . implode(', ', $missing) . '.'];
    }
    return ['The pull request body needs a ## Acceptance criteria section that covers ' . implode(', ', $acIds) . '.'];
}

/** @return list<string> */
function ticket_requirement_ids(array $ticket): array
{
    $spec = ticket_spec($ticket);
    return $spec === null ? [] : item_requirement_ids($spec);
}

/**
 * Pull request body rule for a work item with requirements: a "## Requirements" heading and every requirement id in it.
 *
 * @param list<string> $reqIds
 * @param string[] $bodies
 * @return string[]
 */
function requirement_body_problems(array $reqIds, array $bodies): array
{
    if ($reqIds === []) {
        return [];
    }
    foreach ($bodies as $body) {
        $body = (string) $body;
        if (preg_match('/^## Requirements[ \t\r]*$(.*?)(?=^## |\z)/msi', $body, $m) !== 1) {
            continue;
        }
        $missing = [];
        foreach ($reqIds as $rid) {
            if (preg_match('/(?<![A-Za-z0-9-])' . preg_quote($rid, '/') . '(?![0-9A-Za-z])/', $m[1]) !== 1) {
                $missing[] = $rid;
            }
        }
        if ($missing === []) {
            return [];
        }
        return ['The ## Requirements section must say how each requirement is met. Missing: ' . implode(', ', $missing) . '.'];
    }
    return ['The pull request body needs a ## Requirements section that covers ' . implode(', ', $reqIds) . '.'];
}

/**
 * Coverage of the project's requirement catalogue by its tickets.
 * Each requirement gets its tickets (key, status, the criteria that prove it) and a rolled-up state:
 * none (no ticket), todo, in_progress (some work started), in_review, done (every ticket done).
 *
 * @param list<array<string, mixed>> $tickets
 * @param array<string, array<string, string>> $catalogue
 * @return array<string, array{requirement:array<string,string>,tickets:list<array{key:string,status:string,criteria:list<string>}>,state:string}>
 */
function requirement_coverage(array $catalogue, array $tickets): array
{
    $out = [];
    foreach ($catalogue as $rid => $req) {
        $out[$rid] = ['requirement' => $req, 'tickets' => [], 'state' => 'none'];
    }
    foreach ($tickets as $ticket) {
        $spec = ticket_spec($ticket);
        if ($spec === null) {
            continue;
        }
        foreach (item_requirement_ids($spec) as $rid) {
            if (!isset($out[$rid])) {
                $out[$rid] = ['requirement' => ['text' => '', 'kind' => '', 'priority' => '', 'source' => ''], 'tickets' => [], 'state' => 'none'];
            }
            $criteria = [];
            foreach (($spec['acceptance_criteria'] ?? []) as $ac) {
                if (is_array($ac) && in_array($rid, criterion_covers($ac), true)) {
                    $criteria[] = (string) $ac['id'];
                }
            }
            $out[$rid]['tickets'][] = ['key' => (string) $ticket['ticket_key'], 'status' => (string) $ticket['status'], 'criteria' => $criteria];
        }
    }
    foreach ($out as $rid => $row) {
        $statuses = array_column($row['tickets'], 'status');
        if ($statuses === []) {
            continue;
        }
        $done = count(array_filter($statuses, fn (string $s): bool => $s === 'done'));
        $state = 'todo';
        if ($done === count($statuses)) {
            $state = 'done';
        } elseif (array_filter($statuses, fn (string $s): bool => !in_array($s, ['done', 'in_review', 'todo'], true)) !== [] || ($done > 0)) {
            $state = 'in_progress';
        } elseif (in_array('in_review', $statuses, true)) {
            $state = array_filter($statuses, fn (string $s): bool => $s === 'todo') === [] ? 'in_review' : 'in_progress';
        }
        $out[$rid]['state'] = $state;
    }
    return $out;
}

/** The project skill path inside the checkout, or '' when the check is off (PROJECT_SKILL_PATH=none). */
function project_skill_path(): string
{
    $value = env_value('PROJECT_SKILL_PATH', '.cursor/skills/internal-audit-agent/SKILL.md');
    return strtolower($value) === 'none' ? '' : ltrim($value, '/');
}

/**
 * Files changed on the current branch compared with the base branch, or null when git cannot tell.
 *
 * @return list<string>|null
 */
function branch_changed_files(string $repo, string $base): ?array
{
    if (preg_match('/\A[A-Za-z0-9._\/-]{1,100}\z/', $base) !== 1) {
        return null;
    }
    foreach (['origin/' . $base, $base] as $ref) {
        $out = [];
        exec('git -C ' . escapeshellarg($repo) . ' diff --name-only ' . escapeshellarg($ref . '...HEAD') . ' 2>/dev/null', $out, $code);
        if ($code === 0) {
            return array_values(array_filter(array_map('trim', $out), fn (string $f): bool => $f !== ''));
        }
    }
    return null;
}

/**
 * The branch must change the project skill, so the skill grows with the code.
 *
 * @param list<string>|null $changed
 * @return string[]
 */
function project_skill_problems(?array $changed, string $skillPath): array
{
    if ($skillPath === '') {
        return [];
    }
    if ($changed === null) {
        return ['Could not list the files changed on this branch, so the project skill update could not be checked.'];
    }
    if (!in_array($skillPath, $changed, true)) {
        return ['The branch does not update ' . $skillPath . '. Record what this ticket added or changed in the project skill, commit it, and report again.'];
    }
    return [];
}
