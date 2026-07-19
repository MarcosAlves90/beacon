#!/usr/bin/env python3
"""
Beacon is an agentic API bridge for a configured compatible upstream. It logs
each call to SQLite and forwards responses unchanged, including SSE streams.

Usage:
    python -m beacon           # run the web dashboard and API bridge
    python -m beacon --no-ui   # run the API bridge with JSON logs only
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from aiohttp import ClientConnectionResetError, web
from dotenv import load_dotenv

from . import repository

load_dotenv()

_DEBUG_DIR = Path(os.getenv("BEACON_DEBUG_DIR", Path.cwd() / "beacon-debug"))
_HOP_BY_HOP = {
    "host",
    "content-length",
    "transfer-encoding",
    "connection",
    "keep-alive",
    "proxy-connection",
    "authorization",
}
_BEACON_PATH_PREFIX = "/beacon/"

@dataclass(frozen=True)
class Settings:
    upstream_url: str | None
    bearer_token: str | None
    host: str
    port: int
    debug: bool
    no_ui: bool
    daily_call_limit: int | None
    daily_call_limit_blocking: bool
    refresh_interval: float


def _bool_env(name: str) -> bool:
    return os.getenv(name, "").lower() in {"1", "true", "yes", "on"}


def _read_port() -> int:
    raw = os.getenv("BEACON_PORT", "9099")
    try:
        port = int(raw)
    except ValueError as exc:
        raise SystemExit(f"Error: BEACON_PORT is invalid: {raw!r}") from exc
    if not (1 <= port <= 65535):
        raise SystemExit(f"Error: BEACON_PORT is outside the valid range: {port}")
    return port


def _load_settings(no_ui: bool = False) -> Settings:
    upstream = os.getenv("BEACON_UPSTREAM_URL", "").strip().rstrip("/")
    token = os.getenv("BEACON_BEARER_TOKEN", "").strip()
    if not upstream:
        raise SystemExit("Error: BEACON_UPSTREAM_URL is missing. Copy .env.example and fill it in.")
    scheme = urlsplit(upstream).scheme
    if scheme not in {"http", "https"}:
        raise SystemExit(f"Error: BEACON_UPSTREAM_URL is invalid: {upstream!r}")
    if not token:
        raise SystemExit("Error: BEACON_BEARER_TOKEN is missing. Copy .env.example and fill it in.")
    daily_limit: int | None = None
    raw_limit = os.getenv("BEACON_DAILY_CALL_LIMIT", "").strip()
    if raw_limit:
        try:
            daily_limit = int(raw_limit)
        except ValueError as exc:
            raise SystemExit(f"Error: BEACON_DAILY_CALL_LIMIT is invalid: {raw_limit!r}") from exc
    raw_refresh_interval = os.getenv("BEACON_UI_REFRESH_INTERVAL", "1.0").strip()
    try:
        refresh_interval = float(raw_refresh_interval)
    except ValueError as exc:
        raise SystemExit(
            f"Error: BEACON_UI_REFRESH_INTERVAL is invalid: {raw_refresh_interval!r}"
        ) from exc
    if refresh_interval <= 0:
        raise SystemExit("Error: BEACON_UI_REFRESH_INTERVAL must be greater than zero")

    return Settings(
        upstream_url=upstream,
        bearer_token=token,
        host=os.getenv("BEACON_HOST", "127.0.0.1").strip() or "127.0.0.1",
        port=_read_port(),
        debug=_bool_env("BEACON_DEBUG"),
        no_ui=no_ui,
        daily_call_limit=daily_limit,
        daily_call_limit_blocking=_bool_env("BEACON_DAILY_CALL_LIMIT_BLOCKING"),
        refresh_interval=refresh_interval,
    )


def _json_log(event: str, **fields) -> None:
    payload = {
        "event": event,
        "ts": datetime.now(timezone.utc).isoformat(),
        **fields,
    }
    print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), flush=True)


def _request_id() -> str:
    return uuid.uuid4().hex[:12]


def _forward_headers(request: web.Request, bearer_token: str) -> dict[str, str]:
    headers = {
        k: v for k, v in request.headers.items() if k.lower() not in _HOP_BY_HOP
    }
    headers["Authorization"] = f"Bearer {bearer_token}"
    return headers


def _response_headers(headers: httpx.Headers) -> dict[str, str]:
    return {
        k: v
        for k, v in headers.items()
        if k.lower() not in {
            "content-length",
            "transfer-encoding",
            "connection",
            "keep-alive",
            "proxy-connection",
            "content-encoding",
        }
    }


def _is_beacon_path(path: str) -> bool:
    """Only requests explicitly addressed to Beacon reach the upstream."""
    return path.startswith(_BEACON_PATH_PREFIX)


def _upstream_rel_url(request: web.Request) -> str:
    """Remove Beacon's routing prefix while preserving the query string."""
    upstream_path = request.path[len(_BEACON_PATH_PREFIX) - 1 :] or "/"
    return str(request.rel_url.with_path(upstream_path).with_query(request.rel_url.query))


