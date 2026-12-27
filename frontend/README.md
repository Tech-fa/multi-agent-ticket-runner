# Ticket runner web app

The React single-page app that replaces the PHP pages (`public/*.php`). It talks only to the JSON API in
`backend/` (see `backend/API.md`). Vite, React, TypeScript, `@tanstack/react-query` and `react-router-dom`.
No UI kit: the styles are `public/style.css` and `public/map.css`, copied into `src/styles/`, plus
`src/styles/app.css`.

## Develop

Start the API on port 8000, then Vite. Vite proxies `/api` to the API.

```sh
cd backend && .venv/bin/uvicorn ticket_runner.api.app:app --port 8000
cd frontend && npm install && npm run dev     # http://localhost:5173
```

Sign in with `APP_USERNAME` / `APP_PASSWORD` from the API's environment (`.env`).

## Build and check

```sh
npm run build   # tsc -b (type check) and vite build into dist/
npm run lint    # oxlint
```

When `frontend/dist/index.html` exists, the API serves the built app at `/`, so one process serves both.
The built app has no inline script or style, as the API's Content-Security-Policy requires.

## Routes

| Path | Page |
|---|---|
| `/login` | Sign in |
| `/` | The current project's board, or "Create a project" |
| `/projects/new` | Create a project |
| `/projects/:id/board` | Board. `?epic=E01` filters by epic, `?edit=KEY` opens a ticket, `?edit=KEY&form=1` edits it, `?new=1` (with `&bug_of=KEY`) adds one, `#card-KEY` scrolls to a card |
| `/projects/:id/knowledge` | Knowledge pages from the repository. `/knowledge/<path>` opens one page |
| `/projects/:id/settings` | Settings: General. Other sections: `/settings/members`, `/budget`, `/github`, `/design`, `/instructions`, `/advanced`. Old hashes such as `/settings#members` open the matching section |
| `/projects/:id/requirements` | Requirement catalogue, filters (`?state=`, `?kind=`) and agent drafts |
| `/projects/:id/map` | Overview, architecture, build path, critical path, explorer (`#ITEM-ID`), glossary |
| `/tickets/:key/chat` | The agent conversation of a ticket |

## Code

- `src/api.ts`: fetch with the session cookie. It reads the CSRF token from `GET /api/session` and sends it as
  `X-CSRF-Token` on every change; login and logout replace it. A 401 goes to `/login`. Errors are the API's
  `{"error"}` text.
- `src/pages/`: one file per page; the board's card, ticket form and import dialog have their own files.
- `src/components/Shell.tsx`: the project list and tabs (`src/chrome.php`).
- Opening a project loads the board details first (`GET /api/projects/{id}/board?tickets=0`), then each column
  fetches its tickets (`GET /api/projects/{id}/tickets`). Search (`?q=`) matches key, name or description. Scrolling a
  column loads the next page. The board polls every 10 seconds while its project is running or stopping.
- The style page is shown only in `<iframe sandbox="allow-scripts">` from the API's style-page URL. Nothing
  else renders HTML from the API.
