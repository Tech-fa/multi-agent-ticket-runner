<?php

declare(strict_types=1);

function text_length(string $value): int
{
    return function_exists('mb_strlen') ? mb_strlen($value) : strlen($value);
}

function limit_tail(string $text, int $max, bool &$trimmed = false): string
{
    if (strlen($text) <= $max) {
        return $text;
    }
    $trimmed = true;
    return substr($text, -$max);
}

/** Reject a command that does not run a check. The board shows whatever command was accepted. */
function test_command_problems(string $command): array
{
    $command = trim($command);
    if ($command === '') {
        return ['A test command is required.'];
    }
    if (str_contains($command, "\0")) {
        return ['The test command is not valid.'];
    }
    if (strlen($command) > 500) {
        return ['The test command must be 500 characters or fewer.'];
    }
    if (preg_match('/\A(?:true|false|:|exit(?:\s+\d+)?|echo(?:\s+.*)?)\z/s', $command) === 1) {
        return ['That command does not test the ticket. Run the project tests.'];
    }
    return [];
}

function evidence_text(string $command, int $exitCode, string $stdout, string $stderr, ?string $capturedAt = null): string
{
    $trimmedOut = false;
    $trimmedErr = false;
    $stdout = limit_tail($stdout, 16000, $trimmedOut);
    $stderr = limit_tail($stderr, 4000, $trimmedErr);
    if ($trimmedOut) {
        $stdout = "[truncated]\n" . $stdout;
    }
    if ($trimmedErr) {
        $stderr = "[truncated]\n" . $stderr;
    }
    $when = $capturedAt ?? gmdate('c');
    $text = "Command: {$command}\nResult: exit {$exitCode}\nCaptured: {$when}\nOutput:\n{$stdout}";
    if (trim($stderr) !== '') {
        $text .= "\nStderr:\n{$stderr}";
    }
    return $text;
}

function evidence_problems(string $evidence): array
{
    $evidence = trim($evidence);
    if ($evidence === '') {
        return ['Testing evidence is required.'];
    }
    $problems = [];
    if (preg_match('/^Command:[ \t]*\S/m', $evidence) !== 1) {
        $problems[] = 'Evidence needs a Command: line.';
    }
    if (preg_match('/^Result:[ \t]*exit 0\b/m', $evidence) !== 1) {
        $problems[] = 'Evidence needs a Result: line of "exit 0". A failing run cannot be marked done.';
    }
    if (preg_match('/^Output:/m', $evidence) !== 1) {
        $problems[] = 'Evidence needs an Output: section.';
    }
    return $problems;
}

/**
 * @param array{code:int,stdout:string,stderr:string} $captured
 */
function finish_evidence(string $command, array $captured): string
{
    $text = evidence_text($command, (int) $captured['code'], (string) $captured['stdout'], (string) $captured['stderr']);
    if ((int) $captured['code'] !== 0) {
        throw new RuntimeException("Tests failed.\n" . $text);
    }
    $problems = evidence_problems($text);
    if ($problems !== []) {
        throw new RuntimeException(implode(' ', $problems));
    }
    return $text;
}

/**
 * Run $command in $cwd through /bin/sh. Returns the exit code and the tail of both streams.
 *
 * @return array{code:int,stdout:string,stderr:string}
 */
function capture_command(string $cwd, string $command, int $timeoutSeconds, ?callable $tick = null): array
{
    $command = trim($command);
    $problems = test_command_problems($command);
    if ($problems !== []) {
        throw new InvalidArgumentException($problems[0]);
    }
    if (!is_dir($cwd)) {
        throw new InvalidArgumentException('The repo path is not a directory.');
    }
    if ($timeoutSeconds < 1) {
        throw new InvalidArgumentException('Timeout must be at least one second.');
    }

    $process = proc_open(
        ['/bin/sh', '-c', $command],
        [1 => ['pipe', 'w'], 2 => ['pipe', 'w']],
        $pipes,
        $cwd
    );
    if (!is_resource($process)) {
        throw new RuntimeException('Could not run the test command.');
    }

    stream_set_blocking($pipes[1], false);
    stream_set_blocking($pipes[2], false);
    $stdout = '';
    $stderr = '';
    $started = time();
    $timedOut = false;
    $exit = 1;
    $lastTick = time();

    try {
        while (true) {
            if ($tick !== null && time() - $lastTick >= 30) {
                $lastTick = time();
                $tick();
            }
            $stdout .= (string) stream_get_contents($pipes[1]);
            $stderr .= (string) stream_get_contents($pipes[2]);
            if (strlen($stdout) > 200000) {
                $stdout = substr($stdout, -16000);
            }
            if (strlen($stderr) > 80000) {
                $stderr = substr($stderr, -4000);
            }
            $status = proc_get_status($process);
            if (!$status['running']) {
                $exit = (int) $status['exitcode'];
                break;
            }
            if ((time() - $started) >= $timeoutSeconds) {
                $timedOut = true;
                proc_terminate($process);
                usleep(200000);
                $still = proc_get_status($process);
                if ($still['running']) {
                    proc_terminate($process, 9);
                }
                break;
            }
            usleep(50000);
        }
        $stdout .= (string) stream_get_contents($pipes[1]);
        $stderr .= (string) stream_get_contents($pipes[2]);
    } finally {
        fclose($pipes[1]);
        fclose($pipes[2]);
        proc_close($process);
    }

    if ($timedOut) {
        throw new RuntimeException('The test command timed out after ' . $timeoutSeconds . ' seconds.');
    }
    if ($exit < 0) {
        $exit = 1;
    }
    return ['code' => $exit, 'stdout' => $stdout, 'stderr' => $stderr];
}
