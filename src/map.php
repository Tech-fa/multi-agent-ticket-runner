<?php

declare(strict_types=1);

/*
 * Data for the map page (public/map.php): the backlog overview, every work item with its
 * live status, epics, the glossary and the critical path. Read only.
 */

/**
 * Longest chain of dependencies by estimate. Pure.
 *
 * @param array<string, array{d:float,dep:list<string>}> $items keyed by id
 * @return array{days:float,path:list<string>}
 */
function critical_path(array $items): array
{
    $memo = [];
    $longest = function (string $id, array $seen = []) use (&$longest, &$memo, $items): array {
        if (isset($memo[$id])) {
            return $memo[$id];
        }
        $best = ['days' => 0.0, 'path' => []];
        foreach ($items[$id]['dep'] ?? [] as $dep) {
            if (!isset($items[$dep]) || isset($seen[$dep])) {
                continue;
            }
            $candidate = $longest($dep, $seen + [$id => true]);
            if ($candidate['days'] > $best['days']) {
                $best = $candidate;
            }
        }
        return $memo[$id] = ['days' => $best['days'] + (float) ($items[$id]['d'] ?? 0), 'path' => array_merge($best['path'], [$id])];
    };
    $result = ['days' => 0.0, 'path' => []];
    foreach (array_keys($items) as $id) {
        $candidate = $longest((string) $id);
        if ($candidate['days'] > $result['days']) {
            $result = $candidate;
        }
    }
    return $result;
}

/** @return array<string, mixed> */
function map_view_data(PDO $db, int $projectId = 0): array
{
    $meta = work_item_meta($db, $projectId);
    $items = [];
    $stmt = $db->prepare("SELECT * FROM tickets WHERE work_item_id != '' AND project_id = :project ORDER BY sort_order ASC, id ASC");
    $stmt->execute(['project' => $projectId]);
    $rows = $stmt->fetchAll(PDO::FETCH_ASSOC);
    foreach ($rows as $row) {
        $spec = ticket_spec($row);
        if ($spec === null) {
            continue;
        }
        $ctx = is_array($spec['context'] ?? null) ? $spec['context'] : [];
        $items[(string) $row['ticket_key']] = [
            'id' => (string) $row['ticket_key'],
            't' => (string) $row['summary'],
            's' => (string) ($ctx['short_name'] ?? $row['summary']),
            'e' => (string) $row['epic'],
            'p' => $row['phase'] === null ? 0 : (int) $row['phase'],
            'd' => $row['estimate_days'] === null ? 0.0 : (float) $row['estimate_days'],
            'pr' => (string) $row['priority'],
            'st' => (string) $row['status'],
            'dep' => ticket_dependencies($row),
            'nb' => [],
            'goal' => is_string($spec['goal'] ?? null) ? $spec['goal'] : '',
            'why' => (string) ($ctx['why'] ?? ''),
            'pv' => (string) ($ctx['provides'] ?? ''),
            'terms' => array_values(array_filter($ctx['terms'] ?? [], 'is_string')),
            'ac' => count($spec['acceptance_criteria'] ?? []),
        ];
    }
    foreach ($items as $id => $item) {
        foreach ($item['dep'] as $dep) {
            if (isset($items[$dep])) {
                $items[$dep]['nb'][] = $id;
            }
        }
    }
    $epics = [];
    foreach (list_epics($db, $projectId) as $id => $epic) {
        $epics[$id] = (string) $epic['name'];
    }
    $glossary = json_decode($meta['glossary'] ?? '[]', true);
    $overview = json_decode($meta['overview'] ?? '{}', true);
    $stack = json_decode($meta['tech_stack'] ?? '{}', true);
    $critical = critical_path($items);
    return [
        'project' => $meta['project'] ?? '',
        'version' => $meta['version'] ?? '',
        'imported_at' => $meta['imported_at'] ?? '',
        'overview' => is_array($overview) ? $overview : [],
        'tech_stack' => is_array($stack) ? $stack : [],
        'epics' => $epics,
        'glossary' => is_array($glossary) ? array_values($glossary) : [],
        'items' => array_values($items),
        'critical' => $critical['path'],
        'critical_days' => $critical['days'],
        'project_id' => $projectId,
    ];
}

/** Format a day count without trailing zeros: 4.0 -> "4", 1.5 -> "1.5". */
function days_label(float $days): string
{
    return rtrim(rtrim(number_format($days, 1, '.', ''), '0'), '.');
}
