<?php

declare(strict_types=1);

/*
 * Bitbucket Cloud pull requests over the REST API 2.0.
 * Credentials come from the checkout's origin URL:
 *   https://x-token-auth:TOKEN@bitbucket.org/ws/repo.git   (repository, project or workspace access token: Bearer)
 *   https://USER:APP_PASSWORD_OR_API_TOKEN@bitbucket.org/ws/repo.git   (Basic)
 * Requests go through a callable so tests can replace HTTP. Tokens never appear in errors.
 */

const BB_API = 'https://api.bitbucket.org/2.0';

/** Split a git remote URL into [workspace, repo], or null when it is not Bitbucket. */
function bb_parse_remote(string $remote): ?array
{
    $remote = trim($remote);
    if (preg_match('#\Ahttps://(?:[^@/\s]*@)?bitbucket\.org/([^/\s]+)/([^/\s]+?)(?:\.git)?/?\z#', $remote, $m) === 1
        || preg_match('#\Agit@bitbucket\.org:([^/\s]+)/([^/\s]+?)(?:\.git)?\z#', $remote, $m) === 1
        || preg_match('#\Assh://(?:git@)?bitbucket\.org/([^/\s]+)/([^/\s]+?)(?:\.git)?/?\z#', $remote, $m) === 1) {
        return [$m[1], $m[2]];
    }
    return null;
}

/** Split a Bitbucket pull request URL into [workspace, repo, id], or null. */
function bb_parse_pr_url(string $url): ?array
{
    if (preg_match('#\Ahttps://bitbucket\.org/([^/\s]+)/([^/\s]+)/pull-requests/(\d+)(?:/[^\s]*)?\z#', trim($url), $m) !== 1) {
        return null;
    }
    return [$m[1], $m[2], (int) $m[3]];
}

/**
 * The Authorization header value for the credentials in a remote URL, or null when it carries none.
 */
function bb_auth_from_remote(string $remote): ?string
{
    $parts = parse_url(trim($remote));
    if (!is_array($parts) || ($parts['scheme'] ?? '') !== 'https') {
        return null;
    }
    $user = isset($parts['user']) ? rawurldecode((string) $parts['user']) : '';
    $pass = isset($parts['pass']) ? rawurldecode((string) $parts['pass']) : '';
    if ($pass === '') {
        return null;
    }
    if ($user === '' || $user === 'x-token-auth') {
        return 'Bearer ' . $pass;
    }
    return 'Basic ' . base64_encode($user . ':' . $pass);
}

/** Bitbucket states are OPEN, MERGED, DECLINED, SUPERSEDED. The app knows OPEN, MERGED, CLOSED. */
function bb_normalize_state(string $state): string
{
    $state = strtoupper($state);
    return in_array($state, ['DECLINED', 'SUPERSEDED'], true) ? 'CLOSED' : $state;
}

/**
 * @return array{0:int,1:?array} HTTP status and decoded JSON (null when empty or not JSON)
 */
function bb_http(string $method, string $url, string $auth, ?array $payload = null): array
{
    $ch = curl_init($url);
    $headers = ['Authorization: ' . $auth, 'Accept: application/json'];
    $options = [
        CURLOPT_CUSTOMREQUEST => $method,
        CURLOPT_RETURNTRANSFER => true,
        CURLOPT_TIMEOUT => 30,
        CURLOPT_CONNECTTIMEOUT => 10,
    ];
    if ($payload !== null) {
        $headers[] = 'Content-Type: application/json';
        $options[CURLOPT_POSTFIELDS] = json_encode($payload, JSON_THROW_ON_ERROR);
    }
    $options[CURLOPT_HTTPHEADER] = $headers;
    curl_setopt_array($ch, $options);
    $raw = curl_exec($ch);
    $status = (int) curl_getinfo($ch, CURLINFO_RESPONSE_CODE);
    $error = curl_error($ch);
    curl_close($ch);
    if ($raw === false) {
        throw new RuntimeException('Bitbucket request failed: ' . $error);
    }
    $data = json_decode((string) $raw, true);
    return [$status, is_array($data) ? $data : null];
}

