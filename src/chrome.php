<?php

declare(strict_types=1);

/*
 * Shared signed-in shell: project list on the left, project tabs across the top.
 * Pages pass already-escaped HTML for the top-bar actions.
 */

function chrome_hue(string $seed): int
{
    return (int) (sprintf('%u', crc32($seed)) % 8);
}

function chrome_initials(string $name): string
{
    $parts = preg_split('/\s+/', trim($name)) ?: [];
    $letters = '';
    foreach ($parts as $part) {
        if ($part === '') {
            continue;
        }
        $letters .= strtoupper($part[0]);
        if (strlen($letters) >= 2) {
            break;
        }
    }
    return $letters !== '' ? $letters : 'P';
}

/**
 * @param list<array<string, mixed>> $projects
 * @param array<string, mixed>|null $project
 */
function chrome_begin(array $projects, ?array $project, string $section, string $token, string $actionsHtml = ''): void
{
    $projectId = $project === null ? 0 : (int) $project['id'];
    $heading = $project === null ? 'Ticket runner' : (string) $project['name'];
    $tabs = [];
    if ($projectId > 0) {
        $tabs = [
            'board' => ['Board', 'index.php?project=' . $projectId],
            'map' => ['Map', 'map.php?project=' . $projectId],
            'requirements' => ['Requirements', 'requirements.php?project=' . $projectId],
            'project' => ['Project', 'project.php?id=' . $projectId],
        ];
    }
    ?>
    <div class="shell">
        <aside class="sidenav">
            <a class="sidenav-brand" href="index.php">Ticket runner</a>
            <p class="sidenav-kicker" id="projects-label">Projects</p>
            <nav class="sidenav-scroll" aria-labelledby="projects-label">
                <?php if ($projects === []): ?>
                    <p class="sidenav-empty">No projects yet</p>
                <?php endif; ?>
                <?php foreach ($projects as $item):
                    $id = (int) $item['id'];
                    $name = (string) $item['name'];
                    $current = $projectId === $id;
                    ?>
                    <a class="project-item" href="index.php?project=<?= $id ?>" title="<?= e($name) ?>"<?= $current ? ' aria-current="page"' : '' ?>>
                        <span class="project-mark" data-hue="<?= chrome_hue($name) ?>"><?= e(chrome_initials($name)) ?></span>
                        <span class="project-label"><?= e($name) ?></span>
                        <?php if (project_runner_on($item)): ?><span class="project-run" title="Running"></span><?php elseif (project_runner_stopping($item)): ?><span class="project-run project-run-stopping" title="Stopping"></span><?php endif; ?>
                    </a>
                <?php endforeach; ?>
                <a class="project-item" href="project.php"<?= $section === 'new' ? ' aria-current="page"' : '' ?>>
                    <span class="project-mark project-mark-add" aria-hidden="true">+</span>
                    <span class="project-label">Create project</span>
                </a>
            </nav>
            <div class="sidenav-foot">
                <form method="post" action="index.php">
                    <input type="hidden" name="csrf" value="<?= e($token) ?>">
                    <input type="hidden" name="action" value="logout">
                    <button type="submit" class="text">Log out</button>
                </form>
            </div>
        </aside>
        <div class="workspace">
            <header class="topbar">
                <div class="topbar-lead">
                    <p class="project-heading"><?= e($heading) ?></p>
                    <?php if ($tabs !== []): ?>
                    <nav class="tabs" aria-label="Project">
                        <?php foreach ($tabs as $key => $tab): ?>
                            <a href="<?= e($tab[1]) ?>"<?= $section === $key ? ' aria-current="page"' : '' ?>><?= e($tab[0]) ?></a>
                        <?php endforeach; ?>
                    </nav>
                    <?php endif; ?>
                </div>
                <?php if (trim($actionsHtml) !== ''): ?>
                <div class="topbar-actions"><?= $actionsHtml ?></div>
                <?php endif; ?>
            </header>
            <div class="workspace-body">
    <?php
}

function chrome_end(): void
{
    echo '</div></div></div>';
}
