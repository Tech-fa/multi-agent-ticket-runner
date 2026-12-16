<?php

declare(strict_types=1);

require_once __DIR__ . '/projects.php';

/*
 * Drafts: turn requirements into tickets with the local agent.
 *
 * A person ticks requirements on the Requirements page and queues a draft. The runner (bin/loop.php,
 * through run_once) starts the agent for it in the project's checkout in read-only plan mode, never
 * from the web request. The agent answers with JSON: links of requirements to existing tickets and new
 * tickets. The runner checks the answer and stores it as "ready". Nothing reaches the board until a
 * person accepts it; accepting applies every link and creates every ticket in one transaction, through
 * the same checks as the ticket form. A draft agent only reads, so it may run while a ticket agent works;
 * at most one draft agent runs at a time.
 *
 * Statuses: queued -> running -> ready | failed; ready -> accepted | discarded; failed -> queued (retry) | discarded.
 */

const DRAFT_OPEN_STATUSES = ['queued', 'running', 'ready', 'failed'];

function migrate_drafts(PDO $db): void
{
    $db->exec(
        'CREATE TABLE IF NOT EXISTS drafts (
            id INTEGER PRIMARY KEY,
            project_id INTEGER NOT NULL,
            requirement_ids TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT "",
            status TEXT NOT NULL DEFAULT "queued",
            pid INTEGER NOT NULL DEFAULT 0,
            result TEXT NOT NULL DEFAULT "",
            error TEXT NOT NULL DEFAULT "",
            created_keys TEXT NOT NULL DEFAULT "",
            started_at TEXT NOT NULL DEFAULT "",
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )'
    );
}

function drafts_root(): string
{
    $override = getenv('DRAFTS_DIR');
    if (is_string($override) && $override !== '') {
        return rtrim($override, '/');
    }
    return app_root() . '/data/drafts';
}

function draft_dir(int $id): string
{
    return drafts_root() . '/' . $id;
}

/** @return array<string, mixed> */
function load_draft(PDO $db, int $id, int $projectId): array
{
    $stmt = $db->prepare('SELECT * FROM drafts WHERE id = :id AND project_id = :project');
    $stmt->execute(['id' => $id, 'project' => $projectId]);
    $row = $stmt->fetch(PDO::FETCH_ASSOC);
    if (!$row) {
        throw new InvalidArgumentException('That draft does not exist.');
    }
    return $row;
}

/** @return list<array<string, mixed>> Open drafts first, then the last few closed ones. */
function list_drafts(PDO $db, int $projectId, int $closed = 5): array
{
    $open = $db->prepare('SELECT * FROM drafts WHERE project_id = :project AND status IN ("queued", "running", "ready", "failed") ORDER BY id DESC');
    $open->execute(['project' => $projectId]);
    $done = $db->prepare('SELECT * FROM drafts WHERE project_id = :project AND status IN ("accepted", "discarded") ORDER BY id DESC LIMIT ' . max(0, $closed));
    $done->execute(['project' => $projectId]);
    return array_merge($open->fetchAll(PDO::FETCH_ASSOC), $done->fetchAll(PDO::FETCH_ASSOC));
}

/** @return list<string> */
function draft_requirement_ids(array $draft): array
{
    return array_values(array_filter(array_map('trim', explode(',', (string) ($draft['requirement_ids'] ?? ''))), fn (string $id): bool => $id !== ''));
}

/** @return list<string> Requirement ids in the project's open drafts. */
function open_draft_requirement_ids(PDO $db, int $projectId): array
{
    $stmt = $db->prepare('SELECT requirement_ids FROM drafts WHERE project_id = :project AND status IN ("queued", "running", "ready", "failed")');
    $stmt->execute(['project' => $projectId]);
    $ids = [];
    foreach ($stmt->fetchAll(PDO::FETCH_ASSOC) as $row) {
        foreach (draft_requirement_ids($row) as $id) {
            $ids[$id] = true;
        }
    }
    return array_keys($ids);
}

/**
 * Queue a draft for the runner.
 *
 * @param mixed $ids Requirement ids ticked on the page.
 */