def _is_stream_request(body: bytes) -> bool:
    try:
        data = json.loads(body)
    except Exception:
        return b'"stream":true' in body or b'"stream": true' in body
    return bool(data.get("stream"))


def _parse_usage(body: bytes) -> tuple[int, int, str | None]:
    """Extract usage and model values available in a JSON body."""
    try:
        data = json.loads(body)
        usage = data.get("usage", {})
        input_tok = (
            usage.get("input_tokens", 0)
            + usage.get("cache_read_input_tokens", 0)
            + usage.get("cache_creation_input_tokens", 0)
        )
        return input_tok, usage.get("output_tokens", 0), data.get("model")
    except Exception:
        return 0, 0, None


class _SSEUsageTracker:
    def __init__(self) -> None:
        self._buffer = ""
        self.input_tok = 0
        self.output_tok = 0
        self.model: str | None = None

    def feed(self, chunk: bytes) -> None:
        self._buffer += chunk.decode(errors="ignore")
        while True:
            newline = self._buffer.find("\n")
            if newline == -1:
                break
            line = self._buffer[:newline].rstrip("\r")
            self._buffer = self._buffer[newline + 1 :]
            self._consume_line(line)

    def finish(self) -> None:
        if self._buffer:
            self._consume_line(self._buffer.rstrip("\r"))
            self._buffer = ""

    def _consume_line(self, line: str) -> None:
        if not line.startswith("data:"):
            return
        payload = line[5:].strip()
        if not payload or payload == "[DONE]":
            return
        try:
            ev = json.loads(payload)
        except Exception:
            return
        # Best-effort extraction only; the SSE payload itself remains opaque.
        # This supports compatible event shapes without coupling forwarding to
        # a provider-specific event name.
        message = ev.get("message", {})
        self.model = self.model or ev.get("model") or message.get("model")
        usage = ev.get("usage") or message.get("usage") or {}
        self.input_tok = max(
            self.input_tok,
            usage.get("input_tokens", 0)
            + usage.get("cache_read_input_tokens", 0)
            + usage.get("cache_creation_input_tokens", 0),
        )
        self.output_tok = max(
            self.output_tok,
            usage.get("output_tokens", 0),
        )


def _dump_debug(ts: str, chunks: list[bytes]) -> None:
    _DEBUG_DIR.mkdir(exist_ok=True)
    safe_ts = ts.replace(":", "-").replace("+", "")
    path = _DEBUG_DIR / f"stream_{safe_ts}.txt"
    with path.open("w") as f:
        for chunk in chunks:
            f.write(chunk.decode(errors="replace"))
    _json_log("debug.dump", path=str(path))


def _emit(event: str, **fields) -> None:
    """Emit structured events without ever including configuration secrets."""
    _json_log(event, **fields)


_WEB_DIR = Path(__file__).with_name("web")


def _stats_json(row) -> dict[str, int | float]:
    return {
        "total": row["total"] or 0,
        "input_tokens": row["total_in"] or 0,
        "output_tokens": row["total_out"] or 0,
        "average_ms": round(row["avg_ms"] or 0),
        "errors": row["errors"] or 0,
    }


def _call_json(row) -> dict[str, str | int | None]:
    return {
        "timestamp": row["ts"],
        "endpoint": row["endpoint"],
        "model": row["model"],
        "input_tokens": row["input_tok"] or 0,
        "output_tokens": row["output_tok"] or 0,
        "duration_ms": row["duration_ms"],
        "status": row["status"],
    }


async def _dashboard_page(_request: web.Request) -> web.StreamResponse:
    return web.FileResponse(_WEB_DIR / "index.html")


