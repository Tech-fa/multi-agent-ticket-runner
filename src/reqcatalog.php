<?php

declare(strict_types=1);

/*
 * The requirement catalogue of a project, kept in work_item_meta under "requirements" as
 * {id: {text, kind, priority, source, origin?}}. A work items import writes the file's requirements;
 * requirements added on the board carry origin "board" and survive a re-import (see import_work_items).
 */

/** @return array<string, string> kind => label, in the order the form offers them. */
function requirement_kinds(): array
{
    return [
        'functional' => 'Functional',
        'non-functional' => 'Non-functional',
        'business' => 'Business',
        'constraint' => 'Constraint',
        'interface' => 'Interface',
        'data' => 'Data',
        'transition' => 'Transition',
    ];
}

/** The id prefix a new requirement of this kind gets when no id is typed. */
function requirement_kind_prefix(string $kind): string
{
    return [
        'functional' => 'FR',
        'non-functional' => 'NFR',
        'business' => 'BR',
        'constraint' => 'CON',
        'interface' => 'IFR',
        'data' => 'DR',
        'transition' => 'TR',
    ][$kind] ?? 'REQ';
}

/** @return array<string, string> */
function requirement_priorities(): array
{
    return ['must' => 'Must', 'should' => 'Should', 'could' => 'Could'];
}

/** @return array<string, array<string, string>> */
function requirement_catalogue(PDO $db, int $projectId): array
{
    $decoded = json_decode(work_item_meta($db, $projectId)['requirements'] ?? '{}', true);
    if (!is_array($decoded)) {
        return [];
    }
    $out = [];
    foreach ($decoded as $id => $req) {
        if (is_array($req)) {
            $out[(string) $id] = array_map(fn (mixed $v): string => is_scalar($v) ? (string) $v : '', $req);
        }
    }
    return $out;
}

/** @param array<string, array<string, string>> $catalogue */
function store_requirement_catalogue(PDO $db, int $projectId, array $catalogue): void
{
    $db->prepare(
        'INSERT INTO work_item_meta (project_id, meta_key, value) VALUES (:project, "requirements", :v)
         ON CONFLICT(project_id, meta_key) DO UPDATE SET value = excluded.value'
    )->execute([
        'project' => $projectId,
        'v' => json_encode($catalogue === [] ? new stdClass() : $catalogue, JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE | JSON_THROW_ON_ERROR),
    ]);
}

/**
 * The next free id for a prefix and optional area: FR-RSK-03 after FR-RSK-02, or FR-03 with no area.
 *
 * @param array<string, mixed> $catalogue
 */
function next_requirement_id(array $catalogue, string $prefix, string $area = ''): string
{
    $stem = $area === '' ? $prefix : $prefix . '-' . $area;
    $highest = 0;
    foreach (array_keys($catalogue) as $id) {
        if (preg_match('/\A' . preg_quote($stem, '/') . '-(\d+)\z/', (string) $id, $m) === 1) {
            $highest = max($highest, (int) $m[1]);
        }
    }
    return $stem . '-' . str_pad((string) ($highest + 1), 2, '0', STR_PAD_LEFT);
}

/**
 * Check the editable fields of a requirement.
 *
 * @param array<string, mixed> $input text, kind, priority, source
 * @return array{text:string,kind:string,priority:string,source:string}
 */
function clean_requirement_fields(array $input, string $currentKind = ''): array
{
    $text = trim(str_replace("\r\n", "\n", (string) ($input['text'] ?? '')));
    if ($text === '' || text_length($text) > 2000) {
        throw new InvalidArgumentException('A requirement needs a text of 1 to 2000 characters.');
    }
    $kind = trim((string) ($input['kind'] ?? ''));
    if (!isset(requirement_kinds()[$kind]) && $kind !== $currentKind) {
        throw new InvalidArgumentException('Choose a requirement type.');
    }
    $priority = trim((string) ($input['priority'] ?? ''));
    if ($priority !== '' && !isset(requirement_priorities()[$priority])) {
        throw new InvalidArgumentException('Priority must be must, should or could.');
    }
    $source = trim(preg_replace('/\s+/', ' ', (string) ($input['source'] ?? '')) ?? '');
    if (text_length($source) > 200) {
        throw new InvalidArgumentException('The source must be 200 characters or fewer.');
    }
    return ['text' => $text, 'kind' => $kind, 'priority' => $priority, 'source' => $source];
}

/**
 * Add a requirement on the board. An empty id gets the next free one from the type and area.
 *
 * @param array<string, mixed> $input id, area, text, kind, priority, source
 */