/**
 * A client bound to one set of credentials: fn(method, path or absolute URL, ?payload) => [status, data].
 */
function bb_client(string $auth, ?callable $http = null): callable
{
    $http ??= 'bb_http';
    return static function (string $method, string $path, ?array $payload = null) use ($auth, $http): array {
        $url = str_starts_with($path, 'https://') ? $path : BB_API . $path;
        if (!str_starts_with($url, BB_API . '/')) {
            throw new RuntimeException('Refusing to send Bitbucket credentials to another host.');
        }
        return $http($method, $url, $auth, $payload);
    };
}

function bb_error(int $status, ?array $data, string $what): RuntimeException
{
    $message = $data['error']['message'] ?? null;
    return new RuntimeException($what . ': Bitbucket returned ' . $status . (is_string($message) ? ' (' . $message . ')' : '') . '.');
}

function bb_repo_path(string $workspace, string $repo): string
{
    return '/repositories/' . rawurlencode($workspace) . '/' . rawurlencode($repo);
}

function bb_create_pr(callable $client, string $workspace, string $repo, string $head, string $base, string $title, string $body): string
{
    [$status, $data] = $client('POST', bb_repo_path($workspace, $repo) . '/pullrequests', [
        'title' => $title,
        'description' => $body,
        'source' => ['branch' => ['name' => $head]],
        'destination' => ['branch' => ['name' => $base]],
        'close_source_branch' => false,
    ]);
    $url = $data['links']['html']['href'] ?? null;
    if ($status < 200 || $status >= 300 || !is_string($url)) {
        throw bb_error($status, $data, 'Could not open the pull request');
    }
    return $url;
}

/** @return string[] URLs of open pull requests from $head into $base. */
function bb_list_prs(callable $client, string $workspace, string $repo, string $head, string $base): array
{
    $q = 'state="OPEN" AND source.branch.name="' . addcslashes($head, '"\\') . '" AND destination.branch.name="' . addcslashes($base, '"\\') . '"';
    [$status, $data] = $client('GET', bb_repo_path($workspace, $repo) . '/pullrequests?q=' . rawurlencode($q));
    if ($status !== 200 || $data === null) {
        throw bb_error($status, $data, 'Could not list pull requests');
    }
    $urls = [];
    foreach ($data['values'] ?? [] as $pr) {
        if (is_string($pr['links']['html']['href'] ?? null)) {
            $urls[] = $pr['links']['html']['href'];
        }
    }
    return $urls;
}

function bb_merge_pr(callable $client, string $url): void
{
    $parts = bb_parse_pr_url($url);
    if ($parts === null) {
        throw new InvalidArgumentException($url . ' is not a Bitbucket pull request URL.');
    }
    [$status, $data] = $client('POST', bb_repo_path($parts[0], $parts[1]) . '/pullrequests/' . $parts[2] . '/merge', [
        'close_source_branch' => false,
        'merge_strategy' => 'merge_commit',
    ]);
    if ($status < 200 || $status >= 300) {
        throw bb_error($status, $data, 'Could not merge the pull request');
    }
}

function bb_update_body(callable $client, string $url, string $body): void
{
    $parts = bb_parse_pr_url($url);
    if ($parts === null) {
        throw new InvalidArgumentException('--url must be a Bitbucket pull request URL.');
    }
    [$status, $data] = $client('PUT', bb_repo_path($parts[0], $parts[1]) . '/pullrequests/' . $parts[2], ['description' => $body]);
    if ($status < 200 || $status >= 300) {
        throw bb_error($status, $data, 'Could not update the pull request');
    }
}

