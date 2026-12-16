<?php

declare(strict_types=1);

// The big picture of the imported backlog: overview, architecture, build path, an item explorer and the glossary.
// Login required. Everything comes from the database, so statuses are live.

require dirname(__DIR__) . '/src/bootstrap.php';
require dirname(__DIR__) . '/src/web.php';
require_once dirname(__DIR__) . '/src/chrome.php';

boot();
web_start();

try {
    $db = open_database();
    $username = env_value('APP_USERNAME');
} catch (Throwable) {
    http_response_code(500);
    echo '<!DOCTYPE html><html lang="en"><meta charset="utf-8"><title>Map</title><p>This app is not configured.</p></html>';
    exit;
}
if (!(isset($_SESSION['user']) && same($username, (string) $_SESSION['user']))) {
    header('Location: index.php', true, 302);
    exit;
}

$project = current_project($db);
$data = map_view_data($db, $project === null ? 0 : (int) $project['id']);
$ov = $data['overview'];
$items = [];
foreach ($data['items'] as $item) {
    $items[$item['id']] = $item;
}
$counts = ['todo' => 0, 'in_progress' => 0, 'in_review' => 0, 'need_help' => 0, 'done' => 0];
$days = 0.0;
foreach ($items as $item) {
    $counts[$item['st']] = ($counts[$item['st']] ?? 0) + 1;
    $days += $item['d'];
}
$phaseTitles = [];
foreach (($ov['phases'] ?? []) as $phase) {
    if (is_array($phase) && isset($phase['phase'])) {
        $phaseTitles[(int) $phase['phase']] = (string) ($phase['title'] ?? '');
    }
}
$phaseNumbers = array_values(array_unique(array_map(fn (array $i): int => $i['p'], $items)));
sort($phaseNumbers);

/** One item reference chip. Links into the explorer on this page. */
function map_ref(string $id, array $items): string
{
    if (!isset($items[$id])) {
        return '<span class="ref">' . e($id) . '</span>';
    }
    return '<a class="ref st-' . e($items[$id]['st']) . '" href="#' . e($id) . '" data-id="' . e($id) . '" title="' . e($items[$id]['t']) . '">' . e($id) . '</a>';
}

/** @param mixed $refs */
function map_refs(mixed $refs, array $items): string
{
    if (!is_array($refs) || $refs === []) {
        return '';
    }
    return '<span class="refs">' . implode('', array_map(fn ($r): string => map_ref((string) $r, $items), $refs)) . '</span>';
}

$json = json_encode($data, JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE | JSON_HEX_TAG | JSON_HEX_AMP);
$projects = list_projects($db);
$token = csrf_token();

?>
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta name="robots" content="noindex">
    <title>Map · Ticket runner</title>
    <link rel="stylesheet" href="style.css">
    <link rel="stylesheet" href="map.css">
</head>
<body class="app">
<?php chrome_begin($projects, $project, 'map', $token); ?>
<main class="map">
<?php if ($items === []): ?>
    <h1>Map</h1>
    <p class="lede">No work items yet. Import a work items file on the <a href="index.php<?= $project === null ? '' : '?project=' . (int) $project['id'] ?>">board</a> or with <code>php bin/import.php</code>.</p>
