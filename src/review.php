<?php

declare(strict_types=1);

require_once __DIR__ . '/github.php';
require_once __DIR__ . '/projects.php';

/**
 * Pull requests that the agent has opened wait in review.
 * The runner (and bin/review.php) reads them: approval or a merge marks the ticket done,
 * and a later human comment sends it back to to-do ahead of the queue.
 * Comment text is stored on the ticket so the next run can see it.
 */

function review_time_unix(string $value): int
{
    $value = trim($value);
    if ($value === '') {
        return 0;
    }
    $ts = strtotime($value);
    return $ts === false ? 0 : $ts;
}

function review_author_is_bot(array $author): bool
{
    $login = strtolower((string) ($author['login'] ?? ''));
    $type = strtolower((string) ($author['type'] ?? $author['__typename'] ?? ''));
    if ($type === 'bot') {
        return true;
    }
    return $login !== '' && str_ends_with($login, '[bot]');
}

/** @param array<string, mixed> $row */
function review_store_comment(array $row): array
{
    $state = strtoupper((string) ($row['state'] ?? ''));
    $body = trim((string) ($row['body'] ?? ''));
    if ($body === '' && $state === 'CHANGES_REQUESTED') {
        $body = 'Changes requested.';
    }
    $url = (string) ($row['url'] ?? '');
    if (preg_match('#\Ahttps://#', $url) !== 1) {
        $url = '';
    }
    return [
        'id' => (string) ($row['id'] ?? ''),
        'author' => (string) ($row['author'] ?? ''),
        'body' => $body,
        'created_at' => (string) ($row['created_at'] ?? ''),
        'url' => $url,
        'kind' => (string) ($row['kind'] ?? 'comment'),
        'state' => $state,
    ];
}

/** @param array<string, mixed> $row */
function review_comment_worth_storing(array $row): bool
{
    if (!empty($row['bot']) || trim((string) ($row['id'] ?? '')) === '') {
        return false;
    }
    $state = strtoupper((string) ($row['state'] ?? ''));
    if ($state === 'PENDING' || $state === 'DISMISSED') {
        return false;
    }
    $body = trim((string) ($row['body'] ?? ''));
    return $body !== '' || $state === 'CHANGES_REQUESTED';
}

/** A comment that should send the ticket back. An approval note does not. */
function review_comment_is_feedback(array $row): bool
{
    if (!review_comment_worth_storing($row)) {
        return false;
    }
    return strtoupper((string) ($row['state'] ?? '')) !== 'APPROVED';
}

/**
 * @param list<array<string, mixed>> $stored
 * @param list<array<string, mixed>> $live
 * @return list<array<string, mixed>>
 */
function merge_pr_comments(array $stored, array $live): array
{
    $byId = [];
    foreach (array_merge($stored, $live) as $row) {
        if (!is_array($row) || !empty($row['bot'])) {
            continue;
        }
        $storedRow = review_store_comment($row);
        if (!review_comment_worth_storing($storedRow)) {
            continue;
        }
        $byId[$storedRow['id']] = $storedRow;
    }
    $all = array_values($byId);
    usort($all, static function (array $a, array $b): int {
        $byTime = review_time_unix((string) $a['created_at']) <=> review_time_unix((string) $b['created_at']);
        return $byTime !== 0 ? $byTime : strcmp((string) $a['id'], (string) $b['id']);
    });
    return $all;
}

/** @return list<array<string, mixed>> */
function pr_comments_list(string $json): array
{
    $json = trim($json);
    if ($json === '') {
        return [];
    }
    try {
        $data = json_decode($json, true, 512, JSON_THROW_ON_ERROR);
    } catch (JsonException) {
        return [];
    }
    if (!is_array($data)) {
        return [];
    }
    $rows = [];
    foreach ($data as $row) {
        if (is_array($row)) {
            $rows[] = $row;
        }
    }
    return merge_pr_comments($rows, []);
}

/** @param list<array<string, mixed>> $comments */
function review_comments_json(array $comments): string
{
    $comments = merge_pr_comments($comments, []);
    if ($comments === []) {
        return '';
    }
    return json_encode($comments, JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE | JSON_THROW_ON_ERROR);
}

