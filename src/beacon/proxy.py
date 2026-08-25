"""HTTP proxy forwarding, streaming and request telemetry."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from aiohttp import ClientConnectionResetError, web

from . import repository
from .context import BUDGET_GUARD_KEY, DATA_LOCK_KEY, EVENTS_KEY, HTTP_CLIENT_KEY, HttpClient, current_settings
from .settings import Settings
from .usage import Usage, estimate_cost, extract_model, extract_usage, extract_usage_payload

_HOP_BY_HOP = {
    "host", "content-length", "transfer-encoding", "connection", "keep-alive",
    "proxy-connection", "proxy-authenticate", "proxy-authorization", "te",
    "trailer", "upgrade", "authorization", "x-api-key",
}
_BEACON_PATH_PREFIX = "/beacon/"

def _json_log(event: str, **fields: Any) -> None:
    print(json.dumps({"event": event, "ts": datetime.now(timezone.utc).isoformat(), **fields}, ensure_ascii=False, separators=(",", ":")), flush=True)


def _emit(event: str, **fields: Any) -> None:
    _json_log(event, **fields)


def _request_id() -> str:
    return uuid.uuid4().hex[:12]


def _connection_tokens(headers: Any) -> set[str]:
    raw = headers.get("Connection", "")
    return {token.strip().lower() for token in raw.split(",") if token.strip()}


def _forward_headers(request: web.Request, bearer_token: str) -> dict[str, str]:
    blocked = _HOP_BY_HOP | _connection_tokens(request.headers)
    headers = {key: value for key, value in request.headers.items() if key.lower() not in blocked}
    headers["Authorization"] = f"Bearer {bearer_token}"
    return headers


def _response_headers(headers: httpx.Headers | dict[str, str]) -> dict[str, str]:
    blocked = {
        "content-length", "transfer-encoding", "connection", "keep-alive",
        "proxy-connection", "proxy-authenticate", "proxy-authorization", "te",
        "trailer", "upgrade", "content-encoding",
    } | _connection_tokens(headers)
    return {
        key: value
        for key, value in headers.items()
        if key.lower() not in blocked
    }


def _is_beacon_path(path: str) -> bool:
    return path.startswith(_BEACON_PATH_PREFIX)


def _upstream_rel_url(request: web.Request) -> str:
    upstream_path = request.path[len(_BEACON_PATH_PREFIX) - 1 :] or "/"
    return str(request.rel_url.with_path(upstream_path).with_query(request.rel_url.query))


def _is_stream_request(body: bytes) -> bool:
    try:
        data = json.loads(body)
    except Exception:
        return b'"stream":true' in body or b'"stream": true' in body
    return bool(data.get("stream")) if isinstance(data, dict) else False


def _parse_usage(body: bytes) -> tuple[int, int, str | None]:
    """Backward-compatible helper used by existing integrations/tests."""
    usage = extract_usage(body)
    return usage.input_tokens + usage.cache_read_tokens + usage.cache_write_tokens, usage.output_tokens, usage.model


def _recorded_stream_status(status: int, completed: bool) -> int:
    """Legacy helper retained for API compatibility; status is never rewritten."""
    _ = completed
    return status


class _SSEUsageTracker:
    def __init__(self) -> None:
        self._buffer = ""
        self.input_tok = 0
        self.cache_read_tok = 0
        self.cache_write_tok = 0
        self.output_tok = 0
        self.model: str | None = None

    def feed(self, chunk: bytes) -> None:
        self._buffer += chunk.decode(errors="ignore")
        while "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            self._consume_line(line.rstrip("\r"))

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
            event = json.loads(payload)
        except Exception:
            return
        if not isinstance(event, dict):
            return
        usage = extract_usage_payload(event)
        self.model = self.model or usage.model
        self.input_tok = max(self.input_tok, usage.input_tokens)
        self.cache_read_tok = max(self.cache_read_tok, usage.cache_read_tokens)
        self.cache_write_tok = max(self.cache_write_tok, usage.cache_write_tokens)
        self.output_tok = max(self.output_tok, usage.output_tokens)

    def usage(self) -> Usage:
        return Usage(self.input_tok, self.cache_read_tok, self.cache_write_tok, self.output_tok, self.model)



class DebugCapture:
    def __init__(self, enabled: bool, directory: Path, request_id: str, ts: str) -> None:
        self.enabled = enabled
        self._file = None
        self.path: Path | None = None
        if enabled:
            directory.mkdir(parents=True, exist_ok=True)
            safe_ts = ts.replace(":", "-").replace("+", "_")
            self.path = directory / f"stream_{safe_ts}_{request_id}.txt"
            self._file = self.path.open("wb")

    def write(self, chunk: bytes) -> None:
        if self._file is not None:
            self._file.write(chunk)

    def close(self) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None
            _emit("debug.dump", path=str(self.path))


# Compatibility helper: unlike the streaming path, this helper is only for direct callers.
def _dump_debug(ts: str, chunks: list[bytes], debug_dir: Path) -> None:
    capture = DebugCapture(True, debug_dir, "manual", ts)
    try:
        for chunk in chunks:
            capture.write(chunk)
    finally:
        capture.close()


async def _record_call(request: web.Request, call: repository.CallRecord) -> None:
    async with request.app[DATA_LOCK_KEY]:
        await asyncio.to_thread(repository.insert_call, call)
    event = {"type": "call.completed", "request_id": call.request_id, "outcome": call.outcome, "status": call.status, "at": call.finished_at}
    request.app[EVENTS_KEY].publish(event)


async def _handle(request: web.Request) -> web.StreamResponse:
    settings = current_settings(request)
    if not _is_beacon_path(request.path):
        raise web.HTTPNotFound(text="Not found")
    endpoint = _upstream_rel_url(request)
    allowed, reason = await request.app[BUDGET_GUARD_KEY].reserve(settings)
    if not allowed:
        ts = datetime.now(timezone.utc).isoformat()
        request_id = _request_id()
        await _record_call(
            request,
            repository.CallRecord(
                ts=ts,
                endpoint=endpoint,
                model=None,
                input_tok=0,
                output_tok=0,
                duration_ms=0,
                status=429,
                request_id=request_id,
                finished_at=ts,
                method=request.method,
                outcome="blocked",
                error_type="budget_limit",
            ),
        )
        _emit("request.blocked", request_id=request_id, endpoint=endpoint, reason=reason)
        return web.json_response({"error": {"type": "rate_limit_error", "message": reason}}, status=429, headers={"X-Beacon-Request-Id": request_id})

    reserved = settings.daily_call_limit_blocking
    try:
        body = await request.read()
        request_model = extract_model(body)
        is_stream = _is_stream_request(body)
        request_id = _request_id()
        ts = datetime.now(timezone.utc).isoformat()
        t0 = time.perf_counter()
        url = (settings.upstream_url or "") + endpoint
        headers = _forward_headers(request, settings.bearer_token or "")
        _emit("request.start", request_id=request_id, method=request.method, endpoint=endpoint, model=request_model, stream=is_stream)
        client = request.app[HTTP_CLIENT_KEY]
        if is_stream:
            return await _handle_stream(request, client, url, headers, body, ts, t0, request_id, request_model, settings)
        return await _handle_json(request, client, url, headers, body, ts, t0, request_id, request_model, settings)
    finally:
        if reserved:
            await request.app[BUDGET_GUARD_KEY].release()


async def _handle_json(
    request: web.Request,
    client: HttpClient,
    url: str,
    headers: dict[str, str],
    body: bytes,
    ts: str,
    t0: float,
    request_id: str,
    request_model: str | None = None,
    settings: Settings | None = None,
) -> web.Response:
    settings = settings or current_settings(request)
    timeout = httpx.Timeout(connect=10.0, read=settings.read_timeout, write=30.0, pool=10.0)
    try:
        response = await client.request(request.method, url, headers=headers, content=body, timeout=timeout)
    except httpx.HTTPError as exc:
        finished = datetime.now(timezone.utc).isoformat()
        duration_ms = int((time.perf_counter() - t0) * 1000)
        await _record_call(
            request,
            repository.CallRecord(
                ts=ts,
                endpoint=_upstream_rel_url(request),
                model=request_model,
                input_tok=0,
                output_tok=0,
                duration_ms=duration_ms,
                status=502,
                request_id=request_id,
                finished_at=finished,
                method=request.method,
                outcome="transport_error",
                error_type=exc.__class__.__name__,
                request_bytes=len(body),
            ),
        )
        _emit("request.error", request_id=request_id, method=request.method, endpoint=_upstream_rel_url(request), error=exc.__class__.__name__, duration_ms=duration_ms, stream=False)
        return web.Response(status=502, text="Upstream unavailable", headers={"X-Beacon-Request-Id": request_id})

    finished = datetime.now(timezone.utc).isoformat()
    duration_ms = int((time.perf_counter() - t0) * 1000)
    usage = extract_usage(response.content)
    model = usage.model or request_model
    cost = estimate_cost(usage, model, settings.model_pricing)
    await _record_call(
        request,
        repository.CallRecord(
            ts=ts,
            endpoint=_upstream_rel_url(request),
            model=model,
            input_tok=usage.input_tokens,
            cache_read_tok=usage.cache_read_tokens,
            cache_write_tok=usage.cache_write_tokens,
            output_tok=usage.output_tokens,
            duration_ms=duration_ms,
            status=response.status_code,
            request_id=request_id,
            finished_at=finished,
            method=request.method,
            outcome="completed",
            stream=False,
            request_bytes=len(body),
            response_bytes=len(response.content),
            estimated_cost=cost,
        ),
    )
    _emit("request.finish", request_id=request_id, method=request.method, endpoint=_upstream_rel_url(request), status=response.status_code, outcome="completed", duration_ms=duration_ms, input_tokens=usage.input_tokens, output_tokens=usage.output_tokens, model=model, stream=False)
    response_headers = _response_headers(response.headers)
    response_headers["X-Beacon-Request-Id"] = request_id
    return web.Response(status=response.status_code, headers=response_headers, body=response.content)


async def _handle_stream(
    request: web.Request,
    client: HttpClient,
    url: str,
    headers: dict[str, str],
    body: bytes,
    ts: str,
    t0: float,
    request_id: str,
    request_model: str | None = None,
    settings: Settings | None = None,
    debug: bool | None = None,
    debug_dir: Path | None = None,
) -> web.StreamResponse:
    settings = settings or current_settings(request)
    debug_enabled = settings.debug if debug is None else debug
    capture = DebugCapture(debug_enabled, debug_dir or settings.debug_dir, request_id, ts)
    tracker = _SSEUsageTracker()
    status = 502
    outcome = "transport_error"
    error_type: str | None = None
    response_bytes = 0
    stream_response: web.StreamResponse | None = None
    timeout = httpx.Timeout(connect=10.0, read=settings.read_timeout, write=30.0, pool=10.0)
    try:
        async with client.stream(request.method, url, headers=headers, content=body, timeout=timeout) as upstream:
            status = upstream.status_code
            stream_response = web.StreamResponse(status=status)
            for key, value in _response_headers(upstream.headers).items():
                stream_response.headers[key] = value
            stream_response.headers["X-Beacon-Request-Id"] = request_id
            stream_response.headers.setdefault("Content-Type", "text/event-stream")
            try:
                await stream_response.prepare(request)
            except (ClientConnectionResetError, ConnectionResetError):
                outcome = "client_disconnected"
                return stream_response
            outcome = "completed"
            try:
                async for chunk in upstream.aiter_bytes():
                    response_bytes += len(chunk)
                    tracker.feed(chunk)
                    capture.write(chunk)
                    try:
                        await stream_response.write(chunk)
                    except (ClientConnectionResetError, ConnectionResetError, asyncio.CancelledError):
                        outcome = "client_disconnected"
                        error_type = "ClientDisconnected"
                        break
            except httpx.HTTPError as exc:
                outcome = "upstream_interrupted"
                error_type = exc.__class__.__name__
                _emit("request.stream_error", request_id=request_id, endpoint=_upstream_rel_url(request), error=error_type)
            finally:
                tracker.finish()
                finished = datetime.now(timezone.utc).isoformat()
                duration_ms = int((time.perf_counter() - t0) * 1000)
                usage = tracker.usage()
                model = usage.model or request_model
                await _record_call(
                    request,
                    repository.CallRecord(
                        ts=ts,
                        endpoint=_upstream_rel_url(request),
                        model=model,
                        input_tok=usage.input_tokens,
                        cache_read_tok=usage.cache_read_tokens,
                        cache_write_tok=usage.cache_write_tokens,
                        output_tok=usage.output_tokens,
                        duration_ms=duration_ms,
                        status=status,
                        request_id=request_id,
                        finished_at=finished,
                        method=request.method,
                        outcome=outcome,
                        error_type=error_type,
                        stream=True,
                        request_bytes=len(body),
                        response_bytes=response_bytes,
                        estimated_cost=estimate_cost(usage, model, settings.model_pricing),
                    ),
                )
                _emit("request.finish", request_id=request_id, method=request.method, endpoint=_upstream_rel_url(request), status=status, outcome=outcome, duration_ms=duration_ms, input_tokens=usage.input_tokens, output_tokens=usage.output_tokens, model=model, stream=True)
            try:
                await stream_response.write_eof()
            except (ClientConnectionResetError, ConnectionResetError, asyncio.CancelledError):
                pass
            return stream_response
    except httpx.HTTPError as exc:
        finished = datetime.now(timezone.utc).isoformat()
        duration_ms = int((time.perf_counter() - t0) * 1000)
        await _record_call(
            request,
            repository.CallRecord(
                ts=ts,
                endpoint=_upstream_rel_url(request),
                model=request_model,
                input_tok=0,
                output_tok=0,
                duration_ms=duration_ms,
                status=502,
                request_id=request_id,
                finished_at=finished,
                method=request.method,
                outcome="transport_error",
                error_type=exc.__class__.__name__,
                stream=True,
                request_bytes=len(body),
            ),
        )
        return web.Response(status=502, text="Upstream unavailable", headers={"X-Beacon-Request-Id": request_id})
    finally:
        capture.close()
