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
from calendar import monthrange
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from aiohttp import ClientConnectionResetError, web
from dotenv import load_dotenv

from . import repository

load_dotenv()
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
    read_timeout: float = 600.0
    debug_dir: Path = Path.cwd() / "beacon-debug"
    counted_status_codes: tuple[int, ...] = tuple(range(200, 300))
    monthly_call_limit: int | None = None


_RUNTIME_CONFIG_KEYS = frozenset(
    {
        "upstream_url",
        "counted_status_codes",
        "monthly_call_limit",
        "read_timeout",
        "refresh_interval",
        "daily_call_limit",
        "daily_call_limit_blocking",
        "debug",
        "debug_dir",
    }
)


def _bool_env(name: str) -> bool:
    return os.getenv(name, "").lower() in {"1", "true", "yes", "on"}


def _parse_positive_float(raw: str, name: str, fallback: float) -> float:
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return fallback
    return value if value > 0 else fallback


def _parse_limit(raw: str | None, fallback: int | None) -> int | None:
    if raw is None or not raw.strip():
        return fallback
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return fallback
    return value if value >= 0 else fallback


def _parse_bool(raw: str | None, fallback: bool) -> bool:
    if raw is None:
        return fallback
    normalized = raw.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    return fallback


def _parse_status_codes(raw: str | None, fallback: tuple[int, ...]) -> tuple[int, ...]:
    if raw is None or not raw.strip():
        return fallback
    try:
        values = json.loads(raw)
    except (TypeError, ValueError):
        return fallback
    if not isinstance(values, list) or not values:
        return fallback
    try:
        codes = tuple(sorted({int(value) for value in values}))
    except (TypeError, ValueError):
        return fallback
    if any(code < 100 or code > 599 for code in codes):
        return fallback
    return codes


def _parse_status_codes_input(value) -> tuple[int, ...]:
    if isinstance(value, str):
        raw_values = [part.strip() for part in value.split(",") if part.strip()]
    elif isinstance(value, list):
        raw_values = value
    else:
        raise ValueError("counted_status_codes must be a comma-separated list")
    if not raw_values:
        raise ValueError("counted_status_codes must include at least one status")
    try:
        codes = tuple(sorted({int(item) for item in raw_values}))
    except (TypeError, ValueError) as exc:
        raise ValueError("counted_status_codes must contain integers") from exc
    if any(code < 100 or code > 599 for code in codes):
        raise ValueError("counted_status_codes must be between 100 and 599")
    return codes


def _valid_upstream_url(value: str) -> bool:
    parsed = urlsplit(value)
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def _apply_runtime_overrides(settings: Settings, overrides: dict[str, str]) -> Settings:
    upstream = overrides.get("upstream_url", settings.upstream_url)
    if not _valid_upstream_url(upstream or ""):
        upstream = settings.upstream_url
    return replace(
        settings,
        upstream_url=upstream,
        read_timeout=_parse_positive_float(
            overrides.get("read_timeout"), "BEACON_READ_TIMEOUT", settings.read_timeout
        ),
        refresh_interval=_parse_positive_float(
            overrides.get("refresh_interval"),
            "BEACON_UI_REFRESH_INTERVAL",
            settings.refresh_interval,
        ),
        daily_call_limit=_parse_limit(
            overrides.get("daily_call_limit"), settings.daily_call_limit
        ),
        daily_call_limit_blocking=_parse_bool(
            overrides.get("daily_call_limit_blocking"), settings.daily_call_limit_blocking
        ),
        debug=_parse_bool(overrides.get("debug"), settings.debug),
        debug_dir=Path(overrides.get("debug_dir", str(settings.debug_dir))).expanduser(),
        counted_status_codes=_parse_status_codes(
            overrides.get("counted_status_codes"), settings.counted_status_codes
        ),
        monthly_call_limit=_parse_limit(
            overrides.get("monthly_call_limit"), settings.monthly_call_limit
        ),
    )


def _environment_runtime_settings(settings: Settings) -> Settings:
    """Build the non-secret runtime defaults without revalidating startup secrets."""
    return replace(
        settings,
        upstream_url=os.getenv("BEACON_UPSTREAM_URL", settings.upstream_url),
        read_timeout=_parse_positive_float(
            os.getenv("BEACON_READ_TIMEOUT", "600"), "BEACON_READ_TIMEOUT", 600
        ),
        refresh_interval=_parse_positive_float(
            os.getenv("BEACON_UI_REFRESH_INTERVAL", "1.0"),
            "BEACON_UI_REFRESH_INTERVAL",
            1.0,
        ),
        daily_call_limit=_parse_limit(os.getenv("BEACON_DAILY_CALL_LIMIT"), None),
        daily_call_limit_blocking=_bool_env("BEACON_DAILY_CALL_LIMIT_BLOCKING"),
        debug=_bool_env("BEACON_DEBUG"),
        debug_dir=Path(
            os.getenv("BEACON_DEBUG_DIR", Path.cwd() / "beacon-debug")
        ).expanduser(),
        counted_status_codes=tuple(range(200, 300)),
        monthly_call_limit=_parse_limit(os.getenv("BEACON_MONTHLY_CALL_LIMIT"), None),
    )


