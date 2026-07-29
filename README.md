# Beacon

[![CI](https://img.shields.io/badge/CI-GitHub_Actions-2088FF?logo=githubactions&logoColor=white)](.github/workflows/ci.yml)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)](docker-compose.yml)
[![Tailwind CSS](https://img.shields.io/badge/UI-Tailwind_CSS-06B6D4?logo=tailwindcss&logoColor=white)](package.json)
[![Version](https://img.shields.io/badge/version-2.0.0-4C1D95)](pyproject.toml)

Beacon is a local agentic API bridge. It forwards compatible HTTP and SSE requests to a configured upstream API, records safe call metadata in SQLite, and provides a browser dashboard for operational visibility.

## Highlights

- Explicit `/beacon/` routing for compatible API paths, including streaming responses.
- Local Tailwind CSS dashboard with incremental JSON polling.
- Dashboard includes a traffic-light emoji favicon.
- Summary metrics, recent calls, error filtering, model/endpoint search, and daily call-limit visibility.
- SQLite persistence with explicit export/import helpers.
- Headless `--no-ui` mode for JSON logs.
- Docker Compose runtime with loopback-only host publishing by default.

## Quick start

### Local

```bash
cp .env.example .env
# Edit .env and set BEACON_UPSTREAM_URL and BEACON_BEARER_TOKEN.
./scripts/run-local.sh
```

Open <http://127.0.0.1:9099/> to use the dashboard.

Send a compatible request through Beacon:

```bash
curl http://127.0.0.1:9099/beacon/v1/messages \
  -H "content-type: application/json" \
  -d '{"model":"provider-model","messages":[]}'
```

The local runner creates `.venv`, installs Beacon in editable mode, and starts `python -m beacon`. Use `./scripts/run-local.sh --no-ui` for API-only operation with JSON logs on stdout.

### Docker Compose

```bash
cp .env.example .env
# Edit .env and set BEACON_UPSTREAM_URL and BEACON_BEARER_TOKEN.
docker compose up --build -d
docker compose logs -f beacon
```

Open <http://127.0.0.1:9099/>. The default service serves both the dashboard and the upstream-compatible API. The host port is bound to loopback; the container itself listens on `0.0.0.0`.

The SQLite database lives in the external `beacon_data` volume and survives `docker compose down`. On a new machine, create it once before starting:

```bash
docker volume create beacon_data
```

Do not use `docker volume rm beacon_data` or `docker compose down -v` when the data must be preserved.

## Routing and metrics

Only `/beacon/` paths are forwarded to the configured upstream and recorded as calls. Beacon removes that prefix before forwarding, so `/beacon/v1/messages` reaches the upstream as `/v1/messages`. Browser discovery requests, unprefixed API paths, and unknown paths return locally and do not affect metrics or the daily limit.

The web dashboard uses these local routes:

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/` | Dashboard HTML |
| `GET` | `/dashboard` | Dashboard HTML alias |
| `GET` | `/dashboard/api` | Metrics and recent calls JSON |
| `GET` | `/dashboard/api/config` | Current non-secret runtime settings, budget status, and configuration history |
| `PUT` | `/dashboard/api/config` | Persist and apply non-secret runtime setting overrides |
| `GET` | `/dashboard/static/*` | Bundled UI assets, including CSS, JavaScript, and the traffic-light emoji favicon |
| `*` | `/beacon/*` | Forwarded upstream-compatible API traffic |

Dashboard filters are passed as `view=recent|errors` and optional `q`, which matches endpoint and model values.

## Configuration

| Variable | Default | Description |
|---|---:|---|
| `BEACON_UPSTREAM_URL` | — | Base URL of the compatible upstream API. Required. |
| `BEACON_BEARER_TOKEN` | — | Upstream token. Required; never logged. |
| `BEACON_HOST` | `127.0.0.1` | Listener bind address. |
| `BEACON_PORT` | `9099` | Listener port. |
| `BEACON_DB_PATH` | `beacon.db` | SQLite database path. |
| `BEACON_READ_TIMEOUT` | `600` | Upstream read timeout in seconds. |
| `BEACON_UI_REFRESH_INTERVAL` | `1.0` | Dashboard polling interval in seconds. |
| `BEACON_DAILY_CALL_LIMIT` | — | Optional daily successful-call limit; `0` explicitly blocks counted calls. |
| `BEACON_MONTHLY_CALL_LIMIT` | — | Optional monthly successful-call budget. |
| `BEACON_DAILY_CALL_LIMIT_BLOCKING` | `false` | Return HTTP 429 at the limit when `true`. |
| `BEACON_DEBUG` | `false` | Write raw streamed responses to the debug directory. |
| `BEACON_DEBUG_DIR` | `beacon-debug` | Directory for raw debug streams. |

The dashboard can override the non-secret runtime settings `BEACON_UPSTREAM_URL`, `BEACON_READ_TIMEOUT`,
`BEACON_UI_REFRESH_INTERVAL`, `BEACON_DAILY_CALL_LIMIT`,
`BEACON_MONTHLY_CALL_LIMIT`, `BEACON_DAILY_CALL_LIMIT_BLOCKING`,
`BEACON_DEBUG`, and `BEACON_DEBUG_DIR`. It can also replace the default HTTP
2xx counted-status rule with an explicit comma-separated list. The dashboard
shows whether the daily limit fits the monthly budget and can suggest a daily
limit without applying it automatically.
Environment values are the defaults; valid values saved from the dashboard are
persisted in Beacon's SQLite database and take precedence until cleared. The
bearer token remains environment-only and is never returned by
`/dashboard/api/config`.

Only upstream HTTP 2xx responses count toward daily usage by default. An
explicit status-code list saved in the dashboard replaces that default. Failed
responses and transport exceptions remain visible in the Calls and Errors views
for diagnosis but do not consume the daily limit unless explicitly selected.
The dashboard reports daily-limit validity, monthly-budget consistency, and
current monthly usage separately. Monthly suggestions use the full monthly
budget divided by calendar days; saved configuration changes are retained as
timestamped history so prior limits are not mistaken for current values.

The configuration endpoint accepts the non-secret keys `upstream_url`,
`read_timeout`, `refresh_interval`, `daily_call_limit`,
`monthly_call_limit`, `daily_call_limit_blocking`, `debug`, `debug_dir`, and
`counted_status_codes`. Values are persisted in SQLite and applied to the
running process without a restart; unknown or malformed updates return HTTP
400. `counted_status_codes` accepts comma-separated HTTP codes from 100 through
599. `GET /dashboard/api/config?suggest=true` includes the calculated daily
suggestion. The endpoint never returns the bearer token.

## Development

Install test dependencies and run the complete suite:

```bash
.venv/bin/python -m pip install -r requirements/test.txt
.venv/bin/python -m pytest -v
```

Build the checked-in Tailwind stylesheet:

```bash
npm ci
npm run build:css
```

Run the complete local verification gate, including tests and the stylesheet
build, with:

```bash
npm run verify
```

The CI workflow also compiles Python sources, validates Docker Compose, and builds the container image. See [docs/TESTING.md](docs/TESTING.md) for the test pyramid and validation details.

## Data operations

Stop Beacon before copying its SQLite database:

```bash
./scripts/export-beacon-data.sh beacon-export.db
./scripts/import-beacon-data.sh beacon-import.db
```

Exports contain sensitive call metadata and must be handled accordingly.

## Security

Beacon is designed for trusted local use. Do not expose its port without authentication.

The bearer token is forwarded only to `BEACON_UPSTREAM_URL`; it is never written to SQLite, stdout, error messages, or dashboard JSON.

## Contributing

Keep changes focused, add regression coverage, rebuild Tailwind when UI classes change, and run the documented checks. Never commit `.env`, database files, raw debug streams, or exported call data.

## License

MIT
