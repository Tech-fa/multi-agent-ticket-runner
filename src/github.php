<?php

declare(strict_types=1);

/** Split a git remote URL into [owner, repo], or null when it is not GitHub. */
function gh_parse_remote(string $remote): ?array
{
    $remote = trim($remote);
    if (preg_match('#\Ahttps://(?:[^@/\s]*@)?github\.com/([^/\s]+)/([^/\s]+?)(?:\.git)?/?\z#', $remote, $m) === 1
        || preg_match('#\Agit@github\.com:([^/\s]+)/([^/\s]+?)(?:\.git)?\z#', $remote, $m) === 1
        || preg_match('#\Assh://(?:git@)?github\.com/([^/\s]+)/([^/\s]+?)(?:\.git)?/?\z#', $remote, $m) === 1) {
        return [$m[1], $m[2]];
    }
    return null;
}

/** Split a GitHub pull request URL into [owner, repo, number], or null. */
function gh_parse_pr_url(string $url): ?array
{
    if (preg_match('#\Ahttps://github\.com/([^/\s]+)/([^/\s]+)/pull/(\d+)/?\z#', $url, $m) !== 1) {
        return null;
    }
    return [$m[1], $m[2], (int) $m[3]];
}

/** gh prints OPEN, MERGED, or CLOSED. */
function gh_normalize_state(string $state): string
{
    return strtoupper($state);
}

function gh_pr_create_command(string $gh, string $base, string $head, string $title, string $body, string $bodyFile): array
{
    $command = [$gh, 'pr', 'create', '--base', $base, '--head', $head, '--title', $title];
    if ($bodyFile !== '') {
        $command[] = '--body-file';
        $command[] = $bodyFile;
    } else {
        $command[] = '--body';
        $command[] = $body;
    }
    return $command;
}

function gh_pr_list_command(string $gh, string $base, string $head): array
{
    return [$gh, 'pr', 'list', '--base', $base, '--head', $head, '--state', 'open', '--json', 'url'];
}

function gh_pr_merge_command(string $gh, string $url): array
{
    return [$gh, 'pr', 'merge', $url, '--merge'];
}

function gh_pr_body_command(string $gh, string $url, string $body, string $bodyFile): array
{
    $command = [$gh, 'pr', 'edit', $url];
    if ($bodyFile !== '') {
        $command[] = '--body-file';
        $command[] = $bodyFile;
    } else {
        $command[] = '--body';
        $command[] = $body;
    }
    return $command;
}

function gh_extract_pr_url(string $stdout): string
{
    if (preg_match('#https://github\.com/[^/\s]+/[^/\s]+/pull/\d+#', $stdout, $m) === 1) {
        return $m[0];
    }
    throw new RuntimeException('gh did not return a pull request URL.');
}

/** @return string[] */
function gh_pr_urls_from_json(string $stdout): array
{
    try {
        $data = json_decode($stdout, true, 512, JSON_THROW_ON_ERROR);
    } catch (JsonException) {
        throw new RuntimeException('gh did not return JSON.');
    }
    if (!is_array($data)) {
        throw new RuntimeException('gh did not return a list of pull requests.');
    }
    $urls = [];
    foreach ($data as $row) {
        if (is_array($row) && isset($row['url']) && is_string($row['url'])) {
            $urls[] = $row['url'];
        }
    }
    return $urls;
}

/** Run git in a checkout and return trimmed stdout, or null on failure. $args is a fixed git invocation, not user text. */
function gh_git(string $dir, string $args): ?string
{
    $out = [];
    exec('git -C ' . escapeshellarg($dir) . ' ' . $args . ' 2>/dev/null', $out, $code);
    if ($code !== 0 || $out === []) {
        return null;
    }
    return trim(implode("\n", $out));
}

/** Token from GH_TOKEN. Blank, or any value with whitespace, counts as unset. */
function gh_token(): string
{
    // A token taken from the checkout's origin URL (see forge_with_github_token) wins over GH_TOKEN.
    $override = $GLOBALS['TICKET_RUNNER_GH_TOKEN'] ?? null;
    if (is_string($override) && $override !== '' && preg_match('/\s/', $override) !== 1) {
        return $override;
    }
    $token = getenv('GH_TOKEN');
    if (!is_string($token)) {
        return '';
    }
    $token = trim($token);
    if ($token === '' || preg_match('/\s/', $token) === 1) {
        return '';
    }
    return $token;
}

/** Environment for a gh child. A blank GH_TOKEN is removed so it is not sent. */
function gh_child_env(): array
{
    $env = getenv();
    if (!is_array($env)) {
        $env = [];
    }
    $clean = [];
    foreach ($env as $key => $value) {
        if (is_string($key) && is_string($value)) {
            $clean[$key] = $value;
        }
    }
    $token = gh_token();
    if ($token === '') {
        unset($clean['GH_TOKEN']);
    } else {
        $clean['GH_TOKEN'] = $token;
    }
    return $clean;
}

function gh_redact(string $text): string
{
    $token = gh_token();
    if ($token === '') {
        return $text;
    }
    return forge_redact(str_replace($token, '[token]', $text));
}

