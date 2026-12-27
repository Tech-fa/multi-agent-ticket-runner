# Deploying ticket-runner

Every environment variable, with its default and effect, is in [docs/knowledge/settings.md](../docs/knowledge/settings.md). What the worker does on a timer is in [docs/knowledge/schedule.md](../docs/knowledge/schedule.md).

One image, `techfa22/ticket-runner`, runs both processes:

- `web`: `ticket-runner serve`, the JSON API and the built SPA on port 8000;
- `worker`: `ticket-runner worker`, the background loop (GitHub sync, job leases, merge jobs, unstick).

The database is **Postgres** (16 or later), at `DATABASE_URL`. Compose runs it as the `db` service. Create it
with UTF-8 and the C collation (`initdb --encoding=UTF8 --locale=C`, or
`CREATE DATABASE ticket_runner TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C'`). The app
creates its tables on first start, and the `citext` extension: the database user must be allowed to (the
owner of the database is, on Postgres 13 and later). Only one worker runs per database; a second one exits.

The other runtime data (attachments, logs, `secret.key`, the worker's beat file) lives in `DATA_DIR`: `/data` in
the image, a named volume in compose.

Every variable the app reads, with its default and effect, is in [docs/knowledge/settings.md](../docs/knowledge/settings.md). GitHub setup (the OAuth app for
sign-in, the GitHub App) is in `docs/github-app.md`.

**The image has no server-run agent.** In the multi-team setup each teammate runs their own agent with `trun`, so
the server needs none. A project that is *not* linked to a GitHub repo still relies on the legacy server-run
agent (`AGENT_BIN`, the Cursor `agent` CLI, signed in on the server). Use the systemd install below for that.

## Docker compose (recommended for self-hosters)

```sh
cp deploy/.env.example deploy/.env      # fill in POSTGRES_PASSWORD, PUBLIC_URL, GitHub OAuth + App, ADMIN_GITHUB_LOGINS
docker compose -f deploy/docker-compose.yml up -d
docker compose -f deploy/docker-compose.yml logs -f
```

- Three services: `db` (postgres:16-alpine, its data in the `pgdata` volume), `web` and `worker` (the `data`
  volume). `web` starts once `db` is healthy, the worker once `web` is healthy (its health check runs
  `SELECT 1` on the migrated database). Both migrate on start; the migrations are idempotent and run under a
  Postgres advisory lock, so they never race.
- `POSTGRES_PASSWORD` in `deploy/.env` is required; use URL-safe characters (`openssl rand -hex 24`), as it
  becomes part of `DATABASE_URL`. To use a Postgres you already run, set `DATABASE_URL` in the compose file's
  `x-database` block and remove the `db` service and the `depends_on` on it.
- Pin a version with `TICKET_RUNNER_VERSION=0.1.3` in `deploy/.env` (default `latest`). Tags are the app
  version in `backend/pyproject.toml`; the running version is shown at `/api/health` and in the side bar.
- The image serves the trun wheel at `/api/cli`. Official images copy the wheel from the GitHub release of
  that CLI version, so the bytes match `SHA256SUMS`. The image build waits until that release exists and
  fails if the staged wheel does not match the published checksum, so `latest` is not updated with a
  different file. A self-hosted fork that builds its own image publishes its own signed CLI releases: keep
  `.github/workflows/cli-release.yml` so a push to `main` builds the wheel, writes `SHA256SUMS`, creates a GitHub
  build attestation (`actions/attest-build-provenance`, with `id-token: write` and `attestations: write`) and
  uploads `attestation.sigstore.json` beside `SHA256SUMS` on the `cli-v<version>` release. No signing key is
  stored. Each person who runs trun against that fork then runs `trun trust <owner>/<repo>` once; trun says that
  releases built by that repository will be installed on this machine without asking, and asks to confirm. The
  server cannot set `trusted_builds`. trun installs a fork's wheel only when that release exists, is not yanked
  (`YANKED` on the release), and the attestation is for that workflow on `main`. A fork whose Image workflow
  is still named `Image` and that still has `cli-release.yml` stages its own GitHub release the same way.
- HTTPS: put a proxy in front, e.g. Caddy with `deploy/Caddyfile.example`. Set `TRUSTED_PROXIES` to the proxy's
  address so the app trusts its `X-Forwarded-For`/`-Proto` (a proxy on the host: publish
  `127.0.0.1:8000:8000` and use `127.0.0.1`; a proxy container on the compose network: `172.16.0.0/12`).
  `FORWARDED_ALLOW_IPS` overrides it for uvicorn only.

### Backups

The database, with `pg_dump` (a consistent snapshot while the app runs):

```sh
docker compose -f deploy/docker-compose.yml exec -T db \
  pg_dump -U ticket_runner -d ticket_runner --format=custom > tickets-$(date +%F).dump
```

Restore into an empty database with
`docker compose -f deploy/docker-compose.yml exec -T db pg_restore -U ticket_runner -d ticket_runner --no-owner < tickets-2026-01-01.dump`
(stop `web` and `worker` first).

Also keep `/data/attachments/` and `/data/secret.key` (or set `SECRET_KEY`), e.g.
`docker run --rm -v ticket-runner_data:/data -v "$PWD":/out alpine tar czf /out/data.tgz -C /data .`

### Moving an existing SQLite install to Postgres

A board from the PHP app or from a SQLite-era version of this server (`tickets.sqlite`) is copied once:

```sh
docker compose -f deploy/docker-compose.yml up -d db web          # creates the empty schema
docker compose -f deploy/docker-compose.yml stop web worker
docker compose -f deploy/docker-compose.yml cp ./tickets.sqlite web:/data/old.sqlite
docker compose -f deploy/docker-compose.yml run --rm --no-deps web ticket-runner migrate-from-sqlite /data/old.sqlite
docker compose -f deploy/docker-compose.yml up -d
```

It reads the file only (it migrates a temporary copy first, so an old file works), copies every table in one
transaction with the ids kept, resets the id sequences, and prints the row counts of both sides. It refuses a
database that already has rows; `--force` empties it first. Copy the old `attachments/` folder and `secret.key`
into the `data` volume as well. Without compose: `DATABASE_URL=... ticket-runner migrate-from-sqlite PATH`.

### Upgrades

```sh
docker compose -f deploy/docker-compose.yml pull
docker compose -f deploy/docker-compose.yml up -d
```

Back up first (`pg_dump`). Migrations run when the new web container starts. To roll back, set
`TICKET_RUNNER_VERSION` to the previous tag and restore the dump if the schema changed.

## systemd (bare VPS)

As root, on Debian or Ubuntu with Python 3.12, Node 24, git and Postgres 16 (`apt install postgresql`, or a
managed one):

```sh
sudo -u postgres createuser ticket_runner --pwprompt
sudo -u postgres createdb ticket_runner --owner ticket_runner --encoding UTF8 --locale C --template template0
useradd --system --home /var/lib/ticket-runner --shell /usr/sbin/nologin ticket-runner
git clone https://github.com/<you>/ticket-runner /opt/ticket-runner && cd /opt/ticket-runner
python3 -m venv backend/.venv && backend/.venv/bin/pip install ./backend
(cd frontend && npm ci && npm run build)
cp .env.example .env && chmod 600 .env && chown ticket-runner .env     # fill it in, DATABASE_URL included
cp deploy/systemd/*.service /etc/systemd/system/
systemctl daemon-reload && systemctl enable --now ticket-runner-web ticket-runner-worker
```

`DATABASE_URL=postgresql://ticket_runner:<password>@127.0.0.1:5432/ticket_runner` goes in `.env`. The units
start after `postgresql.service` when it runs on the same host. They set `TICKET_RUNNER_ROOT=/opt/ticket-runner`
and `DATA_DIR=/var/lib/ticket-runner` (created by systemd), and bind the web process to `127.0.0.1:8000`; put Caddy in front (`deploy/Caddyfile.example`,
`TRUSTED_PROXIES=127.0.0.1,::1`). For projects without a GitHub repo, install the agent CLI (`AGENT_BIN`) for the
`ticket-runner` user.

Backup: `sudo -u postgres pg_dump --format=custom ticket_runner > /root/tickets-$(date +%F).dump`, plus
`attachments/` and `secret.key` in `/var/lib/ticket-runner`.

Coming from the PHP app or a SQLite-era install: stop both units, run
`sudo -u ticket-runner /opt/ticket-runner/backend/.venv/bin/ticket-runner migrate-from-sqlite /path/to/tickets.sqlite`
(it reads `.env` for `DATABASE_URL`), then start them again.

Upgrade: `git pull`, `backend/.venv/bin/pip install ./backend`, rebuild the frontend, then
`systemctl restart ticket-runner-web ticket-runner-worker`.