function queue_draft(PDO $db, int $projectId, mixed $ids, string $note): int
{
    $project = project_by_id($db, $projectId);
    if ($project === null) {
        throw new InvalidArgumentException('That project does not exist.');
    }
    if (trim((string) $project['directory']) === '' || !is_dir((string) $project['directory'])) {
        throw new InvalidArgumentException('Set the project directory first. The agent reads the checkout to draft tickets.');
    }
    $catalogue = requirement_catalogue($db, $projectId);
    $clean = [];
    foreach (is_array($ids) ? $ids : [] as $id) {
        $id = strtoupper(trim((string) $id));
        if ($id === '' || in_array($id, $clean, true)) {
            continue;
        }
        if (!isset($catalogue[$id])) {
            throw new InvalidArgumentException($id . ' is not in this project\'s requirements.');
        }
        $clean[] = $id;
    }
    if ($clean === []) {
        throw new InvalidArgumentException('Tick at least one requirement.');
    }
    if (count($clean) > 20) {
        throw new InvalidArgumentException('A draft can take 20 requirements.');
    }
    $note = trim(str_replace("\r\n", "\n", $note));
    if (text_length($note) > 4000) {
        throw new InvalidArgumentException('The note must be 4000 characters or fewer.');
    }
    $now = gmdate('c');
    $db->prepare(
        'INSERT INTO drafts (project_id, requirement_ids, note, status, created_at, updated_at)
         VALUES (:project, :ids, :note, "queued", :now, :now)'
    )->execute(['project' => $projectId, 'ids' => implode(',', $clean), 'note' => $note, 'now' => $now]);
    return (int) $db->lastInsertId();
}

function set_draft_status(PDO $db, int $id, string $status, array $fields = []): void
{
    $sets = ['status = :status', 'updated_at = :now'];
    $params = ['status' => $status, 'now' => gmdate('c'), 'id' => $id];
    foreach ($fields as $column => $value) {
        if (!in_array($column, ['pid', 'result', 'error', 'created_keys', 'started_at'], true)) {
            throw new LogicException('Unknown draft column ' . $column);
        }
        $sets[] = $column . ' = :' . $column;
        $params[$column] = $value;
    }
    $db->prepare('UPDATE drafts SET ' . implode(', ', $sets) . ' WHERE id = :id')->execute($params);
}

function discard_draft(PDO $db, int $id, int $projectId): void
{
    $draft = load_draft($db, $id, $projectId);
    if (!in_array($draft['status'], ['queued', 'ready', 'failed'], true)) {
        throw new InvalidArgumentException('Only a queued, ready or failed draft can be discarded.');
    }
    set_draft_status($db, $id, 'discarded');
}

function retry_draft(PDO $db, int $id, int $projectId): void
{
    $draft = load_draft($db, $id, $projectId);
    if ($draft['status'] !== 'failed') {
        throw new InvalidArgumentException('Only a failed draft can be retried.');
    }
    set_draft_status($db, $id, 'queued', ['pid' => 0, 'error' => '', 'result' => '', 'started_at' => '']);
}