/** @return array{code:int,stdout:string,stderr:string} */
function gh_run(string $cwd, array $argv): array
{
    $process = proc_open(
        $argv,
        [1 => ['pipe', 'w'], 2 => ['pipe', 'w']],
        $pipes,
        $cwd === '' ? null : $cwd,
        gh_child_env()
    );
    if (!is_resource($process)) {
        throw new RuntimeException('Could not run gh.');
    }
    $stdout = stream_get_contents($pipes[1]);
    $stderr = stream_get_contents($pipes[2]);
    fclose($pipes[1]);
    fclose($pipes[2]);
    $code = proc_close($process);
    return [
        'code' => $code,
        'stdout' => is_string($stdout) ? $stdout : '',
        'stderr' => is_string($stderr) ? $stderr : '',
    ];
}

function gh_fail(array $result, string $what): void
{
    $detail = trim($result['stderr']) !== '' ? trim($result['stderr']) : trim($result['stdout']);
    $detail = trim(substr(gh_redact($detail), 0, 300));
    throw new RuntimeException($what . ($detail !== '' ? ': ' . $detail : '.'));
}

function gh_create_pr(string $gh, string $cwd, string $base, string $head, string $title, string $body, string $bodyFile): string
{
    $result = gh_run($cwd, gh_pr_create_command($gh, $base, $head, $title, $body, $bodyFile));
    if ($result['code'] !== 0) {
        gh_fail($result, 'Could not open the pull request');
    }
    return gh_extract_pr_url($result['stdout']);
}

/** @return string[] */
function gh_list_prs(string $gh, string $cwd, string $base, string $head): array
{
    $result = gh_run($cwd, gh_pr_list_command($gh, $base, $head));
    if ($result['code'] !== 0) {
        gh_fail($result, 'Could not list pull requests');
    }
    return gh_pr_urls_from_json($result['stdout']);
}

function gh_merge_pr(string $gh, string $cwd, string $url): void
{
    if (gh_parse_pr_url($url) === null) {
        throw new InvalidArgumentException($url . ' is not a GitHub pull request URL.');
    }
    $result = gh_run($cwd, gh_pr_merge_command($gh, $url));
    if ($result['code'] !== 0) {
        gh_fail($result, 'Could not merge the pull request');
    }
}

function gh_update_body(string $gh, string $cwd, string $url, string $body, string $bodyFile): void
{
    $result = gh_run($cwd, gh_pr_body_command($gh, $url, $body, $bodyFile));
    if ($result['code'] !== 0) {
        gh_fail($result, 'Could not update the pull request');
    }
}

/** @return array{state:string,body:string}|null */
function gh_pr_lookup(string $gh, string $cwd, string $url): ?array
{
    if (gh_parse_pr_url($url) === null) {
        return null;
    }
    try {
        $result = gh_run($cwd, [$gh, 'pr', 'view', $url, '--json', 'state,body']);
    } catch (RuntimeException) {
        return null;
    }
    if ($result['code'] !== 0) {
        return null;
    }
    try {
        $data = json_decode($result['stdout'], true, 512, JSON_THROW_ON_ERROR);
    } catch (JsonException) {
        return null;
    }
    if (!is_array($data) || !is_string($data['state'] ?? null)) {
        return null;
    }
    return [
        'state' => gh_normalize_state($data['state']),
        'body' => (string) ($data['body'] ?? ''),
    ];
}

/** Parse ghpr.php arguments: a command, then --name value pairs. */
function parse_ghpr_args(array $argv): array
{
    $command = $argv[1] ?? '';
    if (!in_array($command, ['create', 'list', 'body'], true)) {
        throw new InvalidArgumentException('Usage: pr.php create --base BRANCH --title TITLE (--body TEXT | --body-file PATH) [--head BRANCH]  |  pr.php list --base BRANCH [--head BRANCH]  |  pr.php body --url URL (--body TEXT | --body-file PATH)');
    }
    $args = [
        'command' => $command,
        'base' => '',
        'head' => '',
        'title' => '',
        'body' => '',
        'body_file' => '',
        'url' => '',
    ];
    $count = count($argv);
    for ($i = 2; $i < $count; $i += 2) {
        $name = str_replace('-', '_', ltrim((string) $argv[$i], '-'));
        if (!array_key_exists($name, $args) || $name === 'command' || !isset($argv[$i + 1])) {
            throw new InvalidArgumentException('Bad argument: ' . $argv[$i]);
        }
        $args[$name] = (string) $argv[$i + 1];
    }
    if ($command === 'list' && $args['base'] === '') {
        throw new InvalidArgumentException('--base is required.');
    }
    if ($command === 'create' && $args['base'] === '') {
        throw new InvalidArgumentException('--base is required. Always name the base branch.');
    }
    if ($command === 'create' && $args['title'] === '') {
        throw new InvalidArgumentException('--title is required.');
    }
    if ($command === 'body' && $args['url'] === '') {
        throw new InvalidArgumentException('--url is required.');
    }
    if ($command !== 'list') {
        $hasBody = $args['body'] !== '';
        $hasFile = $args['body_file'] !== '';
        if ($hasBody === $hasFile) {
            throw new InvalidArgumentException('Pass exactly one of --body or --body-file.');
        }
    }
    return $args;
}