function review_pull_accepted(array $snapshot): bool
{
    $state = strtoupper((string) ($snapshot['state'] ?? ''));
    $decision = strtoupper((string) ($snapshot['review_decision'] ?? ''));
    return $state === 'MERGED' || $decision === 'APPROVED';
}

/**
 * What to do with one ticket given the pull requests GitHub just returned.
 * Comments created at or before $epoch were already there when review started.
 *
 * @param list<array<string, mixed>> $stored
 * @param list<array<string, mixed>> $snapshots
 * @return array{action:string,comments:list<array<string, mixed>>,note:string,set_epoch:bool}
 */
function review_verdict(string $epoch, array $stored, array $snapshots): array
{
    $live = [];
    $closed = false;
    $accepted = $snapshots !== [];
    foreach ($snapshots as $snapshot) {
        $state = strtoupper((string) ($snapshot['state'] ?? ''));
        if ($state === 'CLOSED') {
            $closed = true;
        }
        if (!review_pull_accepted($snapshot)) {
            $accepted = false;
        }
        foreach ($snapshot['comments'] ?? [] as $comment) {
            if (is_array($comment)) {
                $live[] = $comment;
            }
        }
    }
    $comments = merge_pr_comments($stored, $live);
    if ($closed) {
        return [
            'action' => 'need_help',
            'comments' => $comments,
            'note' => 'The pull request was closed without being merged.',
            'set_epoch' => false,
        ];
    }
    if ($accepted) {
        return ['action' => 'done', 'comments' => $comments, 'note' => '', 'set_epoch' => false];
    }
    if (review_time_unix($epoch) === 0) {
        return ['action' => 'stay', 'comments' => $comments, 'note' => '', 'set_epoch' => true];
    }
    $epochUnix = review_time_unix($epoch);
    foreach ($live as $comment) {
        if (!is_array($comment) || !review_comment_is_feedback($comment)) {
            continue;
        }
        if (review_time_unix((string) ($comment['created_at'] ?? '')) > $epochUnix) {
            return ['action' => 'todo', 'comments' => $comments, 'note' => '', 'set_epoch' => false];
        }
    }
    return ['action' => 'stay', 'comments' => $comments, 'note' => '', 'set_epoch' => false];
}

/**
 * @param array<string, mixed> $view gh pr view JSON
 * @param list<array<string, mixed>> $inline pull request review comments from the GitHub API
 * @return array{state:string,review_decision:string,comments:list<array<string, mixed>>}
 */
function review_snapshot_from_github(array $view, array $inline): array
{
    $comments = [];
    foreach ($view['comments'] ?? [] as $row) {
        if (!is_array($row)) {
            continue;
        }
        $author = is_array($row['author'] ?? null) ? $row['author'] : [];
        $comments[] = review_github_comment($row, $author, 'comment', (string) ($row['createdAt'] ?? ''), '');
    }
    foreach ($view['reviews'] ?? [] as $row) {
        if (!is_array($row)) {
            continue;
        }
        $author = is_array($row['author'] ?? null) ? $row['author'] : [];
        $comments[] = review_github_comment($row, $author, 'review', (string) ($row['submittedAt'] ?? ''), (string) ($row['state'] ?? ''));
    }
    foreach ($inline as $row) {
        if (!is_array($row)) {
            continue;
        }
        $user = is_array($row['user'] ?? null) ? $row['user'] : [];
        $comments[] = review_github_comment(
            [
                'id' => 'inline:' . (string) ($row['id'] ?? ''),
                'body' => (string) ($row['body'] ?? ''),
                'url' => (string) ($row['html_url'] ?? ''),
            ],
            $user,
            'inline',
            (string) ($row['created_at'] ?? ''),
            ''
        );
    }
    return [
        'state' => gh_normalize_state((string) ($view['state'] ?? '')),
        'review_decision' => strtoupper((string) ($view['reviewDecision'] ?? '')),
        'comments' => merge_pr_comments([], $comments),
    ];
}

