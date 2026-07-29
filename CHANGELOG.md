# Changelog

All notable changes to Beacon are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added

- Added a local Tailwind CSS web dashboard with incremental JSON polling.
- Added a traffic-light emoji favicon to the web dashboard.
- Added persisted non-secret runtime configuration through the dashboard and
  `/dashboard/api/config`, including configuration history.
- Added monthly successful-call budgets, configurable counted HTTP status
  codes, budget consistency reporting, and daily-limit suggestions.

### Changed

- Dashboard usage metrics and daily/monthly limits now count successful calls
  matching the configured status-code rule; the default rule is HTTP 2xx.
- Namespaced forwarded API traffic under `/beacon/` so unrelated browser paths
  and alternate upstream API prefixes are not mistaken for Beacon calls.
- Replaced the terminal Rich dashboard in local and Docker usage with the web UI.
- Made the terminal dashboard timer-driven, keyboard-interactive, and resilient to refresh failures.
- Added pause/resume, view switching, filtering, help, clear, and safe quit controls.
- Added an opt-in Docker Compose `dashboard` profile with an attached TTY.

## [2.0.0] - 2026-07-18

### Added

- Beacon identity as an agentic API bridge.
- Standard `src/beacon/` package layout with unit and integration test directories.
- English-only source, documentation, configuration examples, and changelog.
- `pyproject.toml`, `python -m beacon`, and local runner scripts.
- Docker Compose runtime with the `beacon_data` named volume.

### Changed

- Renamed all project-specific environment variables to the `BEACON_` prefix.
- Renamed the image, service, volume, database, debug directory, and request ID header to Beacon names.
- Moved runtime code to `src/beacon/` and tests to `tests/`.
- Clean migration: old names and configuration aliases are not supported.

## [1.1.0] - 2026-07-04

### Added

- `BEACON_DAILY_CALL_LIMIT_BLOCKING`: the daily limit can be blocking (HTTP 429) or informational.
- `repository.query_billable_count_today`: counts billable calls and excludes 404 responses.
- Unit and integration test suites using `pytest`, `pytest-asyncio`, and `pytest-aiohttp`.
- Test dependency requirements and documented test strategy.

### Changed

- 404 responses no longer count toward the daily limit or dashboard counter.
- README run and test commands were corrected and expanded.

## [1.0.0] - 2026-06-01

### Added

- Async HTTP bridge using `aiohttp` and `httpx` with transparent SSE forwarding.
- SQLite call logging isolated from the HTTP layer.
- Rich dashboard with real-time today, month, and all-time statistics.
- Progress bar when `BEACON_DAILY_CALL_LIMIT` is configured.
- `--no-ui` mode for JSON logs on stdout.
- `BEACON_DEBUG` for raw stream dumps under `beacon-debug/`.
- Configurable `BEACON_READ_TIMEOUT`, defaulting to 600 seconds.
- Cross-platform local runner with automatic virtualenv setup.