<?php else: ?>
    <section class="read">
        <p class="eyebrow">Backlog <?= e((string) $data['version']) ?> · imported <?= e(substr((string) $data['imported_at'], 0, 10)) ?></p>
        <h1><?= e((string) ($data['project'] !== '' ? $data['project'] : 'Backlog')) ?></h1>
        <?php if (($ov['summary'] ?? '') !== ''): ?><p class="lede"><?= e((string) $ov['summary']) ?></p><?php endif; ?>
        <dl class="stats">
            <div><dt>Work items</dt><dd><?= count($items) ?></dd></div>
            <div><dt>Done</dt><dd><?= (int) $counts['done'] ?></dd></div>
            <div><dt>In progress</dt><dd><?= (int) $counts['in_progress'] ?></dd></div>
            <div><dt>In review</dt><dd><?= (int) $counts['in_review'] ?></dd></div>
            <div><dt>Blocked</dt><dd><?= (int) $counts['need_help'] ?></dd></div>
            <div><dt>Engineer-days</dt><dd><?= e(days_label($days)) ?></dd></div>
            <div><dt>Critical path</dt><dd><?= e(days_label((float) $data['critical_days'])) ?> days</dd></div>
        </dl>
    </section>

    <?php if (!empty($ov['commitments'])): ?>
    <section>
        <h2>Commitments</h2>
        <div class="commit">
        <?php foreach ($ov['commitments'] as $c): ?>
            <div><h3><?= e((string) ($c['title'] ?? '')) ?></h3><p><?= e((string) ($c['text'] ?? '')) ?></p><?= map_refs($c['refs'] ?? [], $items) ?></div>
        <?php endforeach; ?>
        </div>
    </section>
    <?php endif; ?>

    <?php if (!empty($ov['session_flow'])): ?>
    <section>
        <h2>One audit, end to end</h2>
        <ol class="flow">
        <?php foreach ($ov['session_flow'] as $step): ?>
            <li><h3><?= e((string) ($step['title'] ?? '')) ?></h3><p><?= e((string) ($step['text'] ?? '')) ?></p><?= map_refs($step['refs'] ?? [], $items) ?></li>
        <?php endforeach; ?>
        </ol>
    </section>
    <?php endif; ?>

    <?php $arch = is_array($ov['architecture'] ?? null) ? $ov['architecture'] : []; if (!empty($arch['layers'])): ?>
    <section>
        <h2>Architecture</h2>
        <?php if (($arch['boundary'] ?? '') !== ''): ?><p class="read muted"><?= e((string) $arch['boundary']) ?></p><?php endif; ?>
        <div class="arch-wrap"><div class="arch">
            <div class="zone"><span class="zlabel">Sandbox · trusted</span>
            <?php foreach ($arch['layers'] as $layer): ?>
                <div class="layer kind-<?= e((string) ($layer['kind'] ?? 'normal')) ?>"><b><?= e((string) ($layer['name'] ?? '')) ?></b><span><?= e((string) ($layer['text'] ?? '')) ?></span><?= map_refs($layer['refs'] ?? [], $items) ?></div>
            <?php endforeach; ?>
            </div>
            <?php if (is_array($arch['external'] ?? null)): ?>
            <div class="cloud"><b><?= e((string) ($arch['external']['name'] ?? '')) ?></b><span><?= e((string) ($arch['external']['text'] ?? '')) ?></span><?= map_refs($arch['external']['refs'] ?? [], $items) ?></div>
            <?php endif; ?>
        </div></div>
    </section>
    <?php endif; ?>

    <?php $stack = $data['tech_stack']['choices'] ?? []; if (is_array($stack) && $stack !== []): ?>
    <section>
        <h2>Tech stack</h2>
        <?php if (($data['tech_stack']['note'] ?? '') !== ''): ?><p class="read muted"><?= e((string) $data['tech_stack']['note']) ?></p><?php endif; ?>
        <dl class="stack">
        <?php foreach ($stack as $choice): ?>
            <div><dt><?= e((string) ($choice['area'] ?? '')) ?></dt><dd><?= e((string) ($choice['choice'] ?? '')) ?></dd></div>
        <?php endforeach; ?>
        </dl>
    </section>
    <?php endif; ?>

    <?php $mx = is_array($ov['masking_example'] ?? null) ? $ov['masking_example'] : []; if (($mx['before'] ?? '') !== ''): ?>
    <section class="read">
        <h2>What masking does to one sentence</h2>
        <div class="mask"><p><?= e((string) $mx['before']) ?></p><p class="mask-step">↓ <?= e((string) ($mx['steps'] ?? '')) ?></p><p class="mask-after"><?= e((string) ($mx['after'] ?? '')) ?></p></div>
        <?php if (($mx['note'] ?? '') !== ''): ?><p><?= e((string) $mx['note']) ?></p><?php endif; ?>
    </section>
    <?php endif; ?>

    <section>
        <h2>Build path</h2>
        <?php if (!empty($ov['phases'])): ?>
        <div class="phase-notes">
        <?php foreach ($ov['phases'] as $phase): $n = (int) ($phase['phase'] ?? 0); $inPhase = array_filter($items, fn (array $i): bool => $i['p'] === $n); $doneInPhase = count(array_filter($inPhase, fn (array $i): bool => $i['st'] === 'done')); ?>
            <div class="phase-note">
                <span class="pn">Phase <?= $n ?> · <?= $doneInPhase ?>/<?= count($inPhase) ?> done</span>
                <b><?= e((string) ($phase['title'] ?? '')) ?></b>
                <p><?= e((string) ($phase['text'] ?? '')) ?></p>
            </div>
        <?php endforeach; ?>
        </div>
        <?php endif; ?>
        <h3 class="cp-title">Critical path, <?= e(days_label((float) $data['critical_days'])) ?> days</h3>
        <p class="muted">The longest dependency chain. Nothing at its end can start earlier, however many people work in parallel.</p>
        <p class="cp"><?= implode('<span class="arrow">→</span>', array_map(fn (string $id): string => map_ref($id, $items) . ' <span class="cp-name">' . e($items[$id]['s']) . '</span>', $data['critical'])) ?></p>
    </section>

    <section id="explore">
        <h2>Explore the backlog</h2>
        <div class="tools">
            <label for="map-q" class="visually-hidden">Search work items</label>
            <input id="map-q" type="search" placeholder="Search titles, why and provides, for example vault, report, video">
            <label for="map-epic" class="visually-hidden">Epic</label>
            <select id="map-epic">
                <option value="">All epics</option>
                <?php foreach ($data['epics'] as $id => $name): ?><option value="<?= e($id) ?>"><?= e($id . ' ' . $name) ?></option><?php endforeach; ?>
            </select>
        </div>
        <p class="legend"><span class="lg lg-sel">selected</span><span class="lg lg-up">it builds on</span><span class="lg lg-down">needs it</span><span class="lg lg-done">done</span><span class="lg lg-crit">critical path</span></p>
        <div class="explorer">
            <div class="cols">
            <?php foreach ($phaseNumbers as $n): ?>
                <div class="col">
                    <h3>Phase <?= $n ?><?= isset($phaseTitles[$n]) ? ' · ' . e($phaseTitles[$n]) : '' ?></h3>
                    <?php foreach ($items as $item): if ($item['p'] !== $n) { continue; } ?>
                        <button type="button" class="item st-<?= e($item['st']) ?><?= in_array($item['id'], $data['critical'], true) ? ' crit' : '' ?>" data-id="<?= e($item['id']) ?>"><span class="iid"><?= e($item['id'] . ' · ' . $item['e']) ?></span><?= e($item['s']) ?></button>
                    <?php endforeach; ?>
                </div>
            <?php endforeach; ?>
            </div>
            <aside class="panel" id="map-panel" aria-live="polite">
                <h3>Pick an item</h3>
                <p class="muted">Select any item to see why it exists, what it hands to later items, what it builds on and what needs it.</p>
            </aside>
        </div>
    </section>

    <?php if ($data['glossary'] !== []): ?>
    <section>
        <h2>Glossary</h2>
        <div class="tools">
            <label for="map-gq" class="visually-hidden">Filter the glossary</label>
            <input id="map-gq" type="search" placeholder="Filter terms">
        </div>
        <div class="gloss" id="map-gloss">
        <?php foreach ($data['glossary'] as $g): ?>
            <div id="<?= e('g-' . trim((string) preg_replace('/[^a-z0-9]+/', '-', strtolower((string) ($g['term'] ?? ''))), '-')) ?>"><b><?= e((string) ($g['term'] ?? '')) ?></b><p><?= e((string) ($g['definition'] ?? '')) ?></p></div>
        <?php endforeach; ?>
        </div>
    </section>
    <?php endif; ?>
<?php endif; ?>
</main>
<?php chrome_end(); ?>
<script type="application/json" id="map-data"><?= $json ?></script>
<script src="map.js"></script>
</body>
</html>