def _serialize_runtime_override(key: str, value) -> str | None:
    if value is None:
        return None
    if key == "upstream_url":
        upstream = str(value).strip().rstrip("/")
        if not _valid_upstream_url(upstream):
            raise ValueError("upstream_url must be a valid HTTP or HTTPS URL")
        return upstream
    if key == "counted_status_codes":
        return json.dumps(list(_parse_status_codes_input(value)))
    if key == "monthly_call_limit":
        parsed = _parse_limit(str(value), None)
        if parsed is None:
            raise ValueError("monthly_call_limit must be a non-negative integer")
        return str(parsed)
    if key in {"read_timeout", "refresh_interval"}:
        parsed = _parse_positive_float(str(value), key, 0)
        if parsed <= 0:
            raise ValueError(f"{key} must be greater than zero")
        return str(int(parsed)) if parsed.is_integer() else str(parsed)
    if key == "daily_call_limit":
        parsed = _parse_limit(str(value), None)
        if parsed is None:
            raise ValueError("daily_call_limit must be a non-negative integer")
        return str(parsed)
    if key in {"daily_call_limit_blocking", "debug"}:
        if not isinstance(value, bool):
            raise ValueError(f"{key} must be boolean")
        return "true" if value else "false"
    if key == "debug_dir":
        path = str(value).strip()
        if not path:
            raise ValueError("debug_dir must not be empty")
        return path
    raise ValueError(f"Unsupported configuration key: {key}")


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
    repository.init()
    overrides = repository.get_config_overrides()
    env_upstream = os.getenv("BEACON_UPSTREAM_URL", "").strip().rstrip("/")
    upstream = overrides.get("upstream_url", env_upstream).strip().rstrip("/")
    if not _valid_upstream_url(upstream):
        upstream = env_upstream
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
    read_timeout = _parse_positive_float(
        os.getenv("BEACON_READ_TIMEOUT", "600"), "BEACON_READ_TIMEOUT", 600
    )
    refresh_interval = _parse_positive_float(
        os.getenv("BEACON_UI_REFRESH_INTERVAL", "1.0"),
        "BEACON_UI_REFRESH_INTERVAL",
        1.0,
    )
    settings = Settings(
        upstream_url=upstream,
        bearer_token=token,
        host=os.getenv("BEACON_HOST", "127.0.0.1").strip() or "127.0.0.1",
        port=_read_port(),
        debug=_bool_env("BEACON_DEBUG"),
        no_ui=no_ui,
        daily_call_limit=daily_limit,
        daily_call_limit_blocking=_bool_env("BEACON_DAILY_CALL_LIMIT_BLOCKING"),
        refresh_interval=refresh_interval,
        read_timeout=read_timeout,
        debug_dir=Path(os.getenv("BEACON_DEBUG_DIR", Path.cwd() / "beacon-debug")).expanduser(),
        counted_status_codes=tuple(range(200, 300)),
        monthly_call_limit=_parse_limit(os.getenv("BEACON_MONTHLY_CALL_LIMIT"), None),
    )
    return _apply_runtime_overrides(settings, overrides)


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


def _recorded_stream_status(status: int, completed: bool) -> int:
    """Use a non-success status for streams that never finish upstream."""
    return status if completed else 499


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


def _dump_debug(ts: str, chunks: list[bytes], debug_dir: Path) -> None:
    debug_dir.mkdir(exist_ok=True)
    safe_ts = ts.replace(":", "-").replace("+", "")
    path = debug_dir / f"stream_{safe_ts}.txt"
    with path.open("w") as f:
        for chunk in chunks:
            f.write(chunk.decode(errors="replace"))
    _json_log("debug.dump", path=str(path))


def _emit(event: str, **fields) -> None:
    """Emit structured events without ever including configuration secrets."""
    _json_log(event, **fields)


_WEB_DIR = Path(__file__).with_name("web")


def _current_settings(request: web.Request) -> Settings:
    return request.app["settings_ref"]["value"]


def _status_rule_label(status_codes: tuple[int, ...], custom: bool) -> str:
    if not custom:
        return "Default: HTTP 2xx"
    return "Explicit: " + ", ".join(str(code) for code in status_codes)