/** @return array{state:string,body:string}|null */
function bb_pr_lookup(callable $client, string $url): ?array
{
    $parts = bb_parse_pr_url($url);
    if ($parts === null) {
        return null;
    }
    try {
        [$status, $data] = $client('GET', bb_repo_path($parts[0], $parts[1]) . '/pullrequests/' . $parts[2]);
    } catch (RuntimeException) {
        return null;
    }
    if ($status !== 200 || !is_string($data['state'] ?? null)) {
        return null;
    }
    return ['state' => bb_normalize_state($data['state']), 'body' => (string) ($data['description'] ?? '')];
}

/**
 * The review snapshot the review loop expects: state, review_decision, comments.
 * APPROVED when at least one participant approved and nobody requested changes.
 * A participant who requested changes becomes a CHANGES_REQUESTED comment, so the ticket goes back.
 *
 * @return array{state:string,review_decision:string,comments:list<array<string, mixed>>}|null
 */
function bb_review_snapshot(callable $client, string $url): ?array
{
    $parts = bb_parse_pr_url($url);
    if ($parts === null) {
        return null;
    }
    $path = bb_repo_path($parts[0], $parts[1]) . '/pullrequests/' . $parts[2];
    try {
        [$status, $pr] = $client('GET', $path);
        if ($status !== 200 || !is_string($pr['state'] ?? null)) {
            return null;
        }
        $comments = [];
        $approved = false;
        $changes = false;
        foreach ($pr['participants'] ?? [] as $p) {
            if (!is_array($p)) {
                continue;
            }
            $state = strtolower((string) ($p['state'] ?? ''));
            if (($p['approved'] ?? false) === true || $state === 'approved') {
                $approved = true;
            }
            if ($state === 'changes_requested') {
                $changes = true;
                $user = is_array($p['user'] ?? null) ? $p['user'] : [];
                $comments[] = review_store_comment([
                    'id' => 'changes:' . (string) ($user['account_id'] ?? $user['uuid'] ?? $user['display_name'] ?? '') . ':' . (string) ($p['participated_on'] ?? ''),
                    'author' => (string) ($user['display_name'] ?? 'Reviewer'),
                    'body' => '',
                    'created_at' => (string) ($p['participated_on'] ?? ''),
                    'url' => $url,
                    'kind' => 'review',
                    'state' => 'CHANGES_REQUESTED',
                ]);
            }
        }
        $next = $path . '/comments?pagelen=100';
        for ($page = 0; $next !== null && $page < 20; $page++) {
            [$cs, $cd] = $client('GET', $next);
            if ($cs !== 200 || $cd === null) {
                return null;
            }
            foreach ($cd['values'] ?? [] as $c) {
                if (!is_array($c) || ($c['deleted'] ?? false) === true || !isset($c['id'])) {
                    continue;
                }
                $user = is_array($c['user'] ?? null) ? $c['user'] : [];
                $isBot = strtolower((string) ($user['type'] ?? '')) === 'app_user';
                $row = review_store_comment([
                    'id' => (is_array($c['inline'] ?? null) ? 'inline:' : '') . (string) $c['id'],
                    'author' => (string) ($user['display_name'] ?? ''),
                    'body' => (string) ($c['content']['raw'] ?? ''),
                    'created_at' => (string) ($c['created_on'] ?? ''),
                    'url' => (string) ($c['links']['html']['href'] ?? ''),
                    'kind' => is_array($c['inline'] ?? null) ? 'inline' : 'comment',
                    'state' => '',
                ]);
                $comments[] = $row + ['bot' => $isBot];
            }
            $next = is_string($cd['next'] ?? null) ? $cd['next'] : null;
        }
    } catch (RuntimeException) {
        return null;
    }
    return [
        'state' => bb_normalize_state((string) $pr['state']),
        'review_decision' => $approved && !$changes ? 'APPROVED' : ($changes ? 'CHANGES_REQUESTED' : ''),
        'comments' => merge_pr_comments([], $comments),
    ];
}