/** @param array<string, mixed> $row @param array<string, mixed> $author */
function review_github_comment(array $row, array $author, string $kind, string $createdAt, string $state): array
{
    return review_store_comment([
        'id' => (string) ($row['id'] ?? ''),
        'author' => (string) ($author['login'] ?? ''),
        'body' => (string) ($row['body'] ?? ''),
        'created_at' => $createdAt,
        'url' => (string) ($row['url'] ?? ''),
        'kind' => $kind,
        'state' => $state,
        'bot' => review_author_is_bot($author),
    ]) + ['bot' => review_author_is_bot($author)];
}

/** @return string[] */
function ticket_pr_list(string $prUrls): array
{
    $urls = [];
    foreach (preg_split('/\R/', $prUrls) ?: [] as $url) {
        $url = trim($url);
        if ($url !== '') {
            $urls[] = $url;
        }
    }
    return $urls;
}

function gh_pr_inline_comments_command(string $gh, string $url): ?array
{
    $parts = gh_parse_pr_url($url);
    if ($parts === null) {
        return null;
    }
    return [$gh, 'api', '--paginate', 'repos/' . $parts[0] . '/' . $parts[1] . '/pulls/' . $parts[2] . '/comments'];
}

/** Read one pull request. Null when GitHub cannot be read. */
function gh_review_snapshot(string $gh, string $cwd, string $url): ?array
{
    $inlineCommand = gh_pr_inline_comments_command($gh, $url);
    if ($inlineCommand === null) {
        return null;
    }
    try {
        $view = gh_run($cwd, [$gh, 'pr', 'view', $url, '--json', 'state,reviewDecision,comments,reviews']);
        $inline = gh_run($cwd, $inlineCommand);
    } catch (RuntimeException) {
        return null;
    }
    if ($view['code'] !== 0 || $inline['code'] !== 0) {
        return null;
    }
    $viewData = review_decode_json($view['stdout']);
    $inlineData = review_decode_json($inline['stdout']);
    if (!is_array($viewData) || !is_string($viewData['state'] ?? null) || !is_array($inlineData) || !array_is_list($inlineData)) {
        return null;
    }
    return review_snapshot_from_github($viewData, $inlineData);
}

function review_decode_json(string $stdout): mixed
{
    try {
        return json_decode($stdout, true, 512, JSON_THROW_ON_ERROR);
    } catch (JsonException) {
        return null;
    }
}

/**
 * Apply one verdict. Returns true when the row changed.
 *
 * @param array<string, mixed> $ticket
 * @param array{action:string,comments:list<array<string, mixed>>,note:string,set_epoch:bool} $outcome
 */
