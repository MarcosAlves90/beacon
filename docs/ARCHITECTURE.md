# Beacon architecture

## Scope

Beacon is a single-process, local-first control plane around one compatible HTTP/SSE upstream. It intentionally avoids distributed infrastructure, a SPA framework, Redis, PostgreSQL, plugin systems, and multi-tenant authorization until a concrete requirement justifies them.

## Security invariants

1. `BEACON_BEARER_TOKEN` is never persisted, logged, returned by dashboard APIs, or shown in UI state.
2. A non-loopback process bind requires explicit opt-in. Inbound authentication defaults to required for non-loopback binds and may be explicitly disabled only when another trusted ingress boundary, such as the loopback-only Docker publication, owns reachability.
3. Runtime upstream changes can be constrained by `BEACON_UPSTREAM_ALLOWLIST`.
4. Dashboard state changes reject a foreign browser `Origin`.
5. Debug capture is opt-in because it stores raw stream bytes.
6. Normal traffic persistence contains metadata, not prompt/response bodies.
7. Client `Authorization` and `x-api-key` values are not upstream credentials: `/beacon/*` strips them and injects the environment-only `BEACON_BEARER_TOKEN` as the upstream bearer credential.
8. Hop-by-hop headers, including names nominated dynamically by `Connection`, do not cross the proxy boundary in either direction.

## Request flow

```text
request
  -> inbound security middleware when required by the ingress trust boundary
  -> /beacon prefix gate
  -> atomic budget reservation
  -> read body and extract safe model metadata
  -> shared httpx.AsyncClient
  -> HTTP response or streamed SSE
  -> normalize usage/cost
  -> persist metadata
  -> publish dashboard event
  -> release budget reservation
```

The budget reservation closes the check-then-forward race for concurrent calls in one Beacon process. SQLite remains the source of completed historical usage. Token and cost budgets are evaluated from completed recorded usage before forwarding; a single in-flight request may cross those usage-based thresholds because its final token/cost amount is not known in advance.

## HTTP status vs outcome

HTTP status is an upstream protocol result. Outcome is Beacon's operational result.

Examples:

- `200 + completed`
- `200 + upstream_interrupted`
- `200 + client_disconnected`
- `502 + transport_error`
- `429 + blocked`

Only completed calls whose status matches `counted_status_codes` contribute to call budgets. Token/cost aggregation also uses completed calls.

## Persistence

SQLite is configured with:

- WAL journal mode
- `synchronous=NORMAL`
- `busy_timeout=5000`
- foreign keys enabled
- additive startup migrations

Repository operations open short-lived connections. A consistent online export uses SQLite's backup API. Imports are checked for required tables and must pass `PRAGMA quick_check` before replacement.

## Live dashboard

The dashboard loads an HTTP snapshot and then subscribes to `/dashboard/api/events` over SSE. Events signal that state changed; the browser refreshes authoritative snapshots rather than treating the event stream as a second database. Polling remains a reconnect/fallback mechanism.

## Frontend

The frontend uses semantic CSS design tokens, plain HTML, SVG symbols, and ES modules. This keeps the runtime dependency-free while still supporting:

- adaptive desktop/sidebar and mobile/bottom navigation
- System/Light/Dark appearance
- reduced-motion preferences
- command palette and keyboard navigation
- request-inspector dialogs
- responsive traffic representations

## Extension rule

Add abstractions when a second concrete behavior or a measurable coupling problem exists. Do not introduce provider routers, queues, microservices, framework state stores, or remote coordination speculatively.