def _is_custom_status_rule(settings: Settings, overrides: dict[str, str]) -> bool:
    return (
        "counted_status_codes" in overrides
        or settings.counted_status_codes != tuple(range(200, 300))
    )


def _monthly_budget(
    *,
    today: date,
    used: int,
    daily_limit: int | None,
    monthly_limit: int | None,
    include_suggestion: bool = False,
) -> dict[str, int | str | None]:
    days_in_month = monthrange(today.year, today.month)[1]
    days_remaining = max(days_in_month - today.day, 0)
    daily_limit_valid = daily_limit is None or daily_limit >= 0
    monthly_limit_valid = monthly_limit is None or monthly_limit >= 0
    remaining = (
        max(monthly_limit - used, 0)
        if monthly_limit is not None and monthly_limit_valid
        else None
    )
    if not daily_limit_valid:
        daily_limit_validation = "invalid"
    elif daily_limit is None:
        daily_limit_validation = "not_configured"
    else:
        daily_limit_validation = "valid"
    if monthly_limit is None or not monthly_limit_valid or daily_limit is None:
        monthly_budget_consistency = "not_configured"
    elif daily_limit * days_in_month <= monthly_limit:
        monthly_budget_consistency = "consistent"
    else:
        monthly_budget_consistency = "exceeds_monthly_budget"
    if monthly_limit is None:
        monthly_usage_status = "not_configured"
    elif not monthly_limit_valid:
        monthly_usage_status = "invalid"
    elif used > monthly_limit:
        monthly_usage_status = "exceeded"
    elif used == monthly_limit:
        monthly_usage_status = "at_limit"
    else:
        monthly_usage_status = "within_budget"
    result: dict[str, int | str | None] = {
        "limit": monthly_limit,
        "used": used,
        "remaining": remaining,
        "days_in_month": days_in_month,
        "days_elapsed": today.day,
        "days_remaining": days_remaining,
        "daily_limit": daily_limit,
        "daily_limit_valid": daily_limit_valid,
        "daily_limit_validation": daily_limit_validation,
        "monthly_budget_consistency": monthly_budget_consistency,
        "monthly_usage_status": monthly_usage_status,
        # Backward-compatible alias; new clients should use the explicit field.
        "daily_limit_status": monthly_budget_consistency,
    }
    if monthly_usage_status == "exceeded":
        result["warning"] = "Monthly budget exceeded by current usage."
    if include_suggestion and monthly_limit is not None and monthly_limit_valid:
        suggested = monthly_limit // days_in_month
        result["suggested_daily_limit"] = suggested
        result["suggestion_explanation"] = (
            "Calculated from the full monthly budget and calendar days. "
            "Zero is valid when the monthly budget is lower than the days in the month."
            if suggested == 0
            else "Calculated from the full monthly budget and calendar days."
        )
    return result


