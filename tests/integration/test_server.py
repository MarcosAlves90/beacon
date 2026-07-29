"""Integration tests for server._handle — daily limit blocking and 404 exclusion."""

import json
from contextlib import contextmanager
from datetime import datetime, timezone
from unittest.mock import AsyncMock, Mock, patch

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
    app["settings_ref"] = {"value": settings}
    app.on_response_prepare.append(server._security_headers)
    if not settings.no_ui:
        app.router.add_get("/", server._dashboard_page)
        app.router.add_get("/dashboard", server._dashboard_page)
        app.router.add_get("/dashboard/api", server._dashboard_data)
        app.router.add_get("/dashboard/api/config", server._dashboard_config)
        app.router.add_put("/dashboard/api/config", server._dashboard_config_update)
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


def test_incomplete_stream_status_is_not_billable():
    assert server._recorded_stream_status(200, completed=False) == 499
    assert server._recorded_stream_status(200, completed=True) == 200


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


@contextmanager
def _mock_httpx_status(status: int):
    mock_resp = httpx.Response(
        status,
        content=b'{"model":"provider-model","usage":{}}',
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
        html = await response.text()
        assert 'id="settings-button"' in html
        assert 'id="settings-modal"' in html
        assert '<details id="config-panel">' not in html
        assert 'aria-labelledby="settings-modal-title"' in html
        assert 'rel="icon" href="/dashboard/static/favicon.svg"' in html
        assert "Suggest daily limit" in html
        assert 'class="field sm:col-span-2 lg:col-span-3"><span>Counted HTTP status codes' in html
        assert 'class="toggle sm:col-span-1 lg:col-span-1"><input id="limit-blocking"' in html
        assert 'class="toggle sm:col-span-2 lg:col-span-2"><input id="debug"' in html
        assert 'class="field sm:col-span-2 lg:col-span-3"><span>Debug directory' in html

        script = await client.get("/dashboard/static/app.js")
        assert script.status == 200
        script_text = await script.text()

        favicon = await client.get("/dashboard/static/favicon.svg")
        assert favicon.status == 200
        assert favicon.content_type == "image/svg+xml"
        assert "🚦" in await favicon.text()
        assert "<title>" in script_text
        assert "aria-label=" in script_text
        assert "showModal()" in script_text
        assert "settingsModal.addEventListener(\"cancel\"" in script_text
        assert "settingsPreviousFocus?.focus()" in script_text

    async def test_dashboard_data_is_allowlisted_and_filterable(self, aiohttp_client):
        today = _today()
        repository.insert_call(f"{today}T10:00:00", "/v1/messages", "visible-model", 10, 5, 100, 200)
        repository.insert_call(f"{today}T11:00:00", "/v1/other", "other-model", 20, 3, 200, 500)
        client = await aiohttp_client(_make_app(_settings(no_ui=False, daily_call_limit=10)))

        response = await client.get("/dashboard/api?view=errors&q=other")
        body = await response.json()

        assert response.status == 200
        assert body["daily_limit"] == {"used": 1, "limit": 10}
        assert body["stats"]["today"]["successful"] == 1
        assert body["usage"]
        assert len(body["calls"]) == 1
        assert body["calls"][0]["endpoint"] == "/v1/other"
        assert "bearer" not in json.dumps(body).lower()

    async def test_configuration_endpoint_excludes_secrets_and_persists_safe_values(
        self, aiohttp_client
    ):
        app = _make_app(_settings(no_ui=False))
        client = await aiohttp_client(app)

        response = await client.put(
            "/dashboard/api/config",
            json={
                "upstream_url": "https://new-upstream.test/api",
                "read_timeout": 45,
                "daily_call_limit": 12,
                "monthly_call_limit": 300,
                "counted_status_codes": "201, 429",
                "debug": True,
            },
        )

        assert response.status == 200
        body = await response.json()
        assert body["settings"]["read_timeout"] == 45
        assert body["settings"]["upstream_url"] == "https://new-upstream.test/api"
        assert body["settings"]["daily_call_limit"] == 12
        assert body["settings"]["monthly_call_limit"] == 300
        assert body["settings"]["counted_status_codes"] == [201, 429]
        assert body["settings"]["counted_status_codes_custom"] is True
        assert body["history"][0]["overrides"]["daily_call_limit"] == "12"
        assert body["settings"]["debug"] is True
        assert "bearer_token" not in json.dumps(body).lower()
        assert "BEACON_BEARER_TOKEN" not in json.dumps(body)
        assert app["settings_ref"]["value"].read_timeout == 45
        assert server.repository.get_config_overrides() == {
            "upstream_url": "https://new-upstream.test/api",
            "read_timeout": "45",
            "daily_call_limit": "12",
            "monthly_call_limit": "300",
            "counted_status_codes": "[201, 429]",
            "debug": "true",
        }

    async def test_configuration_endpoint_rejects_secret_updates(self, aiohttp_client):
        client = await aiohttp_client(_make_app(_settings(no_ui=False)))

        response = await client.put(
            "/dashboard/api/config", json={"bearer_token": "do-not-store"}
        )

        assert response.status == 400
        assert server.repository.get_config_overrides() == {}

    async def test_configuration_endpoint_rejects_negative_limits(self, aiohttp_client):
        client = await aiohttp_client(_make_app(_settings(no_ui=False)))

        response = await client.put(
            "/dashboard/api/config", json={"daily_call_limit": -1, "monthly_call_limit": -1}
        )

        assert response.status == 400
        assert server.repository.get_config_overrides() == {}

    async def test_dashboard_reports_monthly_budget_and_explicit_status_rule(self, aiohttp_client):
        today = _today()
        repository.insert_call(f"{today}T10:00:00", "/v1/messages", "model", 1, 1, 10, 201)
        repository.insert_call(f"{today}T11:00:00", "/v1/messages", "model", 1, 1, 10, 200)
        app = _make_app(_settings(no_ui=False, daily_call_limit=5, monthly_call_limit=100,
                                  counted_status_codes=(201,)))
        client = await aiohttp_client(app)

        response = await client.get("/dashboard/api")
        body = await response.json()

        assert response.status == 200
        assert body["daily_limit"]["used"] == 1
        assert body["counted_status_rule"] == "Explicit: 201"
        assert body["monthly_budget"]["used"] == 1
        assert body["monthly_budget"]["daily_limit_status"] == "exceeds_monthly_budget"

    async def test_clearing_override_returns_to_environment_default(self, aiohttp_client):
        app = _make_app(_settings(no_ui=False, read_timeout=600))
        client = await aiohttp_client(app)

        await client.put("/dashboard/api/config", json={"read_timeout": 45})
        response = await client.put("/dashboard/api/config", json={"read_timeout": None})

        assert response.status == 200
        assert (await response.json())["settings"]["read_timeout"] == 600

    async def test_requested_daily_limit_suggestion_is_not_persisted(self, aiohttp_client):
        app = _make_app(_settings(no_ui=False, daily_call_limit=3, monthly_call_limit=100))
        client = await aiohttp_client(app)

        response = await client.get("/dashboard/api/config?suggest=1")
        body = await response.json()

        assert response.status == 200
        assert body["monthly_budget"]["suggested_daily_limit"] >= 1
        assert body["settings"]["daily_call_limit"] == 3


class TestNonApiBrowserRequests:
    async def test_favicon_is_not_forwarded_or_recorded(self, aiohttp_client):
        client = await aiohttp_client(_make_app(_settings()))

        with _mock_httpx_200() as mock_client:
            response = await client.get("/favicon.ico")

        assert response.status == 404
        mock_client.request.assert_not_called()
        assert repository.query_stats_alltime()["total"] == 0


class TestUsageCounting:
    async def test_failed_http_response_is_recorded_but_not_counted(self, aiohttp_client):
        client = await aiohttp_client(_make_app(_settings()))

        with _mock_httpx_status(503):
            response = await client.post("/beacon/v1/messages", json={})

        assert response.status == 503
        assert repository.query_billable_count_today(_today()) == 0
        assert repository.query_stats_alltime()["total"] == 1

    async def test_transport_exception_is_not_counted(self, aiohttp_client):
        client = await aiohttp_client(_make_app(_settings()))
        mock_client = AsyncMock()
        mock_client.request = AsyncMock(side_effect=httpx.ConnectError("offline"))
        with patch("httpx.AsyncClient") as mock_cls:
            mock_cls.return_value.__aenter__ = AsyncMock(return_value=mock_client)
            mock_cls.return_value.__aexit__ = AsyncMock(return_value=False)
            response = await client.post("/beacon/v1/messages", json={})

        assert response.status == 502
        assert repository.query_billable_count_today(_today()) == 0
        assert repository.query_stats_alltime()["total"] == 1

    async def test_failed_attempt_then_success_counts_once(self, aiohttp_client):
        client = await aiohttp_client(_make_app(_settings()))
        responses = [
            httpx.Response(503, content=b"{}"),
            httpx.Response(200, content=b'{"model":"provider-model","usage":{}}'),
        ]
        mock_client = AsyncMock()
        mock_client.request = AsyncMock(side_effect=responses)
        with patch("httpx.AsyncClient") as mock_cls:
            mock_cls.return_value.__aenter__ = AsyncMock(return_value=mock_client)
            mock_cls.return_value.__aexit__ = AsyncMock(return_value=False)
            first = await client.post("/beacon/v1/messages", json={})
            second = await client.post("/beacon/v1/messages", json={})

        assert first.status == 503
        assert second.status == 200
        assert repository.query_billable_count_today(_today()) == 1

    async def test_incomplete_stream_is_recorded_but_not_counted(self, aiohttp_client):
        class PartialResponse:
            status_code = 200
            headers = {"content-type": "text/event-stream"}

            async def aiter_bytes(self):
                yield b'data: {"usage":{"output_tokens":2}}\n'
                raise httpx.ReadError("upstream stream dropped")

        class StreamContext:
            async def __aenter__(self):
                return PartialResponse()

            async def __aexit__(self, *_args):
                return False

        client_mock = Mock()
        client_mock.stream.return_value = StreamContext()
        client = await aiohttp_client(_make_app(_settings()))
        with patch("httpx.AsyncClient") as client_cls:
            client_cls.return_value.__aenter__ = AsyncMock(return_value=client_mock)
            client_cls.return_value.__aexit__ = AsyncMock(return_value=False)
            response = await client.post(
                "/beacon/v1/messages", json={"stream": True}
            )

        assert response.status == 200
        assert repository.query_billable_count_today(_today()) == 0
        assert repository.query_calls_recent(1)[0]["status"] == 499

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
