# Beacon

Beacon is a local control panel for compatible agentic API traffic. It proxies HTTP/SSE requests to one configured upstream, records safe request metadata in SQLite, enforces optional usage budgets, and exposes a Cupertino-inspired operational dashboard.

Version: **3.0.0**.

## What Beacon does

- Proxies only `/beacon/*` traffic and strips the `/beacon` prefix upstream.
- Reuses one process-wide `httpx.AsyncClient` for connection pooling.
- Streams SSE without buffering the full upstream response in memory.
- Persists metadata only by default: request ID, endpoint, model, tokens, latency, HTTP status, outcome, sizes, and estimated cost.
- Separates HTTP status from operational outcome (`completed`, `blocked`, `transport_error`, `upstream_interrupted`, `client_disconnected`).
- Enforces optional daily/monthly call, token, and estimated-cost budgets.
- Provides live dashboard updates through SSE with snapshot/polling fallback.
- Supports online SQLite export, retention cleanup, configuration history, restore, health/readiness endpoints, and request inspection.
- Keeps the upstream bearer token environment-only; it is never persisted or returned by dashboard APIs.

## Quick start

```bash
cp .env.example .env
# Set BEACON_UPSTREAM_URL and BEACON_BEARER_TOKEN.
./scripts/run-local.sh
```

Open `http://127.0.0.1:9099/`.

Proxy a request:

```bash
curl http://127.0.0.1:9099/beacon/v1/messages \
  -H 'content-type: application/json' \
  -d '{"model":"provider-model","messages":[]}'
```

Headless mode:

```bash
./scripts/run-local.sh --no-ui
```

## Dashboard

The UI is dependency-free HTML/CSS/ES modules. No frontend framework or runtime CDN is required.

Sections:

- **Overview** — calls, tokens, health, budget progress, trends, top models/endpoints.
- **Traffic** — server-side search/filtering, cursor pagination, responsive mobile cards, request inspector.
- **Usage** — call/token/cost budgets and historical usage.
- **Diagnostics** — upstream state, p50/p95/p99 latency, warnings and runtime state.
- **Data** — database size, online export/import, retention cleanup and call-history deletion.
- **Settings** — connection, timezone, budgets, pricing, alert thresholds, debug capture and configuration history.

Desktop shortcuts include `⌘/Ctrl+K` for the command palette, `⌘/Ctrl+,` for Settings, `1–5` for primary sections, and `Esc` for dialogs.

Appearance defaults to the operating-system preference and supports explicit System/Light/Dark selection in the browser.

