"""Dashboard API, diagnostics, settings and data-management routes."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import tempfile
from calendar import monthrange
from collections import defaultdict
from datetime import date, datetime, time as dt_time, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping
from zoneinfo import ZoneInfo

from aiohttp import BodyPartReader, ClientConnectionResetError, web

from . import repository
from .budget import monthly_budget
from .context import DATA_LOCK_KEY, EVENTS_KEY, SETTINGS_REF_KEY, current_settings
from .events import EventBus
from .periods import period_bounds, range_bounds
from .settings import (
    Settings,
    _DEFAULT_STATUS_CODES,
    _LOOPBACK_HOSTS,
    _RUNTIME_CONFIG_KEYS,
    _apply_runtime_overrides,
    _environment_runtime_settings,
    _inbound_auth_required,
    _serialize_runtime_override,
)

_WEB_DIR = Path(__file__).with_name("web")

def _status_rule_label(status_codes: tuple[int, ...], custom: bool) -> str:
    return "Explicit: " + ", ".join(map(str, status_codes)) if custom else "Default: HTTP 2xx"


def _is_custom_status_rule(settings: Settings, overrides: dict[str, str]) -> bool:
    return "counted_status_codes" in overrides or settings.counted_status_codes != _DEFAULT_STATUS_CODES



def _stats_json(row: Any) -> dict[str, int | float]:
    return {
        "total": int(row["total"] or 0),
        "successful": int(row["successful"] or 0),
        "counted": int(row["counted"] or 0) if "counted" in row.keys() else int(row["successful"] or 0),
        "input_tokens": int(row["total_in"] or 0),
        "cache_read_tokens": int(row["cache_read"] or 0) if "cache_read" in row.keys() else 0,
        "cache_write_tokens": int(row["cache_write"] or 0) if "cache_write" in row.keys() else 0,
        "output_tokens": int(row["total_out"] or 0),
        "average_ms": round(float(row["avg_ms"] or 0), 1),
        "errors": int(row["errors"] or 0),
        "estimated_cost": round(float(row["estimated_cost"] or 0), 6) if "estimated_cost" in row.keys() else 0.0,
    }


def _call_json(row: Any) -> dict[str, Any]:
    keys = set(row.keys()) if hasattr(row, "keys") else set(row)
    value = lambda key, default=None: row[key] if key in keys else default
    return {
        "id": value("id"),
        "request_id": value("request_id"),
        "timestamp": value("ts"),
        "finished_at": value("finished_at"),
        "method": value("method", "POST"),
        "endpoint": value("endpoint"),
        "provider": value("provider"),
        "model": value("model"),
        "input_tokens": int(value("input_tok", 0) or 0),
        "cache_read_tokens": int(value("cache_read_tok", 0) or 0),
        "cache_write_tokens": int(value("cache_write_tok", 0) or 0),
        "output_tokens": int(value("output_tok", 0) or 0),
        "duration_ms": int(value("duration_ms", 0) or 0),
        "status": int(value("status", 0) or 0),
        "outcome": value("outcome", "completed"),
        "error_type": value("error_type"),
        "stream": bool(value("stream", 0)),
        "request_bytes": int(value("request_bytes", 0) or 0),
        "response_bytes": int(value("response_bytes", 0) or 0),
        "estimated_cost": round(float(value("estimated_cost", 0) or 0), 6),
    }


def _percentile(values: list[int], percentile: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    index = max(0, min(round((len(ordered) - 1) * percentile), len(ordered) - 1))
    return int(ordered[index])



def _timeline_bucket_spec(
    rows: list[sqlite3.Row],
    range_name: str,
    now: datetime,
    tz: ZoneInfo,
) -> tuple[list[datetime], Callable[[datetime], str], Callable[[datetime], str]]:
    if range_name == "1h":
        step = timedelta(minutes=5)
        anchor = now.replace(second=0, microsecond=0, minute=(now.minute // 5) * 5)
        starts = [anchor - step * offset for offset in range(11, -1, -1)]
        key_for = lambda value: value.replace(second=0, microsecond=0, minute=(value.minute // 5) * 5).isoformat()
        label_for = lambda value: value.strftime("%H:%M")
    elif range_name == "24h":
        step = timedelta(hours=1)
        anchor = now.replace(minute=0, second=0, microsecond=0)
        starts = [anchor - step * offset for offset in range(23, -1, -1)]
        key_for = lambda value: value.replace(minute=0, second=0, microsecond=0).isoformat()
        label_for = lambda value: value.strftime("%H:%M")
    elif range_name in {"7d", "30d"}:
        count = 7 if range_name == "7d" else 30
        starts = [datetime.combine(now.date() - timedelta(days=offset), dt_time.min, tzinfo=tz) for offset in range(count - 1, -1, -1)]
        key_for = lambda value: value.date().isoformat()
        label_for = lambda value: value.strftime("%b %d")
    else:
        # "All" intentionally aggregates by local calendar month instead of
        # returning an unbounded point for every historical request.
        month_keys = sorted({datetime.fromisoformat(row["ts"]).astimezone(tz).strftime("%Y-%m") for row in rows})
        starts = [datetime.strptime(key + "-01", "%Y-%m-%d").replace(tzinfo=tz) for key in month_keys]
        key_for = lambda value: value.strftime("%Y-%m")
        label_for = lambda value: value.strftime("%b %Y")
    return starts, key_for, label_for


def _timeline_series(rows: list[sqlite3.Row], range_name: str, timezone_name: str) -> list[dict[str, Any]]:
    """Build presentation buckets in the configured reporting timezone."""
    tz = ZoneInfo(timezone_name)
    starts, key_for, label_for = _timeline_bucket_spec(rows, range_name, datetime.now(tz), tz)

    buckets: dict[str, dict[str, Any]] = {
        key_for(start): {"label": label_for(start), "calls": 0, "tokens": 0, "errors": 0, "cost": 0.0, "latency_total": 0, "latency_count": 0}
        for start in starts
    }
    for row in rows:
        local = datetime.fromisoformat(row["ts"]).astimezone(tz)
        key = key_for(local)
        if key not in buckets:
            continue
        _update_timeline_bucket(buckets[key], row)
    return [_finalize_timeline_bucket(bucket) for bucket in buckets.values()]


def _update_timeline_bucket(bucket: dict[str, Any], row: sqlite3.Row) -> None:
    bucket["calls"] += 1
    bucket["tokens"] += int(row["input_tok"] or 0) + int(row["cache_read_tok"] or 0) + int(row["cache_write_tok"] or 0) + int(row["output_tok"] or 0)
    bucket["errors"] += 1 if int(row["status"] or 0) >= 400 or row["outcome"] != "completed" else 0
    bucket["cost"] += float(row["estimated_cost"] or 0)
    bucket["latency_total"] += int(row["duration_ms"] or 0)
    bucket["latency_count"] += 1


def _finalize_timeline_bucket(bucket: dict[str, Any]) -> dict[str, Any]:
    latency_total = bucket.pop("latency_total")
    latency_count = bucket.pop("latency_count")
    latency = round(latency_total / max(latency_count, 1)) if bucket["calls"] else 0
    return {**bucket, "latency": latency}


def _health_json(row: Any | None) -> dict[str, Any]:
    if row is None:
        return {"state": "unknown", "label": "No traffic yet", "last_seen": None}
    status = int(row["status"] or 0)
    outcome = row["outcome"] or "completed"
    if outcome in {"transport_error", "upstream_interrupted"} or status >= 500:
        state = "unavailable"
    elif outcome != "completed" or status >= 400:
        state = "degraded"
    else:
        state = "healthy"
    return {
        "state": state,
        "label": state.replace("_", " ").title(),
        "last_seen": row["finished_at"] or row["ts"],
        "status": status,
        "outcome": outcome,
        "duration_ms": int(row["duration_ms"] or 0),
    }


def _budget_projection(used: int, today: date, limit: int | None) -> dict[str, Any]:
    days = monthrange(today.year, today.month)[1]
    projected = round((used / max(today.day, 1)) * days)
    percentage = round((used / limit) * 100, 1) if limit and limit > 0 else None
    exhaustion_day = None
    if limit and used > 0:
        daily_rate = used / max(today.day, 1)
        days_to_limit = max(int((limit - used) / daily_rate), 0) if daily_rate else 0
        exhaustion_day = (today + timedelta(days=days_to_limit)).isoformat() if projected >= limit else None
    return {"projected": projected, "percentage": percentage, "exhaustion_day": exhaustion_day}


def _alerts(stats: dict[str, Any], monthly_budget: Mapping[str, Any], latency: dict[str, int], settings: Settings) -> list[dict[str, str]]:
    alerts: list[dict[str, str]] = []
    percentage = _budget_projection(monthly_budget["used"], datetime.now(ZoneInfo(settings.reporting_timezone)).date(), monthly_budget["limit"])["percentage"]
    if percentage is not None and percentage >= settings.alert_budget_threshold:
        alerts.append({"severity": "warning" if percentage < 100 else "critical", "type": "budget", "message": f"Monthly call budget is {percentage:.0f}% used."})
    if stats["total"]:
        error_rate = stats["errors"] / stats["total"] * 100
        if error_rate >= settings.alert_error_rate_threshold:
            alerts.append({"severity": "warning", "type": "error_rate", "message": f"Error rate is {error_rate:.1f}%."})
    if latency["p95"] >= settings.alert_p95_ms > 0:
        alerts.append({"severity": "warning", "type": "latency", "message": f"p95 latency is {latency['p95']} ms."})
    return alerts


async def _dashboard_page(_request: web.Request) -> web.StreamResponse:  # NOSONAR - aiohttp handlers must be async
    return web.FileResponse(_WEB_DIR / "index.html")


async def _dashboard_data(request: web.Request) -> web.Response:
    settings = current_settings(request)
    range_name = request.query.get("range", "7d")
    date_from, date_to = range_bounds(range_name)
    day_start, day_end, month_start, month_end, today_local = period_bounds(settings.reporting_timezone)
    q = request.query.get("q", "").strip() or None
    outcome = request.query.get("outcome") or None
    method = request.query.get("method") or None
    status = int(request.query["status"]) if request.query.get("status", "").isdigit() else None
    stream_value = request.query.get("stream")
    stream = None if stream_value not in {"true", "false"} else stream_value == "true"

    all_stats_task = asyncio.create_task(asyncio.to_thread(repository.query_stats_alltime, settings.counted_status_codes))
    today_stats_task = asyncio.create_task(asyncio.to_thread(repository.query_stats_range, day_start, day_end, settings.counted_status_codes))
    month_stats_task = asyncio.create_task(asyncio.to_thread(repository.query_stats_range, month_start, month_end, settings.counted_status_codes))
    calls_task = asyncio.create_task(asyncio.to_thread(repository.query_calls, date_from, date_to, None, None, status, q=q, outcome=outcome, method=method, stream=stream, limit=50))
    breakdowns_task = asyncio.create_task(asyncio.to_thread(repository.query_breakdowns, date_from, date_to))
    latencies_task = asyncio.create_task(asyncio.to_thread(repository.query_latency_values, date_from, date_to))
    recent_health_task = asyncio.create_task(asyncio.to_thread(repository.query_recent_health))
    usage_rows_task = asyncio.create_task(asyncio.to_thread(repository.query_usage_rows, date_from or "0001-01-01T00:00:00+00:00", date_to))
    await asyncio.gather(all_stats_task, today_stats_task, month_stats_task, calls_task)
    await asyncio.gather(breakdowns_task, latencies_task, recent_health_task, usage_rows_task)
    all_stats, today_stats, month_stats, calls = all_stats_task.result(), today_stats_task.result(), month_stats_task.result(), calls_task.result()
    breakdowns, latencies = breakdowns_task.result(), latencies_task.result()
    recent_health, usage_rows = recent_health_task.result(), usage_rows_task.result()
    daily_used = await asyncio.to_thread(repository.query_billable_count_between, day_start, day_end, settings.counted_status_codes)
    monthly_used = await asyncio.to_thread(repository.query_billable_count_between, month_start, month_end, settings.counted_status_codes)
    daily_tokens = await asyncio.to_thread(repository.query_token_count_between, day_start, day_end)
    monthly_tokens = await asyncio.to_thread(repository.query_token_count_between, month_start, month_end)
    lat = {"p50": _percentile(latencies, 0.50), "p95": _percentile(latencies, 0.95), "p99": _percentile(latencies, 0.99)}
    monthly_budget_data = monthly_budget(today=today_local, used=monthly_used, daily_limit=settings.daily_call_limit, monthly_limit=settings.monthly_call_limit)
    range_stats = _stats_json(await asyncio.to_thread(repository.query_stats_range, date_from, date_to, settings.counted_status_codes))
    payload = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "refresh_interval": settings.refresh_interval,
        "reporting_timezone": settings.reporting_timezone,
        "range": range_name,
        "stats": {"all_time": _stats_json(all_stats), "today": _stats_json(today_stats), "month": _stats_json(month_stats), "range": range_stats},
        "daily_limit": {"used": daily_used, "limit": settings.daily_call_limit},
        "token_budgets": {"daily": {"used": daily_tokens, "limit": settings.daily_token_limit}, "monthly": {"used": monthly_tokens, "limit": settings.monthly_token_limit}},
        "monthly_budget": monthly_budget_data | {"projection": _budget_projection(monthly_used, today_local, settings.monthly_call_limit)},
        "cost_budget": {"used": _stats_json(month_stats)["estimated_cost"], "limit": settings.monthly_cost_limit},
        "counted_status_rule": _status_rule_label(settings.counted_status_codes, _is_custom_status_rule(settings, repository.get_config_overrides())),
        "latency": lat,
        "health": {"beacon": "connected", "database": "healthy" if repository.ping() else "unavailable", "upstream": _health_json(recent_health)},
        "breakdowns": breakdowns,
        "usage": _timeline_series(usage_rows, range_name, settings.reporting_timezone),
        "calls": [_call_json(row) for row in calls],
        "next_cursor": calls[-1]["id"] if len(calls) == 50 else None,
        "alerts": _alerts(range_stats, monthly_budget_data, lat, settings),
    }
    return web.json_response(payload)


async def _dashboard_calls(request: web.Request) -> web.Response:
    date_from, date_to = range_bounds(request.query.get("range", "7d"))
    cursor = int(request.query["cursor"]) if request.query.get("cursor", "").isdigit() else None
    status = int(request.query["status"]) if request.query.get("status", "").isdigit() else None
    stream_value = request.query.get("stream")
    stream = None if stream_value not in {"true", "false"} else stream_value == "true"
    rows = await asyncio.to_thread(
        repository.query_calls,
        date_from,
        date_to,
        request.query.get("endpoint") or None,
        request.query.get("model") or None,
        status,
        q=request.query.get("q") or None,
        outcome=request.query.get("outcome") or None,
        method=request.query.get("method") or None,
        stream=stream,
        cursor=cursor,
        limit=50,
    )
    return web.json_response({"calls": [_call_json(row) for row in rows], "next_cursor": rows[-1]["id"] if len(rows) == 50 else None})


async def _dashboard_call_detail(request: web.Request) -> web.Response:
    row = await asyncio.to_thread(repository.query_call, request.match_info["request_id"])
    if row is None:
        raise web.HTTPNotFound(text="Unknown request")
    return web.json_response(_call_json(row))


def _runtime_config_json(settings: Settings, overrides: dict[str, str]) -> dict[str, Any]:
    return {
        "upstream_url": settings.upstream_url,
        "read_timeout": settings.read_timeout,
        "refresh_interval": settings.refresh_interval,
        "daily_call_limit": settings.daily_call_limit,
        "monthly_call_limit": settings.monthly_call_limit,
        "daily_token_limit": settings.daily_token_limit,
        "monthly_token_limit": settings.monthly_token_limit,
        "monthly_cost_limit": settings.monthly_cost_limit,
        "daily_call_limit_blocking": settings.daily_call_limit_blocking,
        "debug": settings.debug,
        "debug_dir": str(settings.debug_dir),
        "counted_status_codes": list(settings.counted_status_codes),
        "counted_status_codes_custom": _is_custom_status_rule(settings, overrides),
        "counted_status_rule": _status_rule_label(settings.counted_status_codes, _is_custom_status_rule(settings, overrides)),
        "reporting_timezone": settings.reporting_timezone,
        "retention_days": settings.retention_days,
        "model_pricing": settings.model_pricing,
        "alert_budget_threshold": settings.alert_budget_threshold,
        "alert_error_rate_threshold": settings.alert_error_rate_threshold,
        "alert_p95_ms": settings.alert_p95_ms,
        "remote_access": settings.host not in _LOOPBACK_HOSTS,
        "inbound_authentication": _inbound_auth_required(settings),
        "upstream_allowlist": list(settings.upstream_allowlist),
    }


async def _dashboard_config(request: web.Request) -> web.Response:
    settings = current_settings(request)
    overrides = await asyncio.to_thread(repository.get_config_overrides)
    _, _, month_start, month_end, today_local = period_bounds(settings.reporting_timezone)
    used = await asyncio.to_thread(repository.query_billable_count_between, month_start, month_end, settings.counted_status_codes)
    budget = monthly_budget(today=today_local, used=used, daily_limit=settings.daily_call_limit, monthly_limit=settings.monthly_call_limit, include_suggestion=request.query.get("suggest") in {"1", "true", "yes"})
    return web.json_response({
        "settings": _runtime_config_json(settings, overrides),
        "monthly_budget": budget,
        "history": await asyncio.to_thread(repository.get_config_history, 25),
        "data": {"database_size": await asyncio.to_thread(repository.database_size)},
    })


async def _dashboard_config_update(request: web.Request) -> web.Response:
    current = current_settings(request)
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "Invalid JSON body"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"error": "Configuration body must be an object"}, status=400)
    unknown = set(body) - _RUNTIME_CONFIG_KEYS - {"confirm_debug_capture"}
    if unknown:
        return web.json_response({"error": f"Unsupported configuration key: {min(unknown)}"}, status=400)
    if body.get("debug") is True and not current.debug and body.get("confirm_debug_capture") is not True:
        return web.json_response({"error": "Enabling debug capture requires explicit confirmation"}, status=409)
    try:
        serialized = {key: _serialize_runtime_override(key, value) for key, value in body.items() if key in _RUNTIME_CONFIG_KEYS}
    except ValueError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    async with request.app[DATA_LOCK_KEY]:
        await asyncio.to_thread(repository.update_config_overrides, serialized)
    env_defaults = _environment_runtime_settings(current)
    settings = _apply_runtime_overrides(env_defaults, await asyncio.to_thread(repository.get_config_overrides))
    request.app[SETTINGS_REF_KEY]["value"] = settings
    request.app[EVENTS_KEY].publish({"type": "config.updated", "at": datetime.now(timezone.utc).isoformat()})
    return await _dashboard_config(request)


async def _dashboard_config_restore(request: web.Request) -> web.Response:
    try:
        history_id = int(request.match_info["history_id"])
        async with request.app[DATA_LOCK_KEY]:
            await asyncio.to_thread(repository.restore_config_history, history_id)
    except (ValueError, KeyError):
        return web.json_response({"error": "Unknown configuration history entry"}, status=404)
    current = current_settings(request)
    settings = _apply_runtime_overrides(_environment_runtime_settings(current), await asyncio.to_thread(repository.get_config_overrides))
    request.app[SETTINGS_REF_KEY]["value"] = settings
    request.app[EVENTS_KEY].publish({"type": "config.updated", "at": datetime.now(timezone.utc).isoformat()})
    return await _dashboard_config(request)


async def _dashboard_events(request: web.Request) -> web.StreamResponse:
    response = web.StreamResponse(status=200, headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache", "Connection": "keep-alive"})
    await response.prepare(request)
    bus: EventBus = request.app[EVENTS_KEY]
    try:
        async with bus.subscribe() as queue:
            await response.write(b": beacon connected\n\n")
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=20)
                    payload = json.dumps(event, separators=(",", ":")).encode()
                    await response.write(b"event: update\ndata: " + payload + b"\n\n")
                except asyncio.TimeoutError:
                    await response.write(b": keepalive\n\n")
    except (ConnectionResetError, ClientConnectionResetError, asyncio.CancelledError):
        pass
    return response


async def _healthz(_request: web.Request) -> web.Response:  # NOSONAR - aiohttp handlers must be async
    return web.json_response({"status": "ok"})


async def _readyz(_request: web.Request) -> web.Response:
    ready = await asyncio.to_thread(repository.ping)
    return web.json_response({"status": "ready" if ready else "not_ready"}, status=200 if ready else 503)


async def _data_status(request: web.Request) -> web.Response:
    settings = current_settings(request)
    return web.json_response({"database_size": await asyncio.to_thread(repository.database_size), "retention_days": settings.retention_days})


async def _data_cleanup(request: web.Request) -> web.Response:
    settings = current_settings(request)
    if settings.retention_days is None:
        return web.json_response({"deleted": 0, "message": "Retention is disabled"})
    cutoff = (datetime.now(timezone.utc) - timedelta(days=settings.retention_days)).isoformat()
    async with request.app[DATA_LOCK_KEY]:
        deleted = await asyncio.to_thread(repository.delete_calls_before, cutoff)
    request.app[EVENTS_KEY].publish({"type": "data.cleaned", "deleted": deleted})
    return web.json_response({"deleted": deleted, "cutoff": cutoff})


async def _data_delete_all(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except Exception:
        body = {}
    if body.get("confirm") != "DELETE":
        return web.json_response({"error": "confirm must equal DELETE"}, status=400)
    async with request.app[DATA_LOCK_KEY]:
        deleted = await asyncio.to_thread(repository.delete_all_calls)
    request.app[EVENTS_KEY].publish({"type": "data.deleted", "deleted": deleted})
    return web.json_response({"deleted": deleted})


def _temporary_database_path(prefix: str) -> Path:
    with tempfile.NamedTemporaryFile(prefix=prefix, suffix=".db", delete=False) as handle:
        return Path(handle.name)


async def _data_export(_request: web.Request) -> web.Response:
    path = await asyncio.to_thread(_temporary_database_path, "beacon-export-")
    try:
        await asyncio.to_thread(repository.backup_to, path)
        data = await asyncio.to_thread(path.read_bytes)
    finally:
        path.unlink(missing_ok=True)
    return web.Response(body=data, headers={"Content-Type": "application/vnd.sqlite3", "Content-Disposition": 'attachment; filename="beacon-export.db"'})


async def _data_import(request: web.Request) -> web.Response:
    reader = await request.multipart()
    part = await reader.next()
    if not isinstance(part, BodyPartReader) or part.name != "database":
        return web.json_response({"error": "database file is required"}, status=400)
    path = await asyncio.to_thread(_temporary_database_path, "beacon-import-")
    with path.open("wb") as handle:
        while chunk := await part.read_chunk():
            handle.write(chunk)
    try:
        async with request.app[DATA_LOCK_KEY]:
            await asyncio.to_thread(repository.replace_from, path)
    except (ValueError, OSError) as exc:
        return web.json_response({"error": str(exc)}, status=400)
    finally:
        path.unlink(missing_ok=True)
    current = current_settings(request)
    request.app[SETTINGS_REF_KEY]["value"] = _apply_runtime_overrides(_environment_runtime_settings(current), await asyncio.to_thread(repository.get_config_overrides))
    request.app[EVENTS_KEY].publish({"type": "data.imported"})
    return web.json_response({"status": "imported"})
