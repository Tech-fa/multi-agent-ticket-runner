<?php

declare(strict_types=1);

require_once __DIR__ . '/github.php';
require_once __DIR__ . '/bitbucket.php';

/*
 * Pull requests on whichever host a checkout lives on. Each project (and its Cypress checkout) can be on
 * GitHub or Bitbucket; the host and the credentials both come from that checkout's origin URL.
 * GitHub falls back to GH_TOKEN when the origin carries no token. Bitbucket needs the token in the origin.
 */

/** 'github', 'bitbucket', or '' for a remote URL or a pull request URL. */
function forge_kind(string $url): string
{
    $url = trim($url);
    if (gh_parse_remote($url) !== null || gh_parse_pr_url($url) !== null) {
        return 'github';
    }
    if (bb_parse_remote($url) !== null || bb_parse_pr_url($url) !== null) {
        return 'bitbucket';
    }
    return '';
}

function forge_label(string $kind): string
{
    return $kind === 'bitbucket' ? 'Bitbucket' : ($kind === 'github' ? 'GitHub' : 'the git host');
}

/** The origin URL of a checkout, or null. */
function forge_remote(string $dir): ?string
{
    return $dir === '' || !is_dir($dir) ? null : gh_git($dir, 'remote get-url origin');
}

/** [owner or workspace, repo] of a remote or pull request URL, or null. */
function forge_repo(string $url): ?array
{
    $parts = gh_parse_remote($url) ?? gh_parse_pr_url($url) ?? bb_parse_remote($url) ?? bb_parse_pr_url($url);
    return $parts === null ? null : [strtolower((string) $parts[0]), strtolower((string) $parts[1])];
}

/** A token in a GitHub https remote (https://TOKEN@github.com/..., https://x-access-token:TOKEN@github.com/...). */
function forge_github_token(string $remote): string
{
    $parts = parse_url(trim($remote));
    if (!is_array($parts) || ($parts['scheme'] ?? '') !== 'https') {
        return '';
    }
    $pass = isset($parts['pass']) ? rawurldecode((string) $parts['pass']) : '';
    $user = isset($parts['user']) ? rawurldecode((string) $parts['user']) : '';
    if ($pass !== '') {
        return $pass;
    }
    return $user !== '' && $user !== 'git' ? $user : '';
}

/** Remove credentials from any URL in a message. */
function forge_redact(string $text): string
{
    $clean = preg_replace('#(https?://)[^@/\s]+@#', '$1', $text);
    return is_string($clean) ? $clean : $text;
}

/** Why pull requests cannot be opened or read from this checkout, or '' when they can. */
function forge_checkout_problem(string $dir): string
{
    $remote = forge_remote($dir);
    if ($remote === null) {
        return 'has no origin remote';
    }
    $kind = forge_kind($remote);
    if ($kind === '') {
        return 'has an origin that is neither GitHub nor Bitbucket';
    }
    if ($kind === 'bitbucket' && bb_auth_from_remote($remote) === null) {
        return 'has a Bitbucket origin without a token (use https://x-token-auth:TOKEN@bitbucket.org/WORKSPACE/REPO.git)';
    }
    if ($kind === 'github' && forge_github_token($remote) === '' && gh_token() === '') {
        return 'has a GitHub origin without a token, and GH_TOKEN is not set';
    }
    return '';
}

/**
 * Run $fn with gh using the token from this checkout's origin, when it has one.
 * @template T
 * @param callable(): T $fn
 * @return T
 */
function forge_with_github_token(string $remote, callable $fn): mixed
{
    $previous = $GLOBALS['TICKET_RUNNER_GH_TOKEN'] ?? null;
    $token = forge_github_token($remote);
    if ($token !== '') {
        $GLOBALS['TICKET_RUNNER_GH_TOKEN'] = $token;
    }
    try {
        return $fn();
    } finally {
        $GLOBALS['TICKET_RUNNER_GH_TOKEN'] = $previous;
    }
}

/** The Bitbucket client for a checkout, or null when its origin carries no token. */
function forge_bitbucket_client(string $remote, ?callable $http = null): ?callable
{
    $auth = bb_auth_from_remote($remote);
    return $auth === null ? null : bb_client($auth, $http);
}