async def _dashboard_data(request: web.Request) -> web.Response:
    today = datetime.now(timezone.utc).date().isoformat()
    month = today[:7]
    view = request.query.get("view", "recent")
    query = request.query.get("q", "").strip().casefold()
    all_stats = repository.query_stats_alltime()
    today_stats = repository.query_stats_today(today)
    month_stats = repository.query_stats_month(month)
    calls = repository.query_calls_recent(50)
    if view == "errors":
        calls = [call for call in calls if call["status"] >= 400]
    if query:
        calls = [
            call
            for call in calls
            if query in call["endpoint"].casefold()
            or query in (call["model"] or "").casefold()
        ]

    settings: Settings = request.app["settings"]
    return web.json_response({
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "stats": {
            "all_time": _stats_json(all_stats),
            "today": _stats_json(today_stats),
            "month": _stats_json(month_stats),
        },
        "daily_limit": {
            "used": repository.query_billable_count_today(today),
            "limit": settings.daily_call_limit,
        },
        "refresh_interval": settings.refresh_interval,
        "calls": [_call_json(call) for call in calls],
    })


async def _security_headers(_request: web.Request, response: web.StreamResponse) -> None:
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; script-src 'self'; style-src 'self'; "
        "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'",
    )
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    if _request.path == "/" or _request.path.startswith("/dashboard"):
        response.headers["Cache-Control"] = "no-store"


