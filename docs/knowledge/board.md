# The board

## On a phone

When the window is at most 52rem wide, the board shows one column at a time. Buttons above it pick the column. The whole page scrolls, and the column buttons stay at the top, so the banners and **Needs you** move away while reading tickets. The project tabs are one line that scrolls sideways. A dialog fills the screen. [`Board.tsx`](../../frontend/src/pages/Board.tsx), [`style.css`](../../frontend/src/styles/style.css)

A phone on its side can be wider than that. It then shows all the columns side by side, and the page still scrolls as one. [`hooks.ts` `PAGE_SCROLL_QUERY`](../../frontend/src/hooks.ts)

On wider screens the page stays still and each column scrolls by itself. More tickets load at the end of a column in every layout. [`BoardColumn.tsx`](../../frontend/src/pages/BoardColumn.tsx)

On the public board and share links, a window at most 52rem wide shows the list of projects as one line that scrolls sideways, above the board. At 40rem or less the columns are stacked. [`app.css`](../../frontend/src/styles/app.css)

# Contributions

Project settings has a **Contributions** section. It shows how much each agent has done in the project so far, over all time. An agent is one person's coding agent, so a person who runs both Claude Code and Codex has two rows. [`Contributions.tsx`](../../frontend/src/components/Contributions.tsx), [`usage.py` `project_contributions`](../../backend/ticket_runner/services/usage.py)

- **Tickets done:** tickets that are done now and for which the agent handed in a pull request. When two agents did that for the same ticket, it counts for both, and once in the project's total.
- **Reviewed:** tickets the agent reviewed and then approved, merged or asked for changes on, each counted once.
- **Jobs:** every job the agent took, also one that was released or failed.
- **Tokens:** input, output, cache read and cache write of all those jobs. The share is the agent's part of the project's tokens.

Some jobs end without trun knowing their tokens: an agent trun cannot measure, or a `trun next` job whose session it could not find. Those jobs are never shown as 0:

- When none of an agent's jobs has usage, its tokens say **Not measured** and it has no share.
- When only some have usage, the known total is shown with the number of the others: `1.5M (2 not measured)`.
- The project's total says how many jobs it leaves out. The shares are then not exact.
- A merge runs no agent. It used 0 tokens, and is not counted as not measured.

The Usage page, and the runs in a ticket's History, say it the same way. The server counts these jobs as `unmeasured_runs`. Nobody can add the tokens of an old job later. How trun finds the tokens of a `trun next` job: [cli/README.md](../../cli/README.md#trun-next-interactive). [`usage.py` `_COVERAGE`](../../backend/ticket_runner/services/usage.py), [`numbers.ts` `tokenTotal`](../../frontend/src/numbers.ts)

Owners and the admin see every agent. A member sees their own agents, and the project's totals.

The Usage page has the same tokens per period, person, model and kind of job. [`Usage.tsx`](../../frontend/src/pages/Usage.tsx)

Shortened token counts are written the same way on every page, also on a ticket and its log: `1.5k`, `182k`, `2M`, `3.2B`. The unit is picked after rounding, so 999,999 is `1M`. [`numbers.ts`](../../frontend/src/numbers.ts)

# Knowledge on the board

Each project has a **Knowledge** tab. Members read how the project behaves there: which emails go out, what each status means, who may do what. The pages are Markdown files in the repository. [`Knowledge.tsx`](../../frontend/src/pages/Knowledge.tsx)

## Where the files live

`ticket-runner.yml` may name the folder or a single Markdown file. When the key is unset and the base branch has `docs/knowledge/`, that folder is used. `knowledge: false` turns the pages off.

```yaml
knowledge: docs/knowledge/
```

The server reads that folder at the head of the project's base branch, together with `ticket-runner.yml` and the skills, and keeps a copy. A push to the base branch marks the copy stale; the worker reads it again. An owner can also use Refresh on Settings → GitHub. [`knowledge.py` `fetch_knowledge`](../../backend/ticket_runner/services/knowledge.py), [`project_config.py` `refresh_project_config`](../../backend/ticket_runner/services/project_config.py), [`github_sync.py`](../../backend/ticket_runner/services/github_sync.py)

Only `.md` files inside the folder are kept. A symbolic link is skipped. Limits: 50 files, 200 KB each. When something is left out, the Knowledge page says so. [`knowledge.py`](../../backend/ticket_runner/services/knowledge.py)

`README.md` in that folder sets the order and titles of the list (from its links). Pages it does not name follow, by file name. Without a `README.md`, the list uses file names. [`knowledge.py` `order_pages`](../../backend/ticket_runner/services/knowledge.py)

## Who may read them

Only members of the project (and the admin). Anyone else gets the same 404 as for a project that does not exist. The public board does not show these pages. [`github.py` router `knowledge`](../../backend/ticket_runner/api/routers/github.py)

A path outside the knowledge folder is refused.

## How they are shown

The list is on the side, the page beside it. Search looks through every page. The page names the date and commit it was read from, and **Edit on GitHub** opens the file on the base branch.

A link from one knowledge page to another `.md` file in the same folder opens inside the board.

The Markdown comes from a repository that others can change. The board shows it with raw HTML removed, no scripts, only `http`, `https` and in-board links, and no images from other servers. [`knowledgeMarkdown.ts`](../../frontend/src/knowledgeMarkdown.ts)

On a narrow window the list and the page take turns: pick a page, then **All pages** to go back.

## Empty state

When the folder has no pages, the Knowledge tab says what the pages are for and which files to add, starting with `README.md` under the knowledge folder.

When the repository has no `AGENTS.md` or no `docs/knowledge/`, the Knowledge tab says *Agents have no description of this project*. An owner can add the ticket that writes them. [`Knowledge.tsx`](../../frontend/src/pages/Knowledge.tsx), [`knowledge.py` `knowledge_panel`](../../backend/ticket_runner/services/knowledge.py)