/**
 * The checkout, among $dirs, whose origin is the repository of $prUrl. Null when none is.
 * @param string[] $dirs
 */
function forge_checkout_for_pr(string $prUrl, array $dirs): ?string
{
    $want = forge_repo($prUrl);
    if ($want === null) {
        return null;
    }
    foreach ($dirs as $dir) {
        $remote = forge_remote((string) $dir);
        if ($remote !== null && forge_kind($remote) === forge_kind($prUrl) && forge_repo($remote) === $want) {
            return (string) $dir;
        }
    }
    return null;
}

/**
 * State and body of a pull request, read with the credentials of the checkout it belongs to.
 * @param string[] $dirs
 * @return array{state:string,body:string}|null
 */
function forge_pr_lookup(string $url, array $dirs, ?callable $http = null): ?array
{
    $dir = forge_checkout_for_pr($url, $dirs);
    if ($dir === null) {
        return null;
    }
    $remote = (string) forge_remote($dir);
    if (forge_kind($url) === 'bitbucket') {
        $client = forge_bitbucket_client($remote, $http);
        return $client === null ? null : bb_pr_lookup($client, $url);
    }
    return forge_with_github_token($remote, fn (): ?array => gh_pr_lookup(gh_bin(), $dir, $url));
}

/**
 * Review snapshot of a pull request (state, review_decision, comments), or null when it cannot be read.
 * @param string[] $dirs
 */
function forge_review_snapshot(string $url, array $dirs, ?callable $http = null): ?array
{
    $dir = forge_checkout_for_pr($url, $dirs);
    if ($dir === null) {
        return null;
    }
    $remote = (string) forge_remote($dir);
    if (forge_kind($url) === 'bitbucket') {
        $client = forge_bitbucket_client($remote, $http);
        return $client === null ? null : bb_review_snapshot($client, $url);
    }
    return forge_with_github_token($remote, fn (): ?array => gh_review_snapshot(gh_bin(), $dir, $url));
}

/**
 * Merge a pull request with the credentials of the checkout it belongs to.
 * A pull request that is already merged is left as it is.
 *
 * @param string[] $dirs
 */
function forge_merge_pr(string $url, array $dirs, ?callable $http = null): void
{
    $url = trim($url);
    $dir = forge_checkout_for_pr($url, $dirs);
    if ($dir === null) {
        throw new RuntimeException('Could not merge the pull request: no checkout matches ' . $url . '.');
    }
    $remote = (string) forge_remote($dir);
    $known = forge_pr_lookup($url, [$dir], $http);
    $state = strtoupper((string) ($known['state'] ?? ''));
    if ($state === 'MERGED') {
        return;
    }
    if ($state === 'CLOSED') {
        throw new RuntimeException('Could not merge the pull request: ' . $url . ' is closed.');
    }
    if (forge_kind($url) === 'bitbucket') {
        $client = forge_bitbucket_client($remote, $http);
        if ($client === null) {
            throw new RuntimeException('Could not merge the pull request: the Bitbucket origin has no token.');
        }
        bb_merge_pr($client, $url);
        return;
    }
    forge_with_github_token($remote, static function () use ($dir, $url): void {
        gh_merge_pr(gh_bin(), $dir, $url);
    });
}

/** @param string[] $urls @return string[] */
function forge_pr_url_problems(array $urls): array
{
    $problems = [];
    $kept = 0;
    foreach ($urls as $url) {
        $url = trim((string) $url);
        if ($url === '') {
            continue;
        }
        $kept++;
        if (gh_parse_pr_url($url) === null && bb_parse_pr_url($url) === null) {
            $problems[] = $url . ' is not a pull request URL (https://github.com/OWNER/REPO/pull/N or https://bitbucket.org/WORKSPACE/REPO/pull-requests/N).';
        }
    }
    if ($kept === 0) {
        $problems[] = 'done requires a pull request URL.';
    }
    return $problems;
}

/** Text after "PR" on the board: the number of a pull request URL on either host, or null. */
function forge_pr_number(string $url): ?int
{
    $parts = gh_parse_pr_url($url) ?? bb_parse_pr_url($url);
    return $parts === null ? null : (int) $parts[2];
}
