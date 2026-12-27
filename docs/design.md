# Design themes

How tickets, GitHub and the design page behave now is in [docs/knowledge/](knowledge/README.md). This page is the design theme itself.

Every project with UI starts with a design theme: one self-contained HTML page in the repository that is the
project's look. It holds the colour tokens (CSS custom properties), the type scale, spacing, radii, buttons,
inputs, tables, cards, navigation, alerts, empty states and a sample screen. Every agent reads it before it
builds or changes UI, and every reviewer checks UI changes against it.

The server only reads GitHub (see [github-app.md](github-app.md)). It never commits the page itself: the page
arrives in the pull request of a **design ticket**, which a member's agent implements through `trun` like any
other ticket (implement, CI, review, merge).

## Where the page lives

`ticket-runner.yml` names it:

```yaml
design: docs/design.html   # the default; any relative path in the repository
```

The server reads that file from the base branch through the GitHub App, together with the config and the skills
(on a push to the base branch, on Refresh, and every 10 minutes as a fallback). It keeps a copy (up to 1 MB) and
serves it sandboxed for the project's Style page. A project without a repository keeps the old style page stored
on the server.

## States

| State | Meaning |
| --- | --- |
| `missing` | The repository has no design page, no design ticket exists, and the design is not skipped. The board shows a dismissable banner; owners get a button to set it up. |
| `pending` | A design ticket is open. It sits at the top of the to-do column, and **no other implement ticket of the project is handed out** until it is done. Reviews, merges and drafts go on. The board shows the other to-do tickets as waiting on it. |
| `ready` | The design page is in the repository (or the design ticket is done and the server has not read the page yet). Implement and review briefs point at it. |
| `skipped` | The project has no UI: `needs_design: false` when it was created or in its settings, or an owner skipped it. Nothing waits for a design. |

A project whose repository already has the design page is never gated, even when a new design ticket (a restyle)
is open.

## Setting it up

Two ways, both creating one design ticket (`kind: design`, summary "Design theme"):

- **Describe the look** (the default when the repository has no design yet). The owner writes 10 to 4000
  characters: colours, mood, type, density, brands it should feel like. The agent writes the page from it. The
  brief asks for every part listed above, CSS and script inline, and **no external network assets** (no fonts,
  images, stylesheets or scripts over http(s)).
- **A starter theme.** The brief holds the whole starter file; the agent commits it as is, changing only the
  placeholder "Project name". Built in:

  | id | Look |
  | --- | --- |
  | `clean-light` | White surfaces, crisp blue accent, neutral greys: a calm default for business apps. |
  | `dark-dashboard` | Deep slate background, teal accent, dense tables: for monitoring and data-heavy tools. |
  | `warm-editorial` | Off-white paper, serif headings, terracotta accent: for content and publishing sites. |

Either way the agent also adds `design: <path>` to `ticket-runner.yml` when the line is missing. The reviewer
checks the page against the description (or the theme), that it is self-contained, and that it covers every part.

An owner's request creates the ticket at once. A member's request becomes a proposal (kind `design_set`) that an
owner approves on the Proposals page, like other project changes.

Once the design is ready, every implement brief gets one line:

> Design: `docs/design.html`. It is this project's look. Read it before you build or change any UI, and make the
> UI match it.

and every review brief: "If the pull request changes UI, check it matches `docs/design.html`."

## API

All endpoints need a signed-in user (cookie session with `X-CSRF-Token`, or `Authorization: Bearer <token>` from
`trun login`). Errors are `{"error": "..."}`.

### `GET /api/design-themes`

The starter themes.

```json
{"themes": [{"id": "clean-light", "name": "Clean light",
             "description": "White surfaces, crisp blue accent and neutral greys: a calm default for business apps.",
             "preview_url": "/api/design-themes/clean-light"}, …]}
```

### `GET /api/design-themes/{id}`

The theme's HTML, served with the style page's sandbox headers (`Content-Security-Policy: sandbox allow-scripts;
…`, `X-Frame-Options: SAMEORIGIN`), so it can be shown in an `<iframe sandbox="allow-scripts">` of the app.
404 for an unknown id.

### `GET /api/projects/{id}/design`

Any member.

```json
{
  "design": {
    "state": "pending",
    "path": "docs/design.html",
    "has_repo": true,
    "skipped": false,
    "ticket_key": "S-14",
    "ticket_status": "todo",
    "html_url": null,
    "sha": "",
    "fetched_at": "",
    "request": {"theme": "clean-light"}
  },
  "can_edit": true
}
```

- `ticket_key` / `ticket_status`: the latest design ticket, or null.
- `html_url`: the cached page (`/api/projects/{id}/design/page`) once the server has read it, else null.
- `request`: what the latest design ticket was made from, `{theme}` or `{description}`.

### `POST /api/projects/{id}/design`

Body: `{"theme": "<id>"}` or `{"description": "<10 to 4000 characters>"}` (exactly one), optionally `reason` (shown
to the owners when it becomes a proposal).

- Owner or admin: **201** `{design, key, notice}`; `key` is the new design ticket.
- Member: **202** `{proposal, notice}`; the ticket is created when an owner approves it.
- **400**: neither or both given, an unknown theme, a description too short or long, or no GitHub repository.
- **409**: a design ticket of this project is still open (finish or delete it first).

### `POST /api/projects/{id}/design/skip` and `DELETE /api/projects/{id}/design/skip`

Owner or admin (a member gets 403). Skip the design for a project without UI, or stop skipping it. Returns
`{design, notice}`. Setting up a design also clears the skip.

### `GET /api/projects/{id}/design/page`

Any member. The repository's design page as the server last read it, sandboxed like the theme pages. 404 when
there is none yet.

## CLI

```sh
trun design themes                                        # the starter themes
trun design status --project 3                            # missing, pending, ready or skipped
trun design set --project 3 --theme warm-editorial        # a design ticket from a starter theme
trun design set --project 3 --describe "Calm greens, lots of whitespace, a friendly serif."
trun design skip --project 3                              # no UI in this project (owners)
trun design skip --project 3 --undo
```

Each takes `--json` to print the server's answer. A member's `trun design set` becomes a proposal (`--reason`
tells the owners why).

## Web app

- **Project settings → Design:** the state, the design ticket, and (while there is no design, or with "Change
  the design") the choice between describing the look and a starter theme with a live preview of each. Owners
  can skip it.
- **Board:** a banner while the state is `missing` (owners get a button to the Design card), a note while the
  design ticket is open, and "Waiting on S-14" on every other to-do card.
- **Project settings → Style page:** the repository's design page when it is ready; the stored style page
  otherwise.
