# Deploying ticket-runner

One image, `techfa22/ticket-runner`, runs both processes:

- `web`: `ticket-runner serve`, the JSON API and the built SPA on port 8000;
- `worker`: `ticket-runner worker`, the background loop (GitHub sync, job leases, merge jobs, unstick).

All runtime data (the SQLite database `tickets.sqlite`, attachments, logs, `secret.key`) lives in `DATA_DIR`:
`/data` in the image, a named volume in compose.

Every variable the app reads is listed in the repo root's `.env.example`. GitHub setup (the OAuth app for
sign-in, the read-only GitHub App) is in `docs/github-app.md`.

**The image has no server-run agent.** In the multi-team setup each teammate runs their own agent with `trun`, so
the server needs none. A project that is *not* linked to a GitHub repo still relies on the legacy server-run
agent (`AGENT_BIN`, the Cursor `agent` CLI, signed in on the server). Use the systemd install below for that.

## Docker compose (recommended for self-hosters)

```sh
cp deploy/.env.example deploy/.env      # fill in PUBLIC_URL, GitHub OAuth + App, ADMIN_GITHUB_LOGINS
docker compose -f deploy/docker-compose.yml up -d
docker compose -f deploy/docker-compose.yml logs -f
```

- The worker starts once `web` is healthy. Both open (and migrate) the database; the migrations are
  idempotent, and waiting for `web` keeps the two from racing on the first start or an upgrade.
- Pin a version with `TICKET_RUNNER_VERSION=0.1.3` in `deploy/.env` (default `latest`). Tags are the app
  version in `backend/pyproject.toml`; the running version is shown at `/api/health` and in the side bar.
- HTTPS: put a proxy in front, e.g. Caddy with `deploy/Caddyfile.example`. Set `TRUSTED_PROXIES` to the proxy's
  address so the app trusts its `X-Forwarded-For`/`-Proto` (a proxy on the host: publish
  `127.0.0.1:8000:8000` and use `127.0.0.1`; a proxy container on the compose network: `172.16.0.0/12`).
  `FORWARDED_ALLOW_IPS` overrides it for uvicorn only.

### Backups

SQLite runs in WAL mode, so copy it with `.backup`, not `cp`:

```sh
docker compose -f deploy/docker-compose.yml exec web \
  python -c "import sqlite3; s=sqlite3.connect('/data/tickets.sqlite'); d=sqlite3.connect('/data/backup.sqlite'); s.backup(d); d.close()"
docker compose -f deploy/docker-compose.yml cp web:/data/backup.sqlite ./tickets-$(date +%F).sqlite
```

Also keep `/data/attachments/` and `/data/secret.key` (or set `SECRET_KEY`), e.g.
`docker run --rm -v ticket-runner_data:/data -v "$PWD":/out alpine tar czf /out/data.tgz -C /data .`

### Upgrades

```sh
docker compose -f deploy/docker-compose.yml pull
docker compose -f deploy/docker-compose.yml up -d
```

Back up first. Migrations run when the new web container starts. To roll back, set `TICKET_RUNNER_VERSION`
to the previous tag and restore the backup if the schema changed.

## systemd (bare VPS)

As root, on Debian or Ubuntu with Python 3.12, Node 24 and git:

```sh
useradd --system --home /var/lib/ticket-runner --shell /usr/sbin/nologin ticket-runner
git clone https://github.com/<you>/ticket-runner /opt/ticket-runner && cd /opt/ticket-runner
python3 -m venv backend/.venv && backend/.venv/bin/pip install ./backend
(cd frontend && npm ci && npm run build)
cp .env.example .env && chmod 600 .env && chown ticket-runner .env     # fill it in
cp deploy/systemd/*.service /etc/systemd/system/
systemctl daemon-reload && systemctl enable --now ticket-runner-web ticket-runner-worker
```

The units set `TICKET_RUNNER_ROOT=/opt/ticket-runner` and `DATA_DIR=/var/lib/ticket-runner` (created by
systemd), and bind the web process to `127.0.0.1:8000`; put Caddy in front (`deploy/Caddyfile.example`,
`TRUSTED_PROXIES=127.0.0.1,::1`). For projects without a GitHub repo, install the agent CLI (`AGENT_BIN`) for the
`ticket-runner` user.

Backup: `sqlite3 /var/lib/ticket-runner/tickets.sqlite ".backup '/root/tickets-$(date +%F).sqlite'"`, plus
`attachments/` and `secret.key`.

Upgrade: `git pull`, `backend/.venv/bin/pip install ./backend`, rebuild the frontend, then
`systemctl restart ticket-runner-web ticket-runner-worker`.
