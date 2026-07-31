# Beacon 3.0.0 verification report

Date: 2026-07-31

## Passed

- `python -m pytest -q`: 55 tests passed.
- `python -m compileall -q src tests`: passed.
- `npm ci`: passed with zero package vulnerabilities reported; the frontend has no npm runtime dependencies.
- `npm run build:css`: passed and regenerated the checked-in stylesheet deterministically.
- `npm run check:js`: all ES modules passed Node syntax validation.
- `npm run verify`: passed.
- `python -m beacon --help`: CLI smoke passed.
- Real-process HTTP smoke against a local fake upstream: JSON proxying, SSE proxying, request ID header, token normalization, estimated cost, SQLite persistence, health state, and dashboard snapshot all passed.
- Python wheel build: passed.
- Wheel content inspection: package modules, HTML and static assets present.
- Wheel runtime smoke using the built artifact: dashboard and ES-module assets served successfully.
- `docker-compose.yml` YAML structure validation: passed.
- Shell script syntax checks: passed.

## Environment-limited gates

- Docker/Compose execution could not be run in the provided runtime because the `docker` executable is not installed. CI performs both `docker compose config --quiet` and `docker compose build`.
- The installed Chromium binary is unusable in this runtime: even a headless `data:` URL hangs until killed. Browser-dependent rendering therefore could not be used as a local release gate here. Static frontend contracts, HTTP asset integration tests, CSS determinism and JavaScript syntax checks all passed instead.

## Test areas

The suite covers schema migration/WAL, usage/cost adapters, atomic call-budget reservations, daily/monthly call and token controls, monthly estimated-cost blocking, streaming outcomes, debug capture, request correlation, traffic filters/pagination, health/readiness, local and remote security boundaries, upstream allowlisting, configuration audit/restore, data export/import/retention, dashboard asset contracts and dependency-free frontend invariants.
