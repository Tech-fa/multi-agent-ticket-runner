<?php

declare(strict_types=1);

/**
 * Open, find, or update a pull request for the checkout in the current directory, on GitHub or Bitbucket.
 * The host and the credentials come from the checkout's origin URL.
 *
 *   php pr.php create --base main --title "T-1: fix" (--body TEXT | --body-file PATH) [--head T-1]
 *   php pr.php list --base main [--head T-1]
 *   php pr.php body --url PULL_REQUEST_URL (--body TEXT | --body-file PATH)
 *
 * --head defaults to the checked-out branch. create prints the pull request URL.
 * list prints each open pull request from head to base, one URL per line.
 */

if (PHP_SAPI !== 'cli') {
    http_response_code(404);
    exit(1);
}

require dirname(__DIR__) . '/src/bootstrap.php';

try {
    boot();
    $args = parse_ghpr_args($argv);
    $cwd = (string) getcwd();
    $problem = forge_checkout_problem($cwd);
    if ($problem !== '') {
        throw new RuntimeException('This checkout ' . $problem . '.');
    }
    $remote = (string) forge_remote($cwd);
    $kind = forge_kind($remote);
    if ($args['body_file'] !== '' && !is_file($args['body_file'])) {
        throw new RuntimeException('Body file was not found.');
    }
    $body = $args['body_file'] !== '' ? (string) file_get_contents($args['body_file']) : $args['body'];
    if ($args['command'] === 'body' && forge_kind($args['url']) !== $kind) {
        throw new InvalidArgumentException('--url must be a ' . forge_label($kind) . ' pull request of this checkout.');
    }
    $head = $args['head'] !== '' ? $args['head'] : (string) gh_git($cwd, 'rev-parse --abbrev-ref HEAD');
    if ($args['command'] !== 'body' && ($head === '' || $head === 'HEAD')) {
        throw new RuntimeException('Could not tell which branch to use. Pass --head.');
    }

    if ($kind === 'bitbucket') {
        $client = forge_bitbucket_client($remote);
        [$workspace, $repo] = bb_parse_remote($remote);
        if ($args['command'] === 'body') {
            bb_update_body($client, $args['url'], $body);
            $out = [$args['url']];
        } elseif ($args['command'] === 'list') {
            $out = bb_list_prs($client, $workspace, $repo, $head, $args['base']);
        } else {
            $out = [bb_create_pr($client, $workspace, $repo, $head, $args['base'], $args['title'], $body)];
        }
    } else {
        $out = forge_with_github_token($remote, function () use ($args, $cwd, $head): array {
            $gh = gh_bin();
            if ($args['command'] === 'body') {
                gh_update_body($gh, $cwd, $args['url'], $args['body'], $args['body_file']);
                return [$args['url']];
            }
            if ($args['command'] === 'list') {
                return gh_list_prs($gh, $cwd, $args['base'], $head);
            }
            return [gh_create_pr($gh, $cwd, $args['base'], $head, $args['title'], $args['body'], $args['body_file'])];
        });
    }
    foreach ($out as $url) {
        fwrite(STDOUT, $url . "\n");
    }
} catch (Throwable $e) {
    fwrite(STDERR, forge_redact($e->getMessage()) . "\n");
    exit(1);
}
