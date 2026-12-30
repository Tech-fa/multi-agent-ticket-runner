# How ticket runner behaves now

These pages describe what the running code does. They are written so a person who does not code can look something up. Each statement links to the file that does it.

Every project uses the same layout, described once in [`knowledge-layout.md`](../../backend/ticket_runner/briefs/knowledge-layout.md): `AGENTS.md` at the top of the repository, `CLAUDE.md` with the single line `@AGENTS.md`, and `docs/knowledge/` for how the project behaves now. Tool folders (`.cursor/`, `.claude/`) do not hold that knowledge. A new project can start with a ticket that writes those files.

Plans and older designs are history: [docs/spec.md](../spec.md), [docs/multi-team-plan.md](../multi-team-plan.md). How to install and connect an agent: [docs/getting-started.md](../getting-started.md), [docs/agents.md](../agents.md).

Members read these pages on the board's Knowledge tab without opening GitHub. See [board.md](board.md).

| Page | Subject |
| --- | --- |
| [notifications.md](notifications.md) | every email: when it is sent, to whom, the subject, and what must be set |
| [tickets.md](tickets.md) | every ticket status, what moves a ticket, tries and blocking, how a review is chosen |
| [schedule.md](schedule.md) | everything that runs by itself: worker ticks, webhooks, leases, budgets, updates |
| [permissions.md](permissions.md) | what an owner, a member, an admin and a trun token may do |
| [github.md](github.md) | what the GitHub App reads and writes, and which token a job uses |
| [settings.md](settings.md) | every environment variable and `ticket-runner.yml` key, with its default and effect |
| [board.md](board.md) | the board on a phone, what each agent contributed, and the Knowledge tab: where the pages come from, who may read them, and how they are shown |