/** What the agent is told: the requirements, the project, its tickets and the answer format. */
function draft_context_markdown(PDO $db, array $project, array $draft): string
{
    $projectId = (int) $project['id'];
    $catalogue = requirement_catalogue($db, $projectId);
    $meta = work_item_meta($db, $projectId);
    $lines = ['# Draft tickets for requirements', ''];
    $lines[] = 'Project: ' . $project['name'] . ' (checkout ' . $project['directory'] . ', base branch ' . $project['base_branch'] . ').';
    $lines[] = '';
    $lines[] = '## Requirements to deliver';
    $lines[] = '';
    foreach (draft_requirement_ids($draft) as $id) {
        $req = $catalogue[$id] ?? [];
        $tags = array_filter([(string) ($req['kind'] ?? ''), (string) ($req['priority'] ?? ''), ($req['source'] ?? '') !== '' ? 'source: ' . $req['source'] : '']);
        $lines[] = '- **' . $id . '**' . ($tags === [] ? '' : ' (' . implode(', ', $tags) . ')') . ': ' . (string) ($req['text'] ?? '');
    }
    $note = trim((string) ($draft['note'] ?? ''));
    if ($note !== '') {
        $lines[] = '';
        $lines[] = '## Note from the person who asked';
        $lines[] = '';
        $lines[] = $note;
    }
    $lines[] = '';
    $lines[] = '## Existing tickets of this project';
    $lines[] = '';
    $lines[] = 'Key | status | epic | title | requirements | criteria';
    $lines[] = '--- | --- | --- | --- | --- | ---';
    foreach (list_tickets($db, $projectId) as $ticket) {
        $spec = ticket_spec($ticket) ?? [];
        $acs = [];
        foreach (($spec['acceptance_criteria'] ?? []) as $ac) {
            if (is_array($ac) && isset($ac['id'])) {
                $acs[] = (string) $ac['id'] . (criterion_covers($ac) === [] ? '' : ' (' . implode(' ', criterion_covers($ac)) . ')');
            }
        }
        $lines[] = implode(' | ', [
            (string) $ticket['ticket_key'],
            (string) $ticket['status'],
            (string) ($ticket['epic'] ?? ''),
            str_replace('|', '/', (string) $ticket['summary']),
            implode(' ', item_requirement_ids($spec)),
            implode(', ', $acs),
        ]);
    }
    $epics = list_epics($db, $projectId);
    if ($epics !== []) {
        $lines[] = '';
        $lines[] = '## Epics';
        $lines[] = '';
        foreach ($epics as $epic) {
            $lines[] = '- ' . $epic['epic_id'] . ' ' . $epic['name'] . ($epic['description'] !== '' ? ': ' . $epic['description'] : '');
        }
    }
    foreach (['conventions' => 'Backlog conventions', 'global_definition_of_done' => 'Global definition of done', 'tech_stack' => 'Tech stack'] as $key => $title) {
        $value = trim((string) ($meta[$key] ?? ''));
        if ($value !== '' && $value !== '{}' && $value !== '[]') {
            $lines[] = '';
            $lines[] = '## ' . $title;
            $lines[] = '';
            $lines[] = '```json';
            $lines[] = $value;
            $lines[] = '```';
        }
    }
    $docs = materialize_project_documents($db, $projectId);
    if ($docs !== []) {
        $lines[] = '';
        $lines[] = '## Project documents (read the knowledge documents before drafting)';
        $lines[] = '';
        foreach ($docs as $doc) {
            $lines[] = '- ' . $doc['role'] . ': ' . $doc['title'] . ' (' . $doc['path'] . ')';
        }
    }
    $lines[] = '';
    $lines[] = draft_answer_format();
    return implode("\n", $lines) . "\n";
}