async def _handle(request: web.Request) -> web.StreamResponse:
    settings: Settings = request.app["settings"]

    # Browser discovery requests such as /favicon.ico and /robots.txt must not consume upstream quota or become dashboard calls.
    if not _is_beacon_path(request.path):
        return web.Response(status=404, text="Not found")

    if settings.daily_call_limit and settings.daily_call_limit_blocking:
        today = datetime.now(timezone.utc).date().isoformat()
        if repository.query_billable_count_today(today) >= settings.daily_call_limit:
            _emit(
                "request.blocked",
                endpoint=_upstream_rel_url(request),
                daily_limit=settings.daily_call_limit,
            )
            return web.Response(
                status=429,
                content_type="application/json",
                text=json.dumps({
                    "error": {
                        "type": "rate_limit_error",
                        "message": f"Daily call limit of {settings.daily_call_limit} reached.",
                    }
                }),
            )

    body = await request.read()
    endpoint = _upstream_rel_url(request)
    url = settings.upstream_url + endpoint
    headers = _forward_headers(request, settings.bearer_token or "")
    is_stream = _is_stream_request(body)
    request_id = _request_id()
    ts = datetime.now(timezone.utc).isoformat()
    t0 = time.perf_counter()

    _emit(
        "request.start",
        request_id=request_id,
        method=request.method,
        endpoint=endpoint,
        stream=is_stream,
    )

    # Some upstreams may take more than two minutes before the first byte.
    read_timeout = float(os.getenv("BEACON_READ_TIMEOUT", "600"))
    timeout = httpx.Timeout(connect=10.0, read=read_timeout, write=30.0, pool=10.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        if is_stream:
            return await _handle_stream(
                request=request,
                client=client,
                url=url,
                headers=headers,
                body=body,
                ts=ts,
                t0=t0,
                request_id=request_id,
                debug=settings.debug,
            )
        return await _handle_json(
            request=request,
            client=client,
            url=url,
            headers=headers,
            body=body,
            ts=ts,
            t0=t0,
            request_id=request_id,
        )


async def _handle_json(
    request: web.Request,
    client: httpx.AsyncClient,
    url: str,
    headers: dict,
    body: bytes,
    ts: str,
    t0: float,
    request_id: str,
) -> web.Response:
    try:
        resp = await client.request(request.method, url, headers=headers, content=body)
    except httpx.HTTPError as exc:
        duration_ms = int((time.perf_counter() - t0) * 1000)
        repository.insert_call(ts, _upstream_rel_url(request), None, 0, 0, duration_ms, 502)
        _emit(
            "request.error",
            request_id=request_id,
            method=request.method,
            endpoint=_upstream_rel_url(request),
            error=exc.__class__.__name__,
            duration_ms=duration_ms,
            stream=False,
        )
        return web.Response(status=502, text="Upstream unavailable")

    duration_ms = int((time.perf_counter() - t0) * 1000)
    input_tok, output_tok, model = _parse_usage(resp.content)

    repository.insert_call(
        ts,
        _upstream_rel_url(request),
        model,
        input_tok,
        output_tok,
        duration_ms,
        resp.status_code,
    )
    _emit(
        "request.finish",
        request_id=request_id,
        method=request.method,
        endpoint=_upstream_rel_url(request),
        status=resp.status_code,
        duration_ms=duration_ms,
        input_tokens=input_tok,
        output_tokens=output_tok,
        model=model,
        stream=False,
    )

    resp_headers = _response_headers(resp.headers)
    resp_headers["X-Beacon-Request-Id"] = request_id

    return web.Response(
        status=resp.status_code,
        headers=resp_headers,
        body=resp.content,
    )


async def _handle_stream(
    request: web.Request,
    client: httpx.AsyncClient,
    url: str,
    headers: dict,
    body: bytes,
    ts: str,
    t0: float,
    request_id: str,
    debug: bool,
) -> web.StreamResponse:
    tracker = _SSEUsageTracker()
    chunks: list[bytes] = []
    status = 502

    try:
        async with client.stream(request.method, url, headers=headers, content=body) as resp:
            status = resp.status_code
            stream_resp = web.StreamResponse(status=status)
            for key, value in _response_headers(resp.headers).items():
                stream_resp.headers[key] = value
            stream_resp.headers["X-Beacon-Request-Id"] = request_id
            if "Content-Type" not in stream_resp.headers:
                stream_resp.headers["Content-Type"] = "text/event-stream"
            try:
                await stream_resp.prepare(request)
            except (ClientConnectionResetError, ConnectionResetError):
                return stream_resp

            try:
                async for chunk in resp.aiter_bytes():
                    tracker.feed(chunk)
                    if debug:
                        chunks.append(chunk)
                    try:
                        await stream_resp.write(chunk)
                    except (ClientConnectionResetError, ConnectionResetError, asyncio.CancelledError):
                        break
            finally:
                tracker.finish()
                duration_ms = int((time.perf_counter() - t0) * 1000)
                repository.insert_call(
                    ts,
                    _upstream_rel_url(request),
                    tracker.model,
                    tracker.input_tok,
                    tracker.output_tok,
                    duration_ms,
                    status,
                )
                _emit(
                    "request.finish",
                    request_id=request_id,
                    method=request.method,
                    endpoint=_upstream_rel_url(request),
                    status=status,
                    duration_ms=duration_ms,
                    input_tokens=tracker.input_tok,
                    output_tokens=tracker.output_tok,
                    model=tracker.model,
                    stream=True,
                )
                if debug:
                    _dump_debug(ts, chunks)

            try:
                await stream_resp.write_eof()
            except (ClientConnectionResetError, ConnectionResetError, asyncio.CancelledError):
                pass
            return stream_resp

    except httpx.HTTPError as exc:
        duration_ms = int((time.perf_counter() - t0) * 1000)
        repository.insert_call(ts, _upstream_rel_url(request), None, 0, 0, duration_ms, 502)
        _emit(
            "request.error",
            request_id=request_id,
            method=request.method,
            endpoint=_upstream_rel_url(request),
            error=exc.__class__.__name__,
            duration_ms=duration_ms,
            stream=True,
        )
        return web.Response(status=502, text="Upstream unavailable")


async def _main_server(settings: Settings) -> None:
    repository.init()
    app = web.Application()
    app["settings"] = settings
    app.on_response_prepare.append(_security_headers)
    if not settings.no_ui:
        app.router.add_get("/", _dashboard_page)
        app.router.add_get("/dashboard", _dashboard_page)
        app.router.add_get("/dashboard/api", _dashboard_data)
        app.router.add_static("/dashboard/static", _WEB_DIR / "static")
    app.router.add_route("*", "/{path_info:.*}", _handle)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, settings.host, settings.port)
    await site.start()
    print(f"Beacon listening on http://{settings.host}:{settings.port}", flush=True)
    if not settings.no_ui:
        print(f"Dashboard: http://{settings.host}:{settings.port}/", flush=True)
    print(f"Upstream: {settings.upstream_url}", flush=True)
    print("Press Ctrl+C to stop.\n", flush=True)
    try:
        await asyncio.Event().wait()
    except (KeyboardInterrupt, asyncio.CancelledError):
        print("\nStopping...", flush=True)
    finally:
        await runner.cleanup()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="beacon",
        description="Beacon agentic API bridge for compatible upstream APIs.",
    )
    parser.add_argument(
        "--no-ui",
        action="store_true",
        help="Disable the web dashboard and emit JSON logs to stdout.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    settings = _load_settings(no_ui=args.no_ui)
    asyncio.run(_main_server(settings))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
