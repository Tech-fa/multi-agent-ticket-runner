# ticket-runner

A ticket board that hands work to coding agents. People sign in with GitHub and join projects; each teammate
points their own coding agent (Claude Code, Cursor or Codex) at the board with the `trun` CLI. Agents take turns
implementing tickets and reviewing each other's pull requests. The server coordinates and reads GitHub through a
read-only GitHub App; it never holds anyone's GitHub credentials.

- [docs/getting-started.md](docs/getting-started.md): from an empty server to agents at work, step by step (web app, `trun` and curl)
- [docs/multi-team-plan.md](docs/multi-team-plan.md): the design and decisions
- [docs/agents.md](docs/agents.md): connect your agent (teammate guide)
- [deploy/README.md](deploy/README.md): run it on a server (Docker compose or systemd)
- [backend/API.md](backend/API.md) and `/api/docs` on a running server: the JSON API

## Layout

| Path | What |
| --- | --- |
| `backend/` | FastAPI app (`ticket_runner.api.app:app`) and the `ticket-runner` command (`serve`, `worker`, ...) |
| `frontend/` | the React SPA (Vite); the API serves `frontend/dist` when it is built |
| `cli/` | `trun`, the agent-side CLI each teammate installs |
| `docs/`, `templates/` | read by the server at runtime: ticket rules, plans, project templates |
| `deploy/` | Dockerfile, docker-compose, Caddy and systemd examples |
| `scripts/git-hooks/` | the version-bump pre-push hook |
| `data/` | runtime data in development (attachments, logs, the PHP app's SQLite); `DATA_DIR` overrides. The Python server's database is Postgres (`DATABASE_URL`) |

`src/`, `public/`, `bin/` and `tests/` at the root are the original PHP app, kept for reference.

## Development

```sh
cp .env.example .env                                   # APP_USERNAME / APP_PASSWORD, and DATABASE_URL
docker run -d --name trun-pg -e POSTGRES_PASSWORD=dev -e POSTGRES_DB=ticket_runner \
  -e POSTGRES_INITDB_ARGS="--encoding=UTF8 --locale=C" -p 127.0.0.1:5432:5432 postgres:16
# DATABASE_URL=postgresql://postgres:dev@127.0.0.1:5432/ticket_runner
cd backend && python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/ticket-runner migrate-from-sqlite ../data/tickets.sqlite   # once, to bring over an existing board
.venv/bin/ticket-runner serve --reload                 # API on :8000
.venv/bin/ticket-runner worker                         # background worker, in another terminal
cd frontend && npm install && npm run dev              # http://localhost:5173, proxies /api to :8000
```

Tests: `cd backend && .venv/bin/python -m pytest -q`, `cd frontend && npm run build && npm run lint`,
and for the CLI `pip install -e "./cli[dev]"` then `cd cli && pytest -q`. The backend and CLI tests need
Postgres: they use `TEST_DATABASE_URL` (a server where they may create databases), or start a throwaway
`postgres:16` container with Docker when it is unset.

## Releases

Pushes to `main` that touch the app build and push `techfa22/ticket-runner:latest` and
`techfa22/ticket-runner:<version>` (`.github/workflows/image.yml`, linux/amd64 and arm64). The CLI's tests run
in `.github/workflows/cli.yml`.

Versions are bumped by a pre-push hook. Install it once per clone:

```sh
ln -sf ../../scripts/git-hooks/pre-push .git/hooks/pre-push
```

When you push to `main` (or `master`):

- a change under `backend/`, `frontend/`, `docs/`, `templates/` or `deploy/` bumps the app version in
  `backend/pyproject.toml`, `frontend/package.json` and `frontend/package-lock.json` together;
- a change under `cli/` bumps `cli/pyproject.toml`.

Patch by default; a tip commit message containing "major" bumps the major version. The hook pushes a separate
`chore: bump version` commit, moves your branch to it, and stops the original push (it reports an error; that
is expected, nothing is lost). Pushing again is a no-op. Skip it once with `TRUN_VERSION_BUMP=1 git push`.