function apply_review(PDO $db, array $ticket, array $outcome): bool
{
    $action = (string) ($outcome['action'] ?? 'stay');
    if ($action === 'wait') {
        return false;
    }
    $key = (string) $ticket['ticket_key'];
    $status = (string) $ticket['status'];
    $json = review_comments_json($outcome['comments'] ?? []);
    $now = gmdate('c');
    $sameComments = (string) ($ticket['pr_comments'] ?? '') === $json;

    if ($action === 'stay') {
        $epoch = (string) ($ticket['review_epoch'] ?? '');
        $newEpoch = $epoch;
        if (!empty($outcome['set_epoch']) && $epoch === '') {
            $newEpoch = $now;
        }
        if ($sameComments && $newEpoch === $epoch) {
            return false;
        }
        $stmt = $db->prepare(
            'UPDATE tickets SET pr_comments = :comments, review_epoch = :epoch, updated_at = :now
             WHERE ticket_key = :key AND status = :status'
        );
        $stmt->execute([
            'comments' => $json,
            'epoch' => $newEpoch,
            'now' => $sameComments ? (string) $ticket['updated_at'] : $now,
            'key' => $key,
            'status' => $status,
        ]);
        return $stmt->rowCount() === 1;
    }

    if ($action === 'todo') {
        if ($status === 'todo') {
            if ($sameComments) {
                return false;
            }
            $stmt = $db->prepare(
                'UPDATE tickets SET pr_comments = :comments, updated_at = :now
                 WHERE ticket_key = :key AND status = "todo"'
            );
            $stmt->execute(['comments' => $json, 'now' => $now, 'key' => $key]);
            return $stmt->rowCount() === 1;
        }
        if ($status !== 'in_review') {
            return false;
        }
        $boost = (int) ($ticket['claim_boost'] ?? 0);
        if ($boost < 1) {
            $boost = time();
        }
        $stmt = $db->prepare(
            'UPDATE tickets SET status = "todo", pr_comments = :comments, claim_boost = :boost, queue_order = NULL, updated_at = :now
             WHERE ticket_key = :key AND status = "in_review"'
        );
        $stmt->execute(['comments' => $json, 'boost' => $boost, 'now' => $now, 'key' => $key]);
        return $stmt->rowCount() === 1;
    }

    if ($action === 'done') {
        if ($status !== 'in_review' && $status !== 'todo') {
            return false;
        }
        $stmt = $db->prepare(
            'UPDATE tickets SET status = "done", pr_comments = :comments, claim_boost = 0, queue_order = NULL, updated_at = :now
             WHERE ticket_key = :key AND status = :status'
        );
        $stmt->execute(['comments' => $json, 'now' => $now, 'key' => $key, 'status' => $status]);
        if ($stmt->rowCount() !== 1) {
            return false;
        }
        try {
            apply_finished_ticket($db, $ticket);
        } catch (Throwable $e) {
            record_apply_failure($db, $key, $e->getMessage());
        }
        return true;
    }

    if ($action === 'need_help') {
        if ($status !== 'in_review' && $status !== 'todo') {
            return false;
        }
        $note = trim((string) ($outcome['note'] ?? ''));
        $existing = trim((string) ($ticket['help_note'] ?? ''));
        if ($existing !== '' && $note !== '' && !str_contains($existing, $note)) {
            $note = $existing . "\n\n" . $note;
        } elseif ($note === '') {
            $note = $existing;
        }
        $stmt = $db->prepare(
            'UPDATE tickets SET status = "need_help", help_note = :note, pr_comments = :comments, claim_boost = 0, queue_order = NULL, updated_at = :now
             WHERE ticket_key = :key AND status = :status'
        );
        $stmt->execute([
            'note' => $note,
            'comments' => $json,
            'now' => $now,
            'key' => $key,
            'status' => $status,
        ]);
        return $stmt->rowCount() === 1;
    }

    return false;
}

/**
 * Check in-review pull requests, and to-do tickets that review comments already sent back.
 * $lookup receives a pull request URL and returns a snapshot, or null when it cannot be read.
 * The default lookup reads GitHub or Bitbucket, with the credentials in the checkout's origin URL.
 */
/** Checkouts that can read or merge this ticket's pull requests. */
function review_checkout_dirs(PDO $db, array $ticket): array
{
    $dirs = [];
    $projectId = (int) ($ticket['project_id'] ?? 0);
    if ($projectId > 0) {
        $project = project_by_id($db, $projectId);
        if (is_array($project)) {
            foreach (['directory', 'cypress_directory'] as $field) {
                $dir = (string) ($project[$field] ?? '');
                if ($dir !== '') {
                    $dirs[] = $dir;
                }
            }
        }
    }
    $env = getenv('REPO_PATH');
    if (is_string($env) && $env !== '') {
        $dirs[] = $env;
    }
    return array_values(array_unique($dirs));
}

