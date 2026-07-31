"""Typed aiohttp application state shared by Beacon modules."""

from __future__ import annotations

import asyncio
from typing import Any

from aiohttp import web

from .events import EventBus

SETTINGS_REF_KEY = web.AppKey("settings_ref", dict)
BUDGET_GUARD_KEY = web.AppKey("budget_guard", object)
EVENTS_KEY = web.AppKey("events", EventBus)
DATA_LOCK_KEY = web.AppKey("data_lock", asyncio.Lock)
HTTP_CLIENT_KEY = web.AppKey("http_client", object)
HTTP_CLIENT_FACTORY_KEY = web.AppKey("http_client_factory", object)
RETENTION_TASK_KEY = web.AppKey("retention_task", object)


def current_settings(request: web.Request) -> Any:
    return request.app[SETTINGS_REF_KEY]["value"]
