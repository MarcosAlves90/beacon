"""aiohttp application composition, lifecycle and security boundary."""

from __future__ import annotations

import asyncio
import base64
import hmac
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from aiohttp import web

from . import repository
from .budget import BudgetGuard
from .context import (
    BUDGET_GUARD_KEY,
    DATA_LOCK_KEY,
    EVENTS_KEY,
    HTTP_CLIENT_FACTORY_KEY,
    HTTP_CLIENT_KEY,
    RETENTION_TASK_KEY,
    SETTINGS_REF_KEY,
    SettingsRef,
    current_settings,
)
from .dashboard import (
    _dashboard_call_detail,
    _dashboard_calls,
    _dashboard_config,
    _dashboard_config_restore,
    _dashboard_config_update,
    _dashboard_data,
    _dashboard_events,
    _dashboard_page,
    _data_cleanup,
    _data_delete_all,
    _data_export,
    _data_import,
    _data_status,
    _healthz,
    _readyz,
)
from .events import EventBus
from .proxy import _handle
from .settings import Settings, _LOOPBACK_HOSTS, _inbound_auth_required

_WEB_DIR = Path(__file__).with_name("web")


async def _security_headers(request: web.Request, response: web.StreamResponse) -> None:  # NOSONAR - aiohttp signal receivers must be async
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data:; style-src 'self'; "
        "script-src 'self'; connect-src 'self'; frame-ancestors 'none'; "
        "base-uri 'none'; form-action 'self'"
    )
    if request.path == "/" or request.path.startswith("/dashboard"):
        response.headers["Cache-Control"] = "no-store"


def _authorized(request: web.Request, secret: str) -> bool:
    header = request.headers.get("Authorization", "")
    supplied = ""
    if header.startswith("Bearer "):
        supplied = header[7:].strip()
    elif header.startswith("Basic "):
        try:
            decoded = base64.b64decode(header[6:]).decode()
            user, password = decoded.split(":", 1)
            supplied = password if user == "beacon" else ""
        except Exception:
            supplied = ""
    return bool(supplied) and hmac.compare_digest(supplied, secret)


@web.middleware
async def _security_middleware(request: web.Request, handler):
    settings = current_settings(request)
    if _inbound_auth_required(settings) and request.path not in {"/healthz", "/readyz"}:
        if not settings.access_token or not _authorized(request, settings.access_token):
            raise web.HTTPUnauthorized(
                headers={"WWW-Authenticate": 'Basic realm="Beacon"'},
                text="Authentication required",
            )
    if settings.host in _LOOPBACK_HOSTS:
        host = (urlsplit(f"//{request.host}").hostname or "").lower()
        if host not in _LOOPBACK_HOSTS:
            raise web.HTTPMisdirectedRequest(text="Invalid Host header")
    if request.method not in {"GET", "HEAD", "OPTIONS"} and request.path.startswith("/dashboard/api"):
        origin = request.headers.get("Origin")
        if origin and urlsplit(origin).netloc != request.host:
            raise web.HTTPForbidden(text="Cross-origin administrative request rejected")
    return await handler(request)


async def _startup(app: web.Application) -> None:
    await asyncio.to_thread(repository.init)
    factory = app.get(HTTP_CLIENT_FACTORY_KEY, httpx.AsyncClient)
    app[HTTP_CLIENT_KEY] = factory(follow_redirects=False)
    app[RETENTION_TASK_KEY] = asyncio.create_task(_retention_loop(app))


async def _cleanup(app: web.Application) -> None:
    task = app.get(RETENTION_TASK_KEY)
    if task:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    client = app.get(HTTP_CLIENT_KEY)
    if client:
        await client.aclose()


async def _retention_loop(app: web.Application) -> None:
    while True:
        settings: Settings = app[SETTINGS_REF_KEY]["value"]
        if settings.retention_days is not None:
            cutoff = (datetime.now(timezone.utc) - timedelta(days=settings.retention_days)).isoformat()
            async with app[DATA_LOCK_KEY]:
                deleted = await asyncio.to_thread(repository.delete_calls_before, cutoff)
            if deleted:
                app[EVENTS_KEY].publish({"type": "data.cleaned", "deleted": deleted})
        await asyncio.sleep(6 * 60 * 60)


def create_app(settings: Settings, *, http_client_factory=None) -> web.Application:
    app = web.Application(middlewares=[_security_middleware])
    app[SETTINGS_REF_KEY] = SettingsRef(value=settings)
    app[BUDGET_GUARD_KEY] = BudgetGuard()
    app[EVENTS_KEY] = EventBus()
    app[DATA_LOCK_KEY] = asyncio.Lock()
    if http_client_factory is not None:
        app[HTTP_CLIENT_FACTORY_KEY] = http_client_factory
    app.on_startup.append(_startup)
    app.on_cleanup.append(_cleanup)
    app.on_response_prepare.append(_security_headers)

    app.router.add_get("/healthz", _healthz)
    app.router.add_get("/readyz", _readyz)
    if not settings.no_ui:
        app.router.add_get("/", _dashboard_page)
        app.router.add_get("/dashboard", _dashboard_page)
        app.router.add_get("/dashboard/api", _dashboard_data)
        app.router.add_get("/dashboard/api/calls", _dashboard_calls)
        app.router.add_get("/dashboard/api/calls/{request_id}", _dashboard_call_detail)
        app.router.add_get("/dashboard/api/config", _dashboard_config)
        app.router.add_put("/dashboard/api/config", _dashboard_config_update)
        app.router.add_post("/dashboard/api/config/restore/{history_id}", _dashboard_config_restore)
        app.router.add_get("/dashboard/api/events", _dashboard_events)
        app.router.add_get("/dashboard/api/data", _data_status)
        app.router.add_post("/dashboard/api/data/cleanup", _data_cleanup)
        app.router.add_delete("/dashboard/api/data", _data_delete_all)
        app.router.add_get("/dashboard/api/data/export", _data_export)
        app.router.add_post("/dashboard/api/data/import", _data_import)
        app.router.add_static("/dashboard/static", _WEB_DIR / "static")
    app.router.add_route("*", "/{path_info:.*}", _handle)
    return app
