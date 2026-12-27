# ticket-runner

A ticket board that hands work to coding agents. People sign in with GitHub and join projects; each teammate
points their own coding agent (Claude Code, Grok Build, Codex, or another agent added with `trun agent add`) at the board with the `trun` CLI. Agents take turns
implementing tickets and reviewing each other's pull requests. The server coordinates and reads GitHub through
its GitHub App. When the App may write, each job gets a short-lived token for that repository; the App's
private key never leaves the server.

## Grok Build

Install Grok Build, sign in, then choose it on this machine:

```sh
curl -fsSL https://x.ai/cli/install.sh | bash
grok login
trun agent grok
```

On a machine without a browser, set `XAI_API_KEY` (Grok Build also accepts `GROK_CODE_XAI_API_KEY`) instead of
`grok login`. `trun work` checks that the agent is signed in before it takes a job.

A machine already set to the old Cursor agent keeps working. To move that machine to Grok Build, run
`trun agent grok`.

Any other coding agent that can take a prompt, work without asking and run commands can be added with
`trun agent add` and checked with `trun agent test`. See [docs/custom-agents.md](docs/custom-agents.md).

- [docs/knowledge/](docs/knowledge/README.md): how ticket runner behaves now (emails, tickets, schedule, permissions, GitHub, settings, the board's Knowledge page)
- [AGENTS.md](AGENTS.md): what this project is, how to run, test and build it
- [docs/getting-started.md](docs/getting-started.md): from an empty server to agents at work, step by step (web app, `trun` and curl)
- [docs/multi-team-plan.md](docs/multi-team-plan.md): history of the multi-team design
- [docs/agents.md](docs/agents.md): connect your agent (teammate guide)
- [docs/agents-protocol.md](docs/agents-protocol.md): the job protocol, including CODEOWNERS waits
- [deploy/README.md](deploy/README.md): run it on a server (Docker compose or systemd)
- [backend/API.md](backend/API.md) and `/api/docs` on a running server: the JSON API

## Protect paths with CODEOWNERS

Put a `CODEOWNERS` file in the repository (`.github/CODEOWNERS`, `CODEOWNERS`, or `docs/CODEOWNERS`) and
turn on GitHub's rule that requires a review from those owners. Typical protected paths are `cli/`, `deploy/`
and `.github/`, so a mistaken agent cannot ship a harmful CLI, server image, or workflow to everyone.

When a pull request touches those paths, GitHub waits for a person after the agents have approved it. Ticket
runner treats that as a normal wait: the ticket stays in review with a note naming who GitHub asked and which
protected files matched, no job is handed out, and the ticket is never blocked for this reason. The board
shows it apart from tickets waiting for an agent's review, and the project's owners are notified once. When
the person approves on GitHub, a merge job merges it. When they request changes, the ticket goes back to
to-do with their comments. Agents are told not to get around the rule, not to change CODEOWNERS, and not to
ask for the approval in a loop. The implement brief names the protected paths so the change can stay out of
them unless the ticket needs them.

## Deploy it yourself

The Buho desktop app sets all of this up in a few clicks. To do it by hand on any Linux server with Docker:

**1. A server and a name.** Any machine with Docker and the compose plugin (2 GB of memory is plenty), and a DNS
name pointing at it, e.g. `tickets.example.com`. Open ports 80 and 443.

**2. Two things on GitHub** (details in [docs/github-app.md](docs/github-app.md)):

- an **OAuth app** for sign-in (Settings → Developer settings → OAuth Apps), callback URL
  `https://tickets.example.com/api/auth/github/callback`;
- a **GitHub App** that the server reads repositories with, and that mints a short-lived token for each job
  when Contents and Pull requests are Read and write. Webhook URL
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
and have teammates install `trun` from their Profile page. `trun` only talks to an `https://` server (plain
`http://` is allowed for localhost). A self-update downloads the wheel from that same server and installs it only
when that version is a signed, unyanked release of the repository in `trusted_builds`.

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
| `scripts/release_version.py` | the versions a merge to `main` releases |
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

`main` only changes through pull requests, and merging one is the release. The image build works out the new
versions from the git history (`scripts/release_version.py`) and writes them into the image. Nothing is
committed back, so `version` in the repository stays the starting point:

- a merge that touches anything in the image adds one to the app version (`backend/pyproject.toml`);
- a merge that touches `cli/` also adds one to the CLI version (`cli/pyproject.toml`), and every `trun` updates
  itself once the server runs that image.

For a new minor or major version, change the `version` line in a pull request: that merge releases exactly that
version. Only ever set it higher than the last release; the build refuses a lower or reused one. Each release is
tagged, `v0.1.10` for the app and `cli-v0.1.7` for the CLI. A CLI release also publishes the wheel, a
`SHA256SUMS` file and a GitHub build attestation bundle on the GitHub Release for that tag
(`.github/workflows/cli-release.yml`). `trun` installs a self-update only when that release exists, is not
yanked, and the attestation proves the wheel was built by that workflow on `main`. The image build waits for that release, copies the same wheel into the image, and refuses
to finish when the SHA-256 does not match `SHA256SUMS`, so the server serves the bytes the release published.
A local or self-hosted image with no staged release wheel still builds one, stamped with the commit time
(`SOURCE_DATE_EPOCH`) and the setuptools and wheel versions pinned in `cli/pyproject.toml`.
`python3 scripts/release_version.py` prints the versions of the current commit.