function draft_answer_format(): string
{
    return <<<'MD'
## What to do

1. Read the knowledge documents and look at the checkout so the tickets fit how the project is built.
2. For each requirement above decide: is it already delivered or planned by an existing ticket (link it), or does it need new work (draft a ticket)? Related requirements can share one ticket. A ticket that is in_progress cannot be changed; do not link to it.
3. Every requirement above must end up in exactly one link or one new ticket, and at least one acceptance criterion must prove it (its `covers` names the requirement).
4. Write tickets a developer agent can build alone: clear scope in and out, deliverables, decisions already made, and acceptance criteria that are testable, each with how it is verified (unit, integration, e2e, manual ...) and a measurable threshold.
5. Do not change any file. You are only drafting.

## Answer format

Answer with one JSON object in a ```json fenced block, and nothing after it:

```json
{
  "summary": "Two or three sentences: what you decided and why.",
  "links": [
    {
      "ticket": "WI-2001",
      "requirements": ["FR-RSK-11"],
      "criteria": [
        {"id": "AC-17", "criterion": "Given ..., when ..., then ...", "verification": "unit: path/to/spec", "threshold": "...", "covers": ["FR-RSK-11"]},
        {"id": "AC-4", "covers": ["FR-RSK-11"]}
      ],
      "reason": "Why this ticket already delivers it."
    }
  ],
  "tickets": [
    {
      "title": "Short imperative title",
      "description": "What and why, in plain words.",
      "epic": "E01",
      "phase": 1,
      "priority": "must",
      "estimate_days": 3,
      "depends_on": ["WI-2001"],
      "goal": "One sentence: what is true when it is done.",
      "context": {"short_name": "...", "why": "...", "provides": "...", "terms": ["..."]},
      "scope": {"in": ["..."], "out": ["..."]},
      "deliverables": ["..."],
      "decisions": ["..."],
      "done_looks_like": ["..."],
      "human_checks": [],
      "requirements": ["FR-RSK-12", "FR-RSK-13"],
      "acceptance_criteria": [
        {"id": "AC-1", "criterion": "...", "verification": "...", "threshold": "...", "covers": ["FR-RSK-12"]}
      ]
    }
  ]
}
```

Rules: `links` and `tickets` may each be empty but not both. In a link, a criterion with a new id is added to the ticket and needs criterion, verification and threshold; a criterion with an id the ticket already has only adds to what it covers. `epic` must be one of the epics listed, or empty. `depends_on` names existing ticket keys only. `priority` is must, should or could.
MD;
}

/** @return list<string> The agent's argv for a draft: read-only plan mode, JSON output. */
function draft_command(array $config, string $contextPath, string $storageDir): array
{
    $prompt = "Draft tickets for requirements. Read {$contextPath} and follow it exactly. "
        . 'You are in read-only plan mode: read the checkout and the documents it names, change nothing, '
        . 'and end your answer with the JSON object the file asks for.';
    $argv = [
        $config['agent_bin'],
        '--workspace',
        $config['repo_path'],
        '--add-dir',
        dirname($contextPath),
    ];
    if ($storageDir !== '' && is_dir($storageDir)) {
        array_push($argv, '--add-dir', $storageDir);
    }
    array_push($argv, '-p', '--mode', 'plan', '--output-format', 'json', '--trust', $prompt);
    return $argv;
}

/** Start the agent for a queued draft. Returns its pid. */
function start_draft_agent(PDO $db, array $draft): int
{
    $project = project_by_id($db, (int) $draft['project_id']);
    if ($project === null) {
        throw new RuntimeException('The project was deleted.');
    }
    $config = agent_config_for_project($db, $project);
    if (!is_dir((string) $config['repo_path'])) {
        throw new RuntimeException('The project directory was not found.');
    }
    $dir = draft_dir((int) $draft['id']);
    if (!is_dir($dir) && !mkdir($dir, 0700, true) && !is_dir($dir)) {
        throw new RuntimeException('Could not create the draft folder.');
    }
    $contextPath = $dir . '/context.md';
    file_put_contents($contextPath, draft_context_markdown($db, $project, $draft));
    @unlink($dir . '/output.json');
    $argv = draft_command($config, $contextPath, project_storage_dir((int) $project['id']));
    $shell = 'cd ' . escapeshellarg((string) $config['repo_path'])
        . ' && env -u GH_TOKEN nohup ' . implode(' ', array_map('escapeshellarg', $argv))
        . ' > ' . escapeshellarg($dir . '/output.json')
        . ' 2> ' . escapeshellarg($dir . '/error.log')
        . ' < /dev/null & echo $!';
    $pid = (int) trim((string) shell_exec($shell));
    if ($pid < 1) {
        throw new RuntimeException('The agent did not start.');
    }
    return $pid;
}

/**
 * The JSON object in the agent's answer. Accepts the CLI's JSON envelope ({"result": "..."}) or plain text,
 * and takes the last ```json block, or else the outermost braces.
 *
 * @return array<string, mixed>
 */
function extract_draft_json(string $output): array
{
    $text = trim($output);
    $envelope = json_decode($text, true);
    if (!is_array($envelope)) {
        $lines = preg_split('/\R/', $text) ?: [];
        $envelope = json_decode((string) end($lines), true);
    }
    if (is_array($envelope) && is_string($envelope['result'] ?? null)) {
        if (($envelope['is_error'] ?? false) === true) {
            throw new RuntimeException('The agent reported an error: ' . mb_substr($envelope['result'], 0, 500));
        }
        $text = $envelope['result'];
    } elseif (is_array($envelope) && (isset($envelope['links']) || isset($envelope['tickets']))) {
        return $envelope;
    }
    $candidate = null;
    if (preg_match_all('/```(?:json)?\s*\n(.*?)\n```/s', $text, $blocks) && $blocks[1] !== []) {
        $candidate = end($blocks[1]);
    } else {
        $start = strpos($text, '{');
        $end = strrpos($text, '}');
        if ($start !== false && $end !== false && $end > $start) {
            $candidate = substr($text, $start, $end - $start + 1);
        }
    }
    $decoded = is_string($candidate) ? json_decode($candidate, true) : null;
    if (!is_array($decoded)) {
        throw new RuntimeException('The agent did not answer with the JSON object.');
    }
    return $decoded;
}

/** @return list<string> */
function draft_string_list(mixed $value): array
{
    if (is_string($value)) {
        $value = [$value];
    }
    if (!is_array($value)) {
        return [];
    }
    $out = [];
    foreach ($value as $item) {
        if (is_scalar($item) && trim((string) $item) !== '') {
            $out[] = trim((string) $item);
        }
    }
    return $out;
}

/** Ticket form input from a drafted ticket. @param array<string, mixed> $t */
function draft_ticket_input(array $t): array
{
    $context = is_array($t['context'] ?? null) ? $t['context'] : [];
    $scope = is_array($t['scope'] ?? null) ? $t['scope'] : [];
    $criteria = [];
    foreach (is_array($t['acceptance_criteria'] ?? null) ? $t['acceptance_criteria'] : [] as $ac) {
        if (!is_array($ac)) {
            continue;
        }
        $criteria[] = [
            'id' => trim((string) ($ac['id'] ?? '')),
            'criterion' => trim((string) ($ac['criterion'] ?? '')),
            'verification' => trim((string) ($ac['verification'] ?? '')),
            'threshold' => trim((string) ($ac['threshold'] ?? '')),
            'covers' => implode(', ', draft_string_list($ac['covers'] ?? [])),
        ];
    }
    $phase = $t['phase'] ?? '';
    $estimate = $t['estimate_days'] ?? '';
    return [
        'summary' => (string) ($t['title'] ?? ''),
        'description' => (string) ($t['description'] ?? ''),
        'epic' => (string) ($t['epic'] ?? ''),
        'phase' => is_int($phase) || (is_string($phase) && ctype_digit($phase)) ? (string) $phase : '',
        'priority' => (string) ($t['priority'] ?? ''),
        'estimate' => is_int($estimate) || is_float($estimate) || is_numeric($estimate) ? (string) $estimate : '',
        'depends_on' => draft_string_list($t['depends_on'] ?? []),
        'goal' => (string) ($t['goal'] ?? ''),
        'short_name' => (string) ($context['short_name'] ?? ''),
        'why' => (string) ($context['why'] ?? ''),
        'provides' => (string) ($context['provides'] ?? ''),
        'terms' => implode("\n", draft_string_list($context['terms'] ?? [])),
        'scope_in' => implode("\n", draft_string_list($scope['in'] ?? [])),
        'scope_out' => implode("\n", draft_string_list($scope['out'] ?? [])),
        'deliverables' => implode("\n", draft_string_list($t['deliverables'] ?? [])),
        'tools' => '',
        'entities' => '',
        'decisions' => implode("\n", draft_string_list($t['decisions'] ?? [])),
        'looks' => implode("\n", draft_string_list($t['done_looks_like'] ?? [])),
        'checks' => implode("\n", draft_string_list($t['human_checks'] ?? [])),
        'dod' => '',
        'requirements' => implode("\n", draft_string_list($t['requirements'] ?? [])),
        'criteria' => $criteria,
        'metrics' => [],
    ];
}

/**
 * Ticket form input for an existing ticket with a link applied: the requirements added, new criteria
 * appended, and existing criteria extended to cover more.
 *
 * @param array<string, mixed> $row
 * @param array<string, mixed> $link
 */
function draft_link_input(array $row, array $link): array
{
    $input = ticket_input_from_row($row);
    $reqs = draft_string_list(preg_split('/\s+/', trim((string) $input['requirements'])) ?: []);
    foreach (draft_string_list($link['requirements'] ?? []) as $rid) {
        $rid = strtoupper($rid);
        if (!in_array($rid, $reqs, true)) {
            $reqs[] = $rid;
        }
    }
    $input['requirements'] = implode("\n", $reqs);
    $byId = [];
    foreach ($input['criteria'] as $n => $ac) {
        $byId[$ac['id']] = $n;
    }
    foreach (is_array($link['criteria'] ?? null) ? $link['criteria'] : [] as $ac) {
        if (!is_array($ac)) {
            continue;
        }
        $id = trim((string) ($ac['id'] ?? ''));
        $covers = array_map('strtoupper', draft_string_list($ac['covers'] ?? []));
        if (isset($byId[$id])) {
            $n = $byId[$id];
            $existing = draft_string_list(preg_split('/[\s,]+/', (string) $input['criteria'][$n]['covers']) ?: []);
            $input['criteria'][$n]['covers'] = implode(', ', array_values(array_unique(array_merge($existing, $covers))));
            continue;
        }
        $input['criteria'][] = [
            'id' => $id,
            'criterion' => trim((string) ($ac['criterion'] ?? '')),
            'verification' => trim((string) ($ac['verification'] ?? '')),
            'threshold' => trim((string) ($ac['threshold'] ?? '')),
            'covers' => implode(', ', $covers),
        ];
        $byId[$id] = count($input['criteria']) - 1;
    }
    return $input;
}

/**
 * Check an answer against the project as it is now. Returns the plan: each link with its parsed form
 * and each new ticket with its parsed form. Throws with every problem found.
 *
 * @param array<string, mixed> $answer
 * @param list<string> $asked
 * @return array{summary:string,links:list<array{ticket:string,reason:string,input:array,parsed:array}>,tickets:list<array{input:array,parsed:array}>}
 */
function plan_draft(PDO $db, int $projectId, array $answer, array $asked): array
{
    $problems = [];
    $plan = ['summary' => trim((string) ($answer['summary'] ?? '')), 'links' => [], 'tickets' => []];
    $links = is_array($answer['links'] ?? null) ? $answer['links'] : [];
    $tickets = is_array($answer['tickets'] ?? null) ? $answer['tickets'] : [];
    if ($links === [] && $tickets === []) {
        throw new InvalidArgumentException('The answer has no links and no tickets.');
    }
    if (count($links) + count($tickets) > 20) {
        throw new InvalidArgumentException('The answer has more than 20 links and tickets.');
    }
    $known = tickets_by_key($db, $projectId);
    $placed = [];
    $proved = [];
    $note = function (array $parsed, array $added) use (&$placed, &$proved): void {
        foreach ($added as $rid) {
            $placed[$rid] = ($placed[$rid] ?? 0) + 1;
        }
        foreach ($parsed['criteria'] as $ac) {
            foreach ($ac['covers'] ?? [] as $rid) {
                $proved[$rid] = true;
            }
        }
    };
    $linked = [];
    foreach (array_values($links) as $n => $link) {
        $label = 'Link ' . ($n + 1);
        try {
            if (!is_array($link)) {
                throw new InvalidArgumentException('is not an object.');
            }
            $key = trim((string) ($link['ticket'] ?? ''));
            if (!isset($known[$key])) {
                throw new InvalidArgumentException('names ' . ($key === '' ? 'no ticket' : $key . ', which is not a ticket of this project') . '.');
            }
            if (isset($linked[$key])) {
                throw new InvalidArgumentException('links ' . $key . ' twice; put both in one link.');
            }
            $linked[$key] = true;
            $added = array_values(array_unique(array_map('strtoupper', draft_string_list($link['requirements'] ?? []))));
            if ($added === []) {
                throw new InvalidArgumentException('to ' . $key . ' names no requirements.');
            }
            $row = require_editable($db, $key);
            $input = draft_link_input($row, $link);
            $parsed = parse_ticket_form($db, $row, $input);
            $note($parsed, $added);
            $plan['links'][] = ['ticket' => $key, 'reason' => trim((string) ($link['reason'] ?? '')), 'requirements' => $added, 'input' => $input, 'parsed' => $parsed];
        } catch (InvalidArgumentException $e) {
            $problems[] = $label . ' ' . $e->getMessage();
        }
    }
    foreach (array_values($tickets) as $n => $ticket) {
        $label = 'New ticket ' . ($n + 1);
        try {
            if (!is_array($ticket)) {
                throw new InvalidArgumentException('is not an object.');
            }
            $input = draft_ticket_input($ticket);
            $parsed = parse_ticket_form($db, new_ticket_row($projectId), $input);
            if ($parsed['requirements'] === []) {
                throw new InvalidArgumentException('lists no requirements.');
            }
            if ($parsed['criteria'] === []) {
                throw new InvalidArgumentException('has no acceptance criteria.');
            }
            $note($parsed, $parsed['requirements']);
            $plan['tickets'][] = ['input' => $input, 'parsed' => $parsed];
        } catch (InvalidArgumentException $e) {
            $problems[] = $label . ' (' . trim((string) (is_array($ticket) ? ($ticket['title'] ?? '') : '')) . '): ' . $e->getMessage();
        }
    }
    foreach ($asked as $rid) {
        if (!isset($placed[$rid])) {
            $problems[] = $rid . ' is in no link and no new ticket.';
        } elseif (!isset($proved[$rid])) {
            $problems[] = 'No acceptance criterion proves ' . $rid . '.';
        }
    }
    if ($problems !== []) {
        throw new InvalidArgumentException(implode(' ', $problems));
    }
    return $plan;
}

/** The plan without the parsed forms, as stored on a ready draft and shown on the page. */
function plan_for_storage(array $plan): array
{
    return [
        'summary' => $plan['summary'],
        'links' => array_map(fn (array $l): array => ['ticket' => $l['ticket'], 'reason' => $l['reason'], 'requirements' => $l['requirements'], 'criteria' => $l['parsed']['criteria']], $plan['links']),
        'tickets' => array_map(fn (array $t): array => $t['input'], $plan['tickets']),
    ];
}

/** Read a finished agent's output and store the draft as ready or failed. */
function finish_draft(PDO $db, array $draft): string
{
    $id = (int) $draft['id'];
    $dir = draft_dir($id);
    $output = is_file($dir . '/output.json') ? (string) file_get_contents($dir . '/output.json') : '';
    try {
        if (trim($output) === '') {
            $stderr = is_file($dir . '/error.log') ? trim((string) file_get_contents($dir . '/error.log')) : '';
            throw new RuntimeException('The agent ended without an answer.' . ($stderr === '' ? '' : ' ' . mb_substr($stderr, -800)));
        }
        $answer = extract_draft_json($output);
        $plan = plan_draft($db, (int) $draft['project_id'], $answer, draft_requirement_ids($draft));
        set_draft_status($db, $id, 'ready', [
            'pid' => 0,
            'error' => '',
            'result' => json_encode(['answer' => $answer, 'plan' => plan_for_storage($plan)], JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE | JSON_THROW_ON_ERROR),
        ]);
        return 'draft ' . $id . ' ready';
    } catch (Throwable $e) {
        set_draft_status($db, $id, 'failed', ['pid' => 0, 'error' => mb_substr($e->getMessage(), 0, 4000)]);
        return 'draft ' . $id . ' failed';
    }
}

/** Stop every running draft agent. The draft goes back to the queue, so it runs again later. */
function stop_running_drafts(PDO $db): int
{
    $agent = getenv('AGENT_BIN');
    $bin = basename(is_string($agent) && $agent !== '' ? $agent : 'agent');
    $stopped = 0;
    foreach ($db->query('SELECT * FROM drafts WHERE status = "running"')->fetchAll(PDO::FETCH_ASSOC) as $draft) {
        $pid = (int) $draft['pid'];
        if (pid_matches($pid, $bin)) {
            stop_process($pid);
        }
        set_draft_status($db, (int) $draft['id'], 'queued', ['pid' => 0, 'error' => '', 'result' => '', 'started_at' => '']);
        $stopped++;
    }
    return $stopped;
}

/**
 * One runner step for drafts: finish or stop the running draft, otherwise start the oldest queued one.
 * Returns a status line, or '' when there is nothing to do.
 */
function draft_once(PDO $db, ?array $projectIds = null): string
{
    // A draft already running is finished even if its project was stopped afterwards.
    // A new draft is started only for a running project when $projectIds is set.
    $running = $db->query('SELECT * FROM drafts WHERE status = "running" ORDER BY id LIMIT 1')->fetch(PDO::FETCH_ASSOC);
    if ($running) {
        $pid = (int) $running['pid'];
        $agent = getenv('AGENT_BIN');
        $bin = basename(is_string($agent) && $agent !== '' ? $agent : 'agent');
        if (pid_matches($pid, $bin)) {
            $started = strtotime((string) $running['started_at']) ?: time();
            $max = (int) (getenv('WATCHDOG_MAX_MINUTES') ?: 45);
            $max = $max > 0 ? $max : 45;
            if (time() - $started <= $max * 60) {
                return 'draft ' . $running['id'] . ' running';
            }
            stop_process($pid);
            set_draft_status($db, (int) $running['id'], 'failed', ['pid' => 0, 'error' => 'The agent took longer than ' . $max . ' minutes and was stopped.']);
            return 'draft ' . $running['id'] . ' failed';
        }
        return finish_draft($db, $running);
    }
    if ($projectIds !== null && $projectIds === []) {
        return '';
    }
    $sql = 'SELECT * FROM drafts WHERE status = "queued"';
    $params = [];
    if ($projectIds !== null) {
        [$in, $params] = sql_int_in('project', $projectIds);
        $sql .= ' AND project_id IN (' . $in . ')';
    }
    $sql .= ' ORDER BY id LIMIT 1';
    $select = $db->prepare($sql);
    $select->execute($params);
    $queued = $select->fetch(PDO::FETCH_ASSOC);
    if (!$queued) {
        return '';
    }
    try {
        $pid = start_draft_agent($db, $queued);
    } catch (Throwable $e) {
        set_draft_status($db, (int) $queued['id'], 'failed', ['error' => 'The agent did not start: ' . $e->getMessage()]);
        return 'draft ' . $queued['id'] . ' failed';
    }
    set_draft_status($db, (int) $queued['id'], 'running', ['pid' => $pid, 'started_at' => gmdate('c')]);
    return 'draft ' . $queued['id'] . ' started';
}

/**
 * Accept a ready draft: apply every link and create every ticket in one transaction, after checking the
 * answer again against the board as it is now. Returns the keys of the tickets created.
 *
 * @return list<string>
 */
function accept_draft(PDO $db, int $id, int $projectId): array
{
    $draft = load_draft($db, $id, $projectId);
    if ($draft['status'] !== 'ready') {
        throw new InvalidArgumentException('Only a ready draft can be accepted.');
    }
    $project = project_by_id($db, $projectId);
    if ($project === null) {
        throw new InvalidArgumentException('That project does not exist.');
    }
    $result = json_decode((string) $draft['result'], true);
    $answer = is_array($result['answer'] ?? null) ? $result['answer'] : [];
    $db->exec('BEGIN IMMEDIATE');
    try {
        $plan = plan_draft($db, $projectId, $answer, draft_requirement_ids($draft));
        foreach ($plan['links'] as $link) {
            apply_ticket_edit($db, $link['ticket'], require_editable($db, $link['ticket']), $link['parsed']);
        }
        $created = [];
        foreach ($plan['tickets'] as $ticket) {
            $created[] = insert_parsed_ticket($db, $ticket['parsed'], (string) $project['key_prefix'], $projectId);
        }
        $linkedKeys = array_column($plan['links'], 'ticket');
        set_draft_status($db, $id, 'accepted', ['created_keys' => implode(',', array_merge($created, $linkedKeys))]);
        $db->exec('COMMIT');
    } catch (Throwable $e) {
        if ($db->inTransaction()) {
            $db->exec('ROLLBACK');
        }
        throw $e;
    }
    return $created;
}