function review_once(PDO $db, ?callable $lookup = null, ?array $projectIds = null, ?callable $merge = null): string
{
    // null checks every project. A list checks only those. Empty checks none.
    if ($projectIds !== null && $projectIds === []) {
        return '';
    }
    if ($lookup === null) {
        $lookup = static function (string $url, array $ticket = []) use ($db): ?array {
            // A ticket can have pull requests in the project checkout and in its Cypress checkout,
            // each on its own host. Each is read with the credentials of the checkout it belongs to.
            $dirs = review_checkout_dirs($db, $ticket);
            return $dirs === [] ? null : forge_review_snapshot($url, $dirs);
        };
    }
    $mergePr = $merge ?? static function (string $url, array $dirs): void {
        forge_merge_pr($url, $dirs);
    };
    $sql = "SELECT * FROM tickets
         WHERE (status = 'in_review'
            OR (status = 'todo' AND claim_boost > 0 AND pr_urls != ''))";
    $params = [];
    if ($projectIds !== null) {
        [$in, $params] = sql_int_in('project', $projectIds);
        $sql .= ' AND project_id IN (' . $in . ')';
    }
    $sql .= ' ORDER BY updated_at ASC, id ASC';
    $select = $db->prepare($sql);
    $select->execute($params);
    $rows = $select->fetchAll(PDO::FETCH_ASSOC);
    $notes = [];
    foreach ($rows as $ticket) {
        $projectId = (int) ($ticket['project_id'] ?? 0);
        $project = $projectId > 0 ? project_by_id($db, $projectId) : null;
        if ((string) $ticket['status'] === 'in_review' && is_array($project) && project_auto_approve($project)) {
            try {
                $dirs = review_checkout_dirs($db, $ticket);
                foreach (ticket_pr_list((string) ($ticket['pr_urls'] ?? '')) as $url) {
                    $mergePr($url, $dirs);
                }
                if (apply_review($db, $ticket, [
                    'action' => 'done',
                    'comments' => pr_comments_list((string) ($ticket['pr_comments'] ?? '')),
                    'note' => '',
                    'set_epoch' => false,
                ])) {
                    $notes[] = $ticket['ticket_key'] . ' merged';
                }
            } catch (Throwable $e) {
                $notes[] = $ticket['ticket_key'] . ' merge failed: ' . forge_redact(mb_substr($e->getMessage(), 0, 200));
            }
            continue;
        }
        $urls = ticket_pr_list((string) ($ticket['pr_urls'] ?? ''));
        if ($urls === []) {
            continue;
        }
        $snapshots = [];
        $failed = false;
        foreach ($urls as $url) {
            try {
                $snapshot = $lookup($url, $ticket);
            } catch (Throwable) {
                $snapshot = null;
            }
            if (!is_array($snapshot) || !is_string($snapshot['state'] ?? null)) {
                $failed = true;
                break;
            }
            $snapshots[] = $snapshot;
        }
        if ($failed) {
            $notes[] = $ticket['ticket_key'] . ' unreadable';
            continue;
        }
        $outcome = review_verdict(
            (string) ($ticket['review_epoch'] ?? ''),
            pr_comments_list((string) ($ticket['pr_comments'] ?? '')),
            $snapshots
        );
        $before = (string) $ticket['status'];
        if (!apply_review($db, $ticket, $outcome)) {
            continue;
        }
        if ($outcome['action'] === 'done') {
            $notes[] = $ticket['ticket_key'] . ' done';
        } elseif ($outcome['action'] === 'need_help') {
            $notes[] = $ticket['ticket_key'] . ' need_help';
        } elseif ($outcome['action'] === 'todo' && $before === 'in_review') {
            $notes[] = $ticket['ticket_key'] . ' to-do';
        } else {
            $notes[] = $ticket['ticket_key'] . ' comments saved';
        }
    }
    return implode(', ', $notes);
}

/** Text for the agent prompt. Empty when there is nothing to address. */
function review_comments_prompt(string $json): string
{
    $lines = [];
    foreach (pr_comments_list($json) as $row) {
        if (!review_comment_is_feedback($row)) {
            continue;
        }
        $body = trim((string) ($row['body'] ?? ''));
        if (strlen($body) > 1500) {
            $body = substr($body, 0, 1500) . '...';
        }
        $body = trim(preg_replace('/\s+/', ' ', $body) ?? $body);
        $author = trim((string) ($row['author'] ?? ''));
        $when = trim((string) ($row['created_at'] ?? ''));
        $url = (string) ($row['url'] ?? '');
        $line = '- ' . ($author !== '' ? $author : 'Reviewer');
        if ($when !== '') {
            $line .= ' at ' . $when;
        }
        $line .= ': ' . $body;
        if ($url !== '') {
            $line .= "\n  " . $url;
        }
        $lines[] = $line;
        if (count($lines) >= 20) {
            break;
        }
    }
    if ($lines === []) {
        return '';
    }
    return "Review comments on the open pull request. Address every one. They are saved on this ticket, and they are why it is back in to-do. Keep the same branch and update the same pull request.\n"
        . implode("\n", $lines) . "\n";
}
