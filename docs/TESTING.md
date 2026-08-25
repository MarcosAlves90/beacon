# Testing — Beacon 3.0

## Gates

The baseline verification command is:

```bash
npm run verify
```

It executes:

1. `python -m pytest -q`
2. deterministic dashboard stylesheet build
3. JavaScript syntax checks for every ES module

Additional release checks:

```bash
python -m compileall -q src tests
python -m beacon --help
python -m pip wheel --no-deps --no-build-isolation .
```

When available:

```bash
docker compose config --quiet
docker compose build
```

A real Chromium headless smoke test should load the running dashboard and verify that the shell and initial API-backed content render without JavaScript errors.

## Test pyramid

```text
              browser smoke
            HTTP integration
      unit / repository / policy
```

`tests/conftest.py` uses `aiohttp.test_utils` directly; no `pytest-aiohttp` plugin is required.

## Critical coverage

The suite covers:

- additive migration of legacy `calls` tables
- WAL and busy-timeout configuration
- completed/outcome-aware billable counting
- cache-token and estimated-cost aggregation
- server-side search, filtering and cursor pagination
- online backup and configuration restore
- OpenAI/Anthropic-style usage normalization
- persistent/reused upstream HTTP client
- transport failures retaining request model metadata
- streamed upstream interruption without fake HTTP 499 status
- incremental debug capture
- `/beacon/` routing boundary
- concurrent call-budget reservation
- daily/monthly call and token budgets
- monthly estimated-cost blocking
- local/non-loopback security behavior and administrative origin checks
- explicit local-container versus remote inbound-auth trust boundaries
- removal of client `Authorization`/`x-api-key` credentials before authoritative upstream bearer injection
- health/readiness endpoints
- Cupertino dashboard/static asset delivery and security headers
- configuration validation/history/restore and secret exclusion
- data export/import, retention cleanup and destructive-delete confirmation

## Browser smoke

Start Beacon against a harmless unreachable upstream for dashboard-only smoke testing:

```bash
BEACON_UPSTREAM_URL=http://127.0.0.1:9 \
BEACON_BEARER_TOKEN=test \
BEACON_DB_PATH=/tmp/beacon-browser.db \
BEACON_PORT=19099 \
python -m beacon
```

Then use a local Chromium installation in headless mode to load `http://127.0.0.1:19099/`. The dashboard itself does not contact the configured upstream during normal page load.

## Dependency strategy

- `pyproject.toml` declares compatible package ranges.
- `requirements/runtime.lock.txt` pins the runtime graph used by Docker/CI.
- `requirements/test.txt` adds pytest tooling only.
- `package-lock.json` contains no frontend runtime packages.

The checked-in static CSS is generated from `src/beacon/web/styles.css` with a deterministic local copy step, so UI builds do not require registry access.
