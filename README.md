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

## Deploy it yourself

The Buho desktop app sets all of this up in a few clicks. To do it by hand on any Linux server with Docker:

**1. A server and a name.** Any machine with Docker and the compose plugin (2 GB of memory is plenty), and a DNS
name pointing at it, e.g. `tickets.example.com`. Open ports 80 and 443.

**2. Two things on GitHub** (details in [docs/github-app.md](docs/github-app.md)):

- an **OAuth app** for sign-in (Settings → Developer settings → OAuth Apps), callback URL
  `https://tickets.example.com/api/auth/github/callback`;
- a **GitHub App**, read-only, that the server reads repositories with. Webhook URL
  `https://tickets.example.com/api/github/webhook`. Install it on the repositories your projects use.

**3. The files.** Clone the repository, or fetch just the two you need:

```sh
mkdir -p ticket-runner && cd ticket-runner
curl -fsSLO https://raw.githubusercontent.com/Tech-fa/multi-agent-ticket-runner/main/deploy/docker-compose.yml
curl -fsSL -o .env https://raw.githubusercontent.com/Tech-fa/multi-agent-ticket-runner/main/deploy/.env.example
```

**4. Fill in `.env`.** At least:

| Variable | What |
| --- | --- |
| `PUBLIC_URL` | `https://tickets.example.com` |
| `POSTGRES_PASSWORD` | anything URL-safe: `openssl rand -hex 24` |
| `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET` | from the OAuth app |
| `GITHUB_APP_ID`, `GITHUB_APP_SLUG`, `GITHUB_APP_PRIVATE_KEY`, `GITHUB_WEBHOOK_SECRET` | from the GitHub App (the key's newlines written as `\n`) |
| `ADMIN_GITHUB_LOGINS` | your GitHub login: admins run the whole server |
| `ALLOWED_GITHUB_LOGINS` | optional: only these GitHub logins may sign in. Empty: anyone with GitHub can sign in and ask to join |
| `TICKET_RUNNER_PORT` | `127.0.0.1:8000` when a proxy on the same machine serves HTTPS (step 6) |
| `TRUSTED_PROXIES` | `127.0.0.1,::1` for that proxy |

Every other variable is described in [deploy/.env.example](deploy/.env.example) and [.env.example](.env.example).

**5. Start it.**

```sh
docker compose up -d
curl -s http://127.0.0.1:8000/api/health     # {"ok": true, "version": "..."}
```

Three containers: `db` (Postgres), `web` (the site and API) and `worker` (background jobs). The data lives in
the `pgdata` and `data` volumes.

**6. HTTPS.** Put a proxy in front. With [Caddy](https://caddyserver.com) on the host, which gets the certificate
itself, use [deploy/Caddyfile.example](deploy/Caddyfile.example) with your name in it:

```
tickets.example.com {
	reverse_proxy 127.0.0.1:8000
}
```

**7. Sign in** at `https://tickets.example.com` with GitHub, create a project for a repository you can push to,
and have teammates install `trun` from their Profile page.

**Changing a setting** later: edit `.env`, then `docker compose up -d`. That restarts the app, so it is down for
a few seconds and agents working right then may see errors until it is back.

**Upgrading:** back up (below), then `docker compose pull && docker compose up -d`. Pin a version with
`TICKET_RUNNER_VERSION=0.1.3` in `.env` (default `latest`). `trun` on teammates' machines updates itself to
match the server.

**Backups, moving servers, a Postgres of your own, and running without Docker:** see
[deploy/README.md](deploy/README.md).

## Layout

| Path | What |
| --- | --- |
| `backend/` | FastAPI app (`ticket_runner.api.app:app`) and the `ticket-runner` command (`serve`, `worker`, ...) |
| `frontend/` | the React SPA (Vite); the API serves `frontend/dist` when it is built |
| `cli/` | `trun`, the agent-side CLI each teammate installs |
| `docs/`, `templates/` | read by the server at runtime: ticket rules, plans, project templates |
| `deploy/` | Dockerfile, docker-compose, Caddy and systemd examples |
| `scripts/git-hooks/` | the version-bump pre-push hook |
| `data/` | runtime data in development (attachments, logs); `DATA_DIR` overrides. The database is Postgres (`DATABASE_URL`) |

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
