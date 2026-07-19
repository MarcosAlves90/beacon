"""Integration tests for server._handle — daily limit blocking and 404 exclusion."""

import json
from contextlib import contextmanager
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from aiohttp import web

from beacon import server
from beacon import repository


@pytest.fixture(autouse=True)
def tmp_db(tmp_path, monkeypatch):
    monkeypatch.setattr(repository, "DB_PATH", tmp_path / "beacon-test.db")
    repository.init()


def _today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def _settings(**kwargs) -> server.Settings:
    defaults = dict(
        upstream_url="http://upstream.test",
        bearer_token="tok",
        host="127.0.0.1",
        port=9099,
        debug=False,
        no_ui=True,
        daily_call_limit=None,
        daily_call_limit_blocking=False,
        refresh_interval=1.0,
    )
    defaults.update(kwargs)
    return server.Settings(**defaults)


def _make_app(settings: server.Settings) -> web.Application:
    app = web.Application()
    app["settings"] = settings
    app.on_response_prepare.append(server._security_headers)
    if not settings.no_ui:
        app.router.add_get("/", server._dashboard_page)
        app.router.add_get("/dashboard", server._dashboard_page)
        app.router.add_get("/dashboard/api", server._dashboard_data)
        app.router.add_static("/dashboard/static", server._WEB_DIR / "static")
    app.router.add_route("*", "/{path_info:.*}", server._handle)
    return app


def test_sse_usage_tracker_accepts_generic_usage_events():
    tracker = server._SSEUsageTracker()

    tracker.feed(
        b'data: {"model":"provider-a-model","usage":{"input_tokens":7}}\n'
        b'data: {"usage":{"output_tokens":3}}\n'
    )
    tracker.finish()

    assert tracker.model == "provider-a-model"
    assert tracker.input_tok == 7
    assert tracker.output_tok == 3


@contextmanager
def _mock_httpx_200():
    """Patches httpx.AsyncClient so non-stream requests receive a plain 200."""
    mock_resp = httpx.Response(
        200,
        content=b'{"usage":{},"model":"provider-model"}',
        headers={"content-type": "application/json"},
    )
    mock_client = AsyncMock()
    mock_client.request = AsyncMock(return_value=mock_resp)
    with patch("httpx.AsyncClient") as mock_cls:
        mock_cls.return_value.__aenter__ = AsyncMock(return_value=mock_client)
        mock_cls.return_value.__aexit__ = AsyncMock(return_value=False)
        yield mock_client


def _insert_billable(n: int) -> None:
    today = _today()
    for i in range(n):
        repository.insert_call(
            f"{today}T{10 + i:02d}:00:00", "/v1/messages", "provider-model", 10, 5, 100, 200
        )


class TestDashboard:
    async def test_serves_web_ui_without_terminal_dashboard(self, aiohttp_client):
        client = await aiohttp_client(_make_app(_settings(no_ui=False)))

        response = await client.get("/")

        assert response.status == 200
        assert "Request dashboard" in await response.text()
        assert 'id="charts"' in await response.text()
        assert response.headers["Cache-Control"] == "no-store"
        assert response.headers["X-Frame-Options"] == "DENY"
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert "default-src 'self'" in response.headers["Content-Security-Policy"]

    async def test_dashboard_data_is_allowlisted_and_filterable(self, aiohttp_client):
        today = _today()
        repository.insert_call(f"{today}T10:00:00", "/v1/messages", "visible-model", 10, 5, 100, 200)
        repository.insert_call(f"{today}T11:00:00", "/v1/other", "other-model", 20, 3, 200, 500)
        client = await aiohttp_client(_make_app(_settings(no_ui=False, daily_call_limit=10)))

        response = await client.get("/dashboard/api?view=errors&q=other")
        body = await response.json()

        assert response.status == 200
        assert body["daily_limit"] == {"used": 2, "limit": 10}
        assert len(body["calls"]) == 1
        assert body["calls"][0]["endpoint"] == "/v1/other"
        assert "bearer" not in json.dumps(body).lower()


class TestNonApiBrowserRequests:
    async def test_favicon_is_not_forwarded_or_recorded(self, aiohttp_client):
        client = await aiohttp_client(_make_app(_settings()))

        with _mock_httpx_200() as mock_client:
            response = await client.get("/favicon.ico")

        assert response.status == 404
        mock_client.request.assert_not_called()
        assert repository.query_stats_alltime()["total"] == 0

    async def test_beacon_prefix_forwards_any_upstream_api_path(self, aiohttp_client):
        client = await aiohttp_client(_make_app(_settings()))

        with _mock_httpx_200() as mock_client:
            response = await client.post("/beacon/chat/completions?provider=x", json={})

        assert response.status == 200
        assert mock_client.request.call_args.args[1] == "http://upstream.test/chat/completions?provider=x"

    async def test_unknown_browser_path_is_not_forwarded_or_recorded(self, aiohttp_client):
        client = await aiohttp_client(_make_app(_settings()))

        with _mock_httpx_200() as mock_client:
            response = await client.get("/robots.txt")

        assert response.status == 404
        mock_client.request.assert_not_called()
        assert repository.query_stats_alltime()["total"] == 0

    async def test_unprefixed_api_path_is_not_forwarded_or_recorded(self, aiohttp_client):
        client = await aiohttp_client(_make_app(_settings()))

        with _mock_httpx_200() as mock_client:
            response = await client.post("/v1/messages", json={})

        assert response.status == 404
        mock_client.request.assert_not_called()
        assert repository.query_stats_alltime()["total"] == 0


