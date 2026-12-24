# One image for both processes: `ticket-runner serve` (the default CMD) and `ticket-runner worker`.
# Build from the repo root: docker build -f deploy/Dockerfile -t ticket-runner .
#
# The legacy server-run agent (AGENT_BIN, the Cursor `agent` CLI) is not in this image. Projects linked to a
# GitHub repo are worked by each teammate's own agent through `trun`; a project without a repo needs the
# non-Docker install (deploy/README.md, systemd).

FROM node:24-bookworm-slim AS frontend
WORKDIR /src/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# The trun CLI from the same commit: the server serves it at /api/cli and expects this version (cliversion.py).
# Official images copy the wheel from the GitHub release (cli/published, staged by
# scripts/release_version.py --write on the Image workflow) and refuse a SHA256SUMS mismatch, so the
# file the server serves is the file the release published. cli/published/.required, written by
# --write on the Image workflow, refuses to build a second wheel when that staged file is missing.
# A local or self-hosted build with no staged wheel still builds one: Python 3.12, pinned
# setuptools/wheel, SOURCE_DATE_EPOCH from cli/SOURCE_DATE_EPOCH.
FROM python:3.12-slim AS cli
COPY cli/ /src/cli/
COPY scripts/install_cli_wheel.py scripts/check_cli_wheel.py /src/scripts/
RUN rm -rf /src/cli/build /src/cli/dist \
  && python /src/scripts/install_cli_wheel.py /src/cli /dist

FROM python:3.12-slim

RUN apt-get update \
  && apt-get install -y --no-install-recommends git ca-certificates tini \
  && rm -rf /var/lib/apt/lists/*

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    TICKET_RUNNER_ROOT=/app \
    DATA_DIR=/data

WORKDIR /app

COPY backend/ /tmp/backend/
RUN pip install /tmp/backend && rm -rf /tmp/backend

# Read at runtime from TICKET_RUNNER_ROOT: the standing ticket rules, the plan documents and the project templates.
COPY docs/ /app/docs/
COPY templates/ /app/templates/
COPY --from=frontend /src/frontend/dist/ /app/frontend/dist/
COPY --from=cli /dist/ /app/cli-dist/

RUN useradd --uid 10001 --user-group --home-dir /data --no-create-home ticket-runner \
  && mkdir -p /data \
  && chown ticket-runner:ticket-runner /data \
  && chmod 700 /data

USER 10001:10001
VOLUME /data
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4).status == 200 else 1)"]

ENTRYPOINT ["/usr/bin/tini", "--"]
# serve reads FORWARDED_ALLOW_IPS, else TRUSTED_PROXIES, for the proxies whose X-Forwarded-* it trusts.
CMD ["ticket-runner", "serve", "--host", "0.0.0.0", "--port", "8000"]
