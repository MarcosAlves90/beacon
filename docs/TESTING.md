# Testing — Beacon

## Test pyramid

```
      /\
     /  \       integration (`tests/integration/test_server.py`) — HTTP handler,
    /----\      dashboard routes, runtime configuration, budgets, and forwarding
   /      \     unit (`tests/unit/test_repository.py`, `tests/unit/test_dashboard.py`)
  /--------\    — SQLite logic and safe dashboard serialization
```

There is no browser end-to-end suite: the upstream is external and the UI is a local static dashboard. Testing the HTTP layer with `aiohttp`'s test client plus the checked-in asset build covers the relevant contract without real network access.

## Tools

| Tool | Minimum version | Purpose |
|---|---:|---|
| `pytest` | 8.0 | Test runner |
| `pytest-asyncio` | 0.24 | Async test support |
| `pytest-aiohttp` | 1.0 | `aiohttp_client` fixture |
| `tailwindcss` | 3.4 | Local dashboard stylesheet build |

Test dependencies are declared in `requirements/test.txt`.

## Setup

```bash
.venv/bin/python -m pip install -r requirements/test.txt
```

## Run tests

```bash
# Full suite
.venv/bin/python -m pytest -v

# Unit tests only
.venv/bin/python -m pytest tests/unit -v

# Integration tests only
.venv/bin/python -m pytest tests/integration -v

# Rebuild the checked-in dashboard stylesheet
npm ci
npm run build:css

# CI-equivalent local gate: tests plus the checked-in CSS build
npm run verify
```

Expected runtime is under one second for the full suite in a warm environment. Integration tests require permission to bind a local test socket.

## Test files

### `tests/unit/`

Tests `repository.query_billable_count_today` using a temporary SQLite database. Each test receives a clean database through an autouse fixture. `test_dashboard.py` also verifies that dashboard call serialization is explicitly allowlisted.

Covered cases:

- Empty database returns zero.
- 200 and 201 responses are counted by the default 2xx rule.
- 404 and other non-2xx responses are excluded by default.
- Calls from the previous day are excluded.
- Configured status-code predicates select which calls count toward usage.
- `BEACON_DB_PATH` selects a writable database path.
- Dashboard call serialization is explicitly allowlisted.

### `tests/integration/test_server.py`

Tests `server._handle` through `aiohttp.test_utils.TestClient`. The upstream is mocked with `unittest.mock.patch("httpx.AsyncClient")`, and SQLite uses a temporary database.

Covered cases:

- HTTP 429 when the blocking daily limit is reached.
- Valid JSON shape for rate-limit responses.
- Pass-through below the limit or with blocking disabled.
- 404 exclusion from the blocking count.
- Generic SSE usage extraction.
- Generic client headers and multiple configured upstream URLs.
- Web dashboard HTML and JSON routes with view/filter handling.
- Runtime configuration read/update, validation, persistence, and history.
- Monthly budget status, daily-limit consistency, and suggestion behavior.
- Static dashboard assets, including the emoji favicon.
- Dashboard responses do not contain bearer-token data.

## Docker validation

When Docker is available:

```bash
docker compose config --quiet
docker compose build
```

Validate persistence by recreating the Beacon container without removing `beacon_data`. Do not use `docker compose down -v` during this test.

The web dashboard can be smoke-tested manually with:

```bash
docker compose up --build -d beacon
curl -f http://127.0.0.1:9099/
```

## Coverage policy

There is no automated coverage gate. Every critical business path must have an explicit test, including daily-limit counting in `repository.py` and the blocking decision in `server.py`.

## CI gate

`.github/workflows/ci.yml` runs on pushes and pull requests. It compiles the package, runs the full test suite, validates the Compose configuration with the example environment, and builds the container image. The local `npm run build:css` command verifies the Tailwind source can regenerate the checked-in stylesheet.