class TestBlockingLimitEnforcement:
    async def test_returns_429_when_limit_reached(self, aiohttp_client):
        _insert_billable(3)
        settings = _settings(daily_call_limit=3, daily_call_limit_blocking=True)
        client = await aiohttp_client(_make_app(settings))

        resp = await client.post("/beacon/v1/messages", json={"model": "provider-model", "messages": []})

        assert resp.status == 429
        body = await resp.json()
        assert body["error"]["type"] == "rate_limit_error"
        assert "3" in body["error"]["message"]

    async def test_429_body_is_valid_json(self, aiohttp_client):
        _insert_billable(5)
        settings = _settings(daily_call_limit=5, daily_call_limit_blocking=True)
        client = await aiohttp_client(_make_app(settings))

        resp = await client.post("/beacon/v1/messages", json={})

        assert resp.content_type == "application/json"
        body = await resp.json()
        assert "error" in body

    async def test_passes_through_when_under_limit(self, aiohttp_client):
        _insert_billable(2)
        settings = _settings(daily_call_limit=5, daily_call_limit_blocking=True)
        client = await aiohttp_client(_make_app(settings))

        with _mock_httpx_200():
            resp = await client.post(
                "/beacon/v1/messages", json={"model": "provider-model", "messages": []}
            )

        assert resp.status == 200

    async def test_non_blocking_does_not_return_429_when_over_limit(self, aiohttp_client):
        _insert_billable(10)
        settings = _settings(daily_call_limit=3, daily_call_limit_blocking=False)
        client = await aiohttp_client(_make_app(settings))

        with _mock_httpx_200():
            resp = await client.post(
                "/beacon/v1/messages", json={"model": "provider-model", "messages": []}
            )

        assert resp.status == 200

    async def test_no_limit_configured_never_blocks(self, aiohttp_client):
        _insert_billable(100)
        settings = _settings(daily_call_limit=None, daily_call_limit_blocking=True)
        client = await aiohttp_client(_make_app(settings))

        with _mock_httpx_200():
            resp = await client.post(
                "/beacon/v1/messages", json={"model": "provider-model", "messages": []}
            )

        assert resp.status == 200

    @pytest.mark.parametrize("upstream_url", ["http://provider-a.test", "https://provider-b.test"])
    async def test_supports_multiple_configured_upstreams(self, aiohttp_client, upstream_url):
        settings = _settings(upstream_url=upstream_url)
        client = await aiohttp_client(_make_app(settings))

        with _mock_httpx_200() as mock_client:
            resp = await client.post(
                "/beacon/v1/messages",
                json={"model": "provider-model", "messages": []},
                headers={"User-Agent": "generic-http-client/1.0"},
            )

        assert resp.status == 200
        assert mock_client.request.call_args.args[1] == f"{upstream_url}/v1/messages"
        assert mock_client.request.call_args.kwargs["headers"]["User-Agent"] == "generic-http-client/1.0"


class Test404ExcludedFromLimit:
    async def test_404s_do_not_count_toward_blocking_limit(self, aiohttp_client):
        today = _today()
        for i in range(3):
            repository.insert_call(
                f"{today}T1{i}:00:00", "/v1/messages", None, 0, 0, 50, 404
            )
        settings = _settings(daily_call_limit=3, daily_call_limit_blocking=True)
        client = await aiohttp_client(_make_app(settings))

        with _mock_httpx_200():
            resp = await client.post(
                "/beacon/v1/messages", json={"model": "provider-model", "messages": []}
            )

        assert resp.status == 200

    async def test_mixed_404_and_success_only_successes_count(self, aiohttp_client):
        today = _today()
        repository.insert_call(f"{today}T10:00:00", "/v1/messages", "provider-model", 10, 5, 100, 200)
        repository.insert_call(f"{today}T11:00:00", "/v1/messages", None, 0, 0, 50, 404)
        repository.insert_call(f"{today}T12:00:00", "/v1/messages", None, 0, 0, 50, 404)
        # 1 billable, limit=2 → should pass through
        settings = _settings(daily_call_limit=2, daily_call_limit_blocking=True)
        client = await aiohttp_client(_make_app(settings))

        with _mock_httpx_200():
            resp = await client.post(
                "/beacon/v1/messages", json={"model": "provider-model", "messages": []}
            )

        assert resp.status == 200

    async def test_limit_triggers_only_when_non_404_calls_reach_it(self, aiohttp_client):
        today = _today()
        repository.insert_call(f"{today}T10:00:00", "/v1/messages", "provider-model", 10, 5, 100, 200)
        repository.insert_call(f"{today}T11:00:00", "/v1/messages", "provider-model", 10, 5, 100, 200)
        repository.insert_call(f"{today}T12:00:00", "/v1/messages", None, 0, 0, 50, 404)
        # 2 billable = limit → should block
        settings = _settings(daily_call_limit=2, daily_call_limit_blocking=True)
        client = await aiohttp_client(_make_app(settings))

        resp = await client.post("/beacon/v1/messages", json={})

        assert resp.status == 429
