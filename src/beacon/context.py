"""Typed aiohttp application state shared by Beacon modules."""

from __future__ import annotations

import asyncio
from typing import Any, Protocol, TypedDict

from aiohttp import web

from .budget import BudgetGuard
from .events import EventBus
from .settings import Settings


class SettingsRef(TypedDict):
    value: Settings


class HttpClient(Protocol):
    async def request(self, *args: Any, **kwargs: Any) -> Any: ...
    def stream(self, *args: Any, **kwargs: Any) -> Any: ...
    async def aclose(self) -> None: ...


class HttpClientFactory(Protocol):
    def __call__(self, **kwargs: Any) -> HttpClient: ...


SETTINGS_REF_KEY = web.AppKey("settings_ref", SettingsRef)
BUDGET_GUARD_KEY = web.AppKey("budget_guard", BudgetGuard)
EVENTS_KEY = web.AppKey("events", EventBus)
DATA_LOCK_KEY = web.AppKey("data_lock", asyncio.Lock)
HTTP_CLIENT_KEY = web.AppKey("http_client", HttpClient)
HTTP_CLIENT_FACTORY_KEY = web.AppKey("http_client_factory", HttpClientFactory)
RETENTION_TASK_KEY = web.AppKey("retention_task", asyncio.Task)


def current_settings(request: web.Request) -> Settings:
    return request.app[SETTINGS_REF_KEY]["value"]
