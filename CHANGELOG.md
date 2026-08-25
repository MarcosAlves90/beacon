# Changelog

All notable changes to Beacon are documented here.

## [Unreleased]

### Fixed

- Loopback-published Docker traffic no longer fails with HTTP 401 merely because Beacon binds `0.0.0.0` inside the container.

### Security

- Added an explicit inbound-authentication mode with a secure `auto` default: non-loopback binds require `BEACON_ACCESS_TOKEN` unless a trusted ingress boundary explicitly disables inbound auth.
- `/beacon/*` now strips both client `Authorization` and `x-api-key` credentials before injecting the environment-authoritative upstream bearer token.
- Request and response forwarding now removes the standard hop-by-hop header set plus headers nominated by `Connection`, preventing proxy-only metadata from leaking across hops.

### Changed

- Docker Compose now models its loopback-only host publication explicitly and does not require a redundant local inbound token by default.

## [3.0.0] - 2026-07-31

### Added

- Cupertino-inspired responsive dashboard with semantic design tokens, System/Light/Dark appearance, mobile navigation, command palette, keyboard shortcuts, request inspector, SVG icons, accessibility/reduced-motion handling, Usage, Diagnostics, Data and structured Settings views.
- Dashboard SSE updates with snapshot/polling fallback.
- Request IDs, methods, providers, stream flags, cache-token fields, byte counts, explicit outcomes/error types and estimated cost metadata.
- Server-side traffic search/filtering and cursor pagination.
- Daily/monthly token budgets, monthly estimated-cost budget, projections, local pricing configuration and alert thresholds.
- Health/readiness endpoints, data retention, online SQLite backup/import APIs and configuration restore.
- Remote-bind authentication, Host/Origin checks and optional upstream host allowlist.
- Runtime dependency lock and dependency-free frontend build.

### Changed

- Reused a single process-wide `httpx.AsyncClient` instead of creating one per request.
- Switched SQLite to WAL with a busy timeout and additive legacy schema migrations.
- Made call-budget reservations atomic within one Beacon process.
- Separated HTTP status from operational outcome; interrupted streams no longer synthesize HTTP 499.
- Stream debug capture writes incrementally instead of buffering the full stream in RAM.
- Normalized Anthropic/OpenAI-style usage metadata behind a provider-neutral adapter.
- Split the server monolith into focused app, settings, budget, proxy, usage, dashboard, event and repository modules.
- Docker runtime now uses a non-root user, read-only root filesystem, dropped capabilities and `no-new-privileges`.

### Security

- Non-loopback binds now require explicit `BEACON_ALLOW_REMOTE=true` plus `BEACON_ACCESS_TOKEN`.
- The upstream bearer token remains environment-only and is never returned through persisted configuration APIs.
- Enabling raw stream debug capture requires explicit confirmation.
- Imported SQLite backups must contain Beacon tables and pass SQLite integrity validation.

## [2.0.0] - 2026-07-18

- Established the Beacon package layout, `/beacon/` forwarding namespace, SQLite persistence, browser dashboard, runtime configuration and Docker Compose deployment.

## [1.0.0] - 2026-06-01

- Initial async HTTP/SSE bridge, request metadata logging and local usage dashboard.
