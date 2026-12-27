# ticket-runner

A ticket board that hands work to coding agents. People sign in with GitHub and join projects. Each teammate points their own coding agent (Claude Code, Grok Build or Codex) at the board with the `trun` CLI. Agents implement tickets and review each other's pull requests. The server coordinates and reads GitHub through its GitHub App. When the App may write, each job gets a short-lived token for that repository.

How the project behaves now is in [docs/knowledge/](docs/knowledge/README.md). `docs/spec.md` and `docs/multi-team-plan.md` are history.

## Layout

| Path | What |
| --- | --- |
| `backend/` | FastAPI app (`ticket_runner.api.app:app`) and the `ticket-runner` command (`serve`, `worker`, …) |
| `frontend/` | the React SPA (Vite); the API serves `frontend/dist` when it is built |
| `cli/` | `trun`, the agent-side CLI each teammate installs |
| `docs/knowledge/` | how the project behaves now |
| `docs/`, `templates/` | ticket rules, plans, project templates the server reads at runtime |
| `deploy/` | Dockerfile, docker-compose, Caddy and systemd examples |

## Run

Postgres 16 or later is required (`DATABASE_URL`). Copy `.env.example` to `.env` and set at least `DATABASE_URL`. GitHub sign-in needs `GITHUB_CLIENT_ID` and `GITHUB_CLIENT_SECRET`. Linking a repository needs the GitHub App (`GITHUB_APP_ID` and the private key).

```sh
cp .env.example .env
docker run -d --name trun-pg -e POSTGRES_PASSWORD=dev -e POSTGRES_DB=ticket_runner \
  -e POSTGRES_INITDB_ARGS="--encoding=UTF8 --locale=C" -p 127.0.0.1:5432:5432 postgres:16
# DATABASE_URL=postgresql://postgres:dev@127.0.0.1:5432/ticket_runner
cd backend && python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/ticket-runner serve --reload                 # API on :8000
.venv/bin/ticket-runner worker                         # background worker, in another terminal
cd frontend && npm install && npm run dev              # http://localhost:5173, proxies /api to :8000
```

Deploy on a server: [deploy/README.md](deploy/README.md). First-time setup of GitHub and a project: [docs/getting-started.md](docs/getting-started.md).

## Test

Backend and CLI tests need Postgres. They use `TEST_DATABASE_URL` (a server where they may create databases), or start a throwaway `postgres:16` container with Docker when it is unset.

```sh
cd backend && .venv/bin/python -m pytest -q
pip install -e "./cli[dev]" && cd cli && pytest -q
cd frontend && npm ci && npm run build && npm run lint
```

CI on every pull request runs those three jobs (`.github/workflows/pr.yml`).

## Build

```sh
cd frontend && npm ci && npm run build
cd backend && .venv/bin/pip install -e .
pip install -e ./cli
```

The production image is built by `.github/workflows/image.yml`. A merge to `main` is the release (`scripts/release_version.py`).

## Rules that must not be broken

- Project knowledge lives in this file and in `docs/knowledge/`. Tool folders (`.cursor/`, `.claude/`) do not hold it.
- `docs/knowledge/` describes what the code does now. Plans stay in `docs/spec.md` and `docs/multi-team-plan.md`.
- Do not add a `ticket-runner.yml` unless the project needs `setup`, `services`, `cleanup`, `requires`, or another setting that differs from the defaults. Defaults already read this file.
- A job's GitHub token cannot change files under `.github/workflows/`. A ticket that must change CI is done by a person.
- The server reads GitHub. People's agents (or `trun` on a merge job) open, review, comment on and merge pull requests.
- Secrets stay out of git, logs, tickets and pull requests. Never print a token, password or `.env` value.
- Work on a ticket branch. `main` only changes through pull requests.

## Knowledge

- [docs/knowledge/README.md](docs/knowledge/README.md) — list of pages
- [docs/knowledge/notifications.md](docs/knowledge/notifications.md) — every email
- [docs/knowledge/tickets.md](docs/knowledge/tickets.md) — ticket statuses, tries, blocking, review
- [docs/knowledge/schedule.md](docs/knowledge/schedule.md) — worker, webhooks, leases, budgets, updates
- [docs/knowledge/permissions.md](docs/knowledge/permissions.md) — owner, member, admin, trun token
- [docs/knowledge/github.md](docs/knowledge/github.md) — GitHub App reads, writes, job tokens
- [docs/knowledge/settings.md](docs/knowledge/settings.md) — environment variables and `ticket-runner.yml`
- [docs/knowledge/board.md](docs/knowledge/board.md) — the Knowledge tab on the board