## API routes

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/healthz` | Process liveness |
| `GET` | `/readyz` | SQLite readiness |
| `GET` | `/`, `/dashboard` | Dashboard shell |
| `GET` | `/dashboard/api` | Current snapshot, health, budgets, trends, recent calls |
| `GET` | `/dashboard/api/events` | Dashboard SSE event stream |
| `GET` | `/dashboard/api/calls` | Filtered/cursor-paginated calls |
| `GET` | `/dashboard/api/calls/{request_id}` | Request metadata detail |
| `GET` | `/dashboard/api/config` | Non-secret runtime configuration/history |
| `PUT` | `/dashboard/api/config` | Validate, persist, and apply runtime overrides |
| `POST` | `/dashboard/api/config/restore/{history_id}` | Restore a prior configuration snapshot |
| `GET` | `/dashboard/api/data` | Data status |
| `POST` | `/dashboard/api/data/cleanup` | Apply retention immediately |
| `GET` | `/dashboard/api/data/export` | Consistent online SQLite backup |
| `POST` | `/dashboard/api/data/import` | Validate and replace data from a Beacon backup |
| `DELETE` | `/dashboard/api/data` | Delete recorded calls after explicit confirmation |
| `*` | `/beacon/*` | Forward compatible upstream traffic |

## Configuration

Required locally:

| Variable | Default | Description |
| --- | ---: | --- |
| `BEACON_UPSTREAM_URL` | — | Authoritative HTTP/HTTPS upstream base URL; recreate the process/container after changing it |
| `BEACON_BEARER_TOKEN` | — | Upstream bearer token; environment-only |
| `BEACON_HOST` | `127.0.0.1` | Bind address |
| `BEACON_PORT` | `9099` | Port |
| `BEACON_DB_PATH` | `beacon.db` | SQLite database path |
| `BEACON_ALLOW_REMOTE` | `false` | Required opt-in for a non-loopback process bind |
| `BEACON_INBOUND_AUTH` | `auto` | `auto`, `required`, or `disabled`; `auto` requires auth for non-loopback binds |
| `BEACON_ACCESS_TOKEN` | — | Inbound secret when authentication is required; never used upstream |

Runtime/usage controls:

| Variable | Default | Description |
| --- | ---: | --- |
| `BEACON_READ_TIMEOUT` | `600` | Upstream read timeout in seconds |
| `BEACON_UI_REFRESH_INTERVAL` | `1.0` | Snapshot refresh interval/fallback |
| `BEACON_REPORTING_TIMEZONE` | `UTC` | IANA timezone for daily/monthly reporting |
| `BEACON_DAILY_CALL_LIMIT` | — | Optional daily call budget |
| `BEACON_MONTHLY_CALL_LIMIT` | — | Optional monthly call budget |
| `BEACON_DAILY_TOKEN_LIMIT` | — | Optional daily token budget |
| `BEACON_MONTHLY_TOKEN_LIMIT` | — | Optional monthly token budget |
| `BEACON_MONTHLY_COST_LIMIT` | — | Optional monthly estimated-cost budget |
| `BEACON_DAILY_CALL_LIMIT_BLOCKING` | `false` | Enforce configured budgets with HTTP 429 |
| `BEACON_COUNTED_STATUS_CODES` | HTTP 2xx | Comma-separated statuses that count as billable calls |
| `BEACON_MODEL_PRICING` | `{}` | Local per-model pricing JSON; never fetched automatically |

Data/diagnostics:

| Variable | Default | Description |
| --- | ---: | --- |
| `BEACON_RETENTION_DAYS` | `90` | Automatic call-metadata retention; blank disables |
| `BEACON_DEBUG` | `false` | Capture raw streamed upstream bytes locally |
| `BEACON_DEBUG_DIR` | `beacon-debug` | Debug capture directory |
| `BEACON_ALERT_BUDGET_THRESHOLD` | `80` | Budget warning percent |
| `BEACON_ALERT_ERROR_RATE_THRESHOLD` | `20` | Error-rate warning percent |
| `BEACON_ALERT_P95_MS` | `10000` | p95 latency warning threshold |

Pricing example:

```json
{
  "provider-model": {
    "input_per_million": 3,
    "output_per_million": 15,
    "cache_read_per_million": 0.3,
    "cache_write_per_million": 3.75
  }
}
```

Estimated cost is advisory metadata, not provider billing data.

## Security model

Beacon is local-first. Inbound authentication and upstream authentication are separate trust boundaries.

A loopback bind validates the incoming `Host` header. Administrative writes reject foreign `Origin` values.

A non-loopback process bind requires explicit opt-in:

```env
BEACON_ALLOW_REMOTE=true
```

`BEACON_INBOUND_AUTH=auto` is the secure default: loopback binds do not require an inbound token and non-loopback binds do. A remotely exposed Beacon should use:

```env
BEACON_ALLOW_REMOTE=true
BEACON_INBOUND_AUTH=required
BEACON_ACCESS_TOKEN=<strong-random-secret>
```

Authenticated inbound traffic accepts either:

```http
Authorization: Bearer <BEACON_ACCESS_TOKEN>
```

or HTTP Basic authentication with username `beacon` and the access token as password. `/healthz` and `/readyz` remain unauthenticated for runtime health checks.

For `/beacon/*`, client-supplied upstream credentials are never authoritative. Beacon removes incoming `Authorization` and `x-api-key` headers and sends `Authorization: Bearer <BEACON_BEARER_TOKEN>` to the configured upstream. In remote mode, `BEACON_ACCESS_TOKEN` authenticates only the client-to-Beacon hop and is never forwarded upstream.

`BEACON_UPSTREAM_ALLOWLIST` restricts the upstream host accepted from `BEACON_UPSTREAM_URL` at startup. When it is blank, Beacon defaults the allowlist to that URL's hostname. The upstream URL is environment-authoritative and cannot be changed through runtime configuration. This reduces the risk of redirecting the environment-only upstream bearer token to an unintended host.

Debug stream capture is disabled by default and requires explicit confirmation through the dashboard because raw streams may contain prompts, responses, or other sensitive content.

## SQLite and data lifecycle

Beacon uses SQLite with WAL mode, `synchronous=NORMAL`, a 5-second busy timeout, and short-lived repository connections. Existing 2.x databases are migrated additively with `ALTER TABLE`; recorded calls are retained.

Create a consistent backup while Beacon is running:

```bash
python -m beacon export beacon-export.db
# or
./scripts/export-beacon-data.sh beacon-export.db
```

Import through the dashboard while the process is running, or stop Beacon before replacing the database through the CLI:

```bash
python -m beacon import beacon-export.db
```

Run retention manually:

```bash
python -m beacon cleanup --days 90
```

Exports contain operational metadata and should be treated as sensitive.

## Docker Compose

Create the persistent volume and configuration:

```bash
docker volume create beacon_data
cp .env.example .env
```

Set `BEACON_UPSTREAM_URL` and `BEACON_BEARER_TOKEN` in `.env`.

Then:

```bash
docker compose up --build -d
docker compose logs -f beacon
```

The Compose file binds the process to `0.0.0.0` inside the container but publishes the host port only on `127.0.0.1`. It therefore sets `BEACON_INBOUND_AUTH=disabled`, so Claude or another local client may send its own placeholder `Authorization`/`x-api-key` values without being rejected; Beacon strips them before forwarding and injects the authoritative `BEACON_BEARER_TOKEN`.

Do not keep that mode if the host port is changed to a remote/public bind or if untrusted workloads share the container network. Before remote exposure, set `BEACON_INBOUND_AUTH=required`, configure a strong `BEACON_ACCESS_TOKEN`, and then change the publication deliberately.

The container runs as a non-root user, drops Linux capabilities, enables `no-new-privileges`, uses a read-only root filesystem, and writes only to `/app/data` plus a temporary `/tmp` filesystem.

## Architecture

```text
browser
  │
  ├─ snapshot/SSE ──> dashboard routes ──> repository ──> SQLite/WAL
  │
client ──> /beacon/* ──> proxy ──> shared httpx client ──> upstream
                       │
                       ├─ budget guard
                       ├─ usage/cost normalization
                       ├─ metadata persistence
                       └─ event bus ──> dashboard SSE
```

Runtime modules are intentionally small and explicit:

```text
app.py        application composition, lifecycle, security
settings.py   configuration parsing/validation/precedence
budget.py     atomic in-process quota reservations/projections
proxy.py      forwarding, SSE handling, telemetry
usage.py      provider-neutral token normalization/cost estimates
dashboard.py  dashboard APIs and data operations
repository.py SQLite schema, migrations and queries
events.py     in-process dashboard event bus
server.py     public facade and CLI
```

See `docs/ARCHITECTURE.md` for invariants and design decisions.

## Development and verification

Install tests:

```bash
python -m pip install -r requirements/test.txt
```

Run all Python tests:

```bash
python -m pytest -q
```

The UI has no npm dependencies; Node is used only for deterministic static checks/build copying:

```bash
npm ci
npm run build:css
npm run check:js
npm run verify
```

Runtime dependency versions used by CI/Docker are pinned in `requirements/runtime.lock.txt`. `pyproject.toml` keeps compatible ranges for normal package installation.

See `docs/TESTING.md` for the full test matrix.

## License

MIT