def _stats_json(row) -> dict[str, int | float]:
    return {
        "total": row["total"] or 0,
        "successful": row["successful"] or 0,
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
    settings = _current_settings(request)
    all_stats = repository.query_stats_alltime(settings.counted_status_codes)
    today_stats = repository.query_stats_today(today, settings.counted_status_codes)
    month_stats = repository.query_stats_month(month, settings.counted_status_codes)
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

    usage_start = (datetime.now(timezone.utc).date() - timedelta(days=6)).isoformat()
    return web.json_response({
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "stats": {
            "all_time": _stats_json(all_stats),
            "today": _stats_json(today_stats),
            "month": _stats_json(month_stats),
        },
        "daily_limit": {
            "used": repository.query_billable_count_today(today, settings.counted_status_codes),
            "limit": settings.daily_call_limit,
        },
        "counted_status_rule": _status_rule_label(
            settings.counted_status_codes,
            _is_custom_status_rule(settings, repository.get_config_overrides()),
        ),
        "monthly_budget": _monthly_budget(
            today=datetime.now(timezone.utc).date(),
            used=month_stats["successful"] or 0,
            daily_limit=settings.daily_call_limit,
            monthly_limit=settings.monthly_call_limit,
        ),
        "refresh_interval": settings.refresh_interval,
        "usage": [
            {
                "day": row["day"],
                "successful": row["successful"] or 0,
                "input_tokens": row["total_in"] or 0,
                "output_tokens": row["total_out"] or 0,
            }
            for row in repository.query_usage_by_day(usage_start, settings.counted_status_codes)
        ],
        "calls": [_call_json(call) for call in calls],
    })


def _runtime_config_json(
    settings: Settings,
    overrides: dict[str, str],
) -> dict[str, object]:
    custom_status_codes = _is_custom_status_rule(settings, overrides)
    return {
        "upstream_url": settings.upstream_url,
        "read_timeout": settings.read_timeout,
        "refresh_interval": settings.refresh_interval,
        "daily_call_limit": settings.daily_call_limit,
        "daily_call_limit_blocking": settings.daily_call_limit_blocking,
        "debug": settings.debug,
        "debug_dir": str(settings.debug_dir),
        "counted_status_codes": list(settings.counted_status_codes) if custom_status_codes else None,
        "counted_status_codes_custom": custom_status_codes,
        "counted_status_rule": _status_rule_label(settings.counted_status_codes, custom_status_codes),
        "monthly_call_limit": settings.monthly_call_limit,
    }


async def _dashboard_config(request: web.Request) -> web.Response:
    settings = _current_settings(request)
    overrides = repository.get_config_overrides()
    return web.json_response({
        "settings": _runtime_config_json(settings, overrides),
        "overrides": overrides,
        "monthly_budget": _monthly_budget(
            today=datetime.now(timezone.utc).date(),
            used=repository.query_stats_month(
                datetime.now(timezone.utc).strftime("%Y-%m"), settings.counted_status_codes
            )["successful"] or 0,
            daily_limit=settings.daily_call_limit,
            monthly_limit=settings.monthly_call_limit,
            include_suggestion=request.query.get("suggest") in {"1", "true", "yes"},
        ),
        "history": repository.get_config_history(),
    })


async def _dashboard_config_update(request: web.Request) -> web.Response:
    try:
        payload = await request.json()
    except (json.JSONDecodeError, ValueError):
        return web.json_response({"error": "Configuration must be a JSON object."}, status=400)
    if not isinstance(payload, dict):
        return web.json_response({"error": "Configuration must be a JSON object."}, status=400)

    try:
        updates = {}
        for key, value in payload.items():
            if key not in _RUNTIME_CONFIG_KEYS:
                raise ValueError(f"Unsupported configuration key: {key}")
            updates[key] = _serialize_runtime_override(key, value)
    except ValueError as exc:
        return web.json_response({"error": str(exc)}, status=400)

    repository.update_config_overrides(updates)
    current = _environment_runtime_settings(_current_settings(request))
    request.app["settings_ref"]["value"] = _apply_runtime_overrides(
        current, repository.get_config_overrides()
    )
    return await _dashboard_config(request)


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
    settings = _current_settings(request)

    # Browser discovery requests such as /favicon.ico and /robots.txt must not consume upstream quota or become dashboard calls.
    if not _is_beacon_path(request.path):
        return web.Response(status=404, text="Not found")

    if settings.daily_call_limit is not None and settings.daily_call_limit_blocking:
        today = datetime.now(timezone.utc).date().isoformat()
        if repository.query_billable_count_today(today, settings.counted_status_codes) >= settings.daily_call_limit:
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
    timeout = httpx.Timeout(connect=10.0, read=settings.read_timeout, write=30.0, pool=10.0)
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
                debug_dir=settings.debug_dir,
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
    debug_dir: Path,
) -> web.StreamResponse:
    tracker = _SSEUsageTracker()
    chunks: list[bytes] = []
    status = 502
    stream_complete = False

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
            except httpx.HTTPError as exc:
                _emit(
                    "request.stream_error",
                    request_id=request_id,
                    method=request.method,
                    endpoint=_upstream_rel_url(request),
                    error=exc.__class__.__name__,
                    stream=True,
                )
            else:
                stream_complete = True
            finally:
                tracker.finish()
                duration_ms = int((time.perf_counter() - t0) * 1000)
                recorded_status = _recorded_stream_status(status, stream_complete)
                repository.insert_call(
                    ts,
                    _upstream_rel_url(request),
                    tracker.model,
                    tracker.input_tok,
                    tracker.output_tok,
                    duration_ms,
                    recorded_status,
                )
                _emit(
                    "request.finish",
                    request_id=request_id,
                    method=request.method,
                    endpoint=_upstream_rel_url(request),
                    status=status,
                    completed=stream_complete,
                    duration_ms=duration_ms,
                    input_tokens=tracker.input_tok,
                    output_tokens=tracker.output_tok,
                    model=tracker.model,
                    stream=True,
                )
                if debug:
                    _dump_debug(ts, chunks, debug_dir)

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
    app["settings_ref"] = {"value": settings}
    app.on_response_prepare.append(_security_headers)
    if not settings.no_ui:
        app.router.add_get("/", _dashboard_page)
        app.router.add_get("/dashboard", _dashboard_page)
        app.router.add_get("/dashboard/api", _dashboard_data)
        app.router.add_get("/dashboard/api/config", _dashboard_config)
        app.router.add_put("/dashboard/api/config", _dashboard_config_update)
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