function add_requirement(PDO $db, int $projectId, array $input): string
{
    if ($projectId > 0 && project_by_id($db, $projectId) === null) {
        throw new InvalidArgumentException('That project does not exist.');
    }
    $fields = clean_requirement_fields($input);
    $id = strtoupper(trim((string) ($input['id'] ?? '')));
    $area = strtoupper(trim((string) ($input['area'] ?? '')));
    if ($area !== '' && preg_match('/\A[A-Z0-9]{1,10}\z/', $area) !== 1) {
        throw new InvalidArgumentException('The area is up to 10 letters or digits, like RSK.');
    }
    $db->exec('BEGIN IMMEDIATE');
    try {
        $catalogue = requirement_catalogue($db, $projectId);
        if ($id === '') {
            $id = next_requirement_id($catalogue, requirement_kind_prefix($fields['kind']), $area);
        }
        if (!requirement_id_ok($id)) {
            throw new InvalidArgumentException('Requirement ' . $id . ' needs an id like FR-REG-04.');
        }
        if (isset($catalogue[$id])) {
            throw new InvalidArgumentException($id . ' is already a requirement.');
        }
        $catalogue[$id] = $fields + ['origin' => 'board'];
        store_requirement_catalogue($db, $projectId, $catalogue);
        $db->exec('COMMIT');
    } catch (Throwable $e) {
        if ($db->inTransaction()) {
            $db->exec('ROLLBACK');
        }
        throw $e;
    }
    return $id;
}

/** Change a requirement's text, type, priority or source. The id never changes. @param array<string, mixed> $input */
function update_requirement(PDO $db, int $projectId, string $id, array $input): void
{
    $db->exec('BEGIN IMMEDIATE');
    try {
        $catalogue = requirement_catalogue($db, $projectId);
        if (!isset($catalogue[$id])) {
            throw new InvalidArgumentException('That requirement does not exist.');
        }
        $catalogue[$id] = clean_requirement_fields($input, (string) ($catalogue[$id]['kind'] ?? '')) + array_intersect_key($catalogue[$id], ['origin' => true]);
        store_requirement_catalogue($db, $projectId, $catalogue);
        $db->exec('COMMIT');
    } catch (Throwable $e) {
        if ($db->inTransaction()) {
            $db->exec('ROLLBACK');
        }
        throw $e;
    }
}

/** @return list<string> Keys of the project's tickets that list the requirement. */
function requirement_ticket_keys(PDO $db, int $projectId, string $id): array
{
    $stmt = $db->prepare('SELECT ticket_key, spec FROM tickets WHERE project_id = :project AND spec != ""');
    $stmt->execute(['project' => $projectId]);
    $keys = [];
    foreach ($stmt->fetchAll(PDO::FETCH_ASSOC) as $row) {
        $spec = ticket_spec($row);
        if ($spec !== null && in_array($id, item_requirement_ids($spec), true)) {
            $keys[] = (string) $row['ticket_key'];
        }
    }
    return $keys;
}

/** Delete a requirement that no ticket lists and no open draft is working on. */
function delete_requirement(PDO $db, int $projectId, string $id): void
{
    $db->exec('BEGIN IMMEDIATE');
    try {
        $catalogue = requirement_catalogue($db, $projectId);
        if (!isset($catalogue[$id])) {
            throw new InvalidArgumentException('That requirement does not exist.');
        }
        $keys = requirement_ticket_keys($db, $projectId, $id);
        if ($keys !== []) {
            throw new InvalidArgumentException($id . ' is delivered by ' . implode(', ', $keys) . '. Remove it from those tickets first.');
        }
        if (in_array($id, open_draft_requirement_ids($db, $projectId), true)) {
            throw new InvalidArgumentException($id . ' is in an open draft. Discard the draft first.');
        }
        unset($catalogue[$id]);
        store_requirement_catalogue($db, $projectId, $catalogue);
        $db->exec('COMMIT');
    } catch (Throwable $e) {
        if ($db->inTransaction()) {
            $db->exec('ROLLBACK');
        }
        throw $e;
    }
}

/**
 * The catalogue a work items import stores: the file's requirements, plus those added on the board
 * that the file does not define. Requirements from an earlier import that the file dropped are gone.
 *
 * @param array<string, array<string, string>> $fromFile
 * @param array<string, array<string, string>> $existing
 * @return array<string, array<string, string>>
 */
function merge_imported_requirements(array $fromFile, array $existing): array
{
    $merged = $fromFile;
    foreach ($existing as $id => $req) {
        if (($req['origin'] ?? '') === 'board' && !isset($merged[$id])) {
            $merged[$id] = $req;
        }
    }
    return $merged;
}
