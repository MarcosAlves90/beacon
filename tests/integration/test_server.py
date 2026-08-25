"""HTTP-level integration tests for Beacon using aiohttp's built-in test client."""

from __future__ import annotations

import asyncio
import base64
import json
import sqlite3
from collections import deque
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest
from aiohttp import FormData

from beacon import repository, server


@pytest.fixture(autouse=True)
def tmp_db(tmp_path, monkeypatch):
    monkeypatch.setattr(repository, "DB_PATH", tmp_path / "beacon-test.db")
    monkeypatch.delenv("BEACON_DB_PATH", raising=False)
    repository.init()


def _today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def _settings(**kwargs: Any) -> server.Settings:
    defaults = server.Settings(
        upstream_url="http://upstream.test",
        bearer_token="upstream-secret",
        host="127.0.0.1",
        port=9099,
        debug=False,
        no_ui=True,
        daily_call_limit=None,
        daily_call_limit_blocking=False,
        refresh_interval=1.0,
        reporting_timezone="UTC",
    )
    return replace(defaults, **kwargs)


class FakeResponse:
    def __init__(self, status=200, content=b'{"usage":{},"model":"provider-model"}', headers=None):
        self.status_code = status
        self.content = content
        self.headers = httpx.Headers(headers or {"content-type": "application/json"})


class FakeStreamResponse:
    def __init__(self, chunks=None, *, status=200, error=None):
        self.status_code = status
        self.headers = httpx.Headers({"content-type": "text/event-stream"})
        self._chunks = chunks or []
        self._error = error

    async def aiter_bytes(self):
        for chunk in self._chunks:
            yield chunk
        if self._error:
            raise self._error


class StreamContext:
    def __init__(self, response):
        self.response = response

    async def __aenter__(self):
        return self.response

    async def __aexit__(self, *_args):
        return False


class FakeHttpClient:
    def __init__(self, responses=None, stream_response=None, delay: float = 0.0):
        self.responses = deque(responses or [FakeResponse()])
        self.stream_response = stream_response or FakeStreamResponse([b'data: {"usage":{"output_tokens":1}}\n'])
        self.delay = delay
        self.requests = []
        self.stream_requests = []
        self.closed = False

    async def request(self, method, url, **kwargs):
        self.requests.append((method, url, kwargs))
        if self.delay:
            await asyncio.sleep(self.delay)
        item = self.responses[0] if len(self.responses) == 1 else self.responses.popleft()
        if isinstance(item, Exception):
            raise item
        return item

    def stream(self, method, url, **kwargs):
        self.stream_requests.append((method, url, kwargs))
        return StreamContext(self.stream_response)

    async def aclose(self):
        self.closed = True


def _app(settings, fake=None, factory_counter=None):
    fake = fake or FakeHttpClient()

    def factory(**_kwargs):
        if factory_counter is not None:
            factory_counter.append(1)
        return fake

    app = server.create_app(settings, http_client_factory=factory)
    return app, fake


def _insert_billable(n: int):
    for index in range(n):
        repository.insert_call(
            repository.CallRecord(
                f"{_today()}T{10 + index:02d}:00:00+00:00", "/v1/messages", "m", 10, 5, 100, 200,
                request_id=f"seed-{index}", outcome="completed",
            )
        )


class TestDashboard:
    async def test_cupertino_dashboard_and_static_modules_are_served(self, aiohttp_client):
        app, _ = _app(_settings(no_ui=False))
        client = await aiohttp_client(app)

        response = await client.get("/")
        html = await response.text()

        assert response.status == 200
        assert 'class="sidebar"' in html
        assert 'data-page-panel="traffic"' in html
        assert 'data-page-panel="diagnostics"' in html
        assert 'id="command-dialog"' in html
        assert 'id="request-dialog"' in html
        assert "Debug stream capture" in html
        assert response.headers["Cache-Control"] == "no-store"
        assert response.headers["X-Frame-Options"] == "DENY"
        assert "default-src 'self'" in response.headers["Content-Security-Policy"]

        for asset in ("app.js", "api.js", "components.js", "charts.js", "styles.css", "favicon.svg"):
            assert (await client.get(f"/dashboard/static/{asset}")).status == 200

        css = await (await client.get("/dashboard/static/styles.css")).text()
        app_js = await (await client.get("/dashboard/static/app.js")).text()
        assert "--surface" in css
        assert "prefers-color-scheme: dark" in css
        assert "prefers-reduced-motion" in css
        assert "new EventSource" in app_js
        assert "data-theme-choice" in html

    async def test_dashboard_snapshot_contains_health_latency_budgets_and_safe_calls(self, aiohttp_client):
        started_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        repository.insert_call(
            repository.CallRecord(
                started_at.isoformat(), "/v1/messages", "visible-model", 10, 5, 100, 200,
                request_id="visible",
                finished_at=(started_at + timedelta(milliseconds=100)).isoformat(),
                method="POST",
            )
        )
        app, _ = _app(_settings(no_ui=False, daily_call_limit=10, monthly_call_limit=100))
        client = await aiohttp_client(app)

        response = await client.get("/dashboard/api?range=7d")
        body = await response.json()

        assert response.status == 200
        assert body["daily_limit"]["used"] == 1
        assert body["health"]["upstream"]["state"] == "healthy"
        assert body["latency"]["p95"] == 100
        assert body["breakdowns"]["models"][0]["name"] == "visible-model"
        assert body["calls"][0]["request_id"] == "visible"
        assert "bearer" not in json.dumps(body).lower()

    async def test_calls_endpoint_searches_full_history_and_exposes_detail(self, aiohttp_client):
        for index in range(70):
            repository.insert_call(
                repository.CallRecord(
                    f"{_today()}T10:{index % 60:02d}:00+00:00", f"/v1/{index}", "needle" if index == 1 else "other", 1, 1, 10, 200,
                    request_id=f"r-{index}", method="POST",
                )
            )
        app, _ = _app(_settings(no_ui=False))
        client = await aiohttp_client(app)

        body = await (await client.get("/dashboard/api/calls?q=needle&range=all")).json()
        assert [row["request_id"] for row in body["calls"]] == ["r-1"]
        detail = await (await client.get("/dashboard/api/calls/r-1")).json()
        assert detail["endpoint"] == "/v1/1"
        assert set(detail).isdisjoint({"bearer_token", "body", "prompt", "response_body"})

    async def test_configuration_requires_debug_confirmation_and_never_accepts_secrets(self, aiohttp_client):
        app, _ = _app(_settings(no_ui=False))
        client = await aiohttp_client(app)

        assert (await client.put("/dashboard/api/config", json={"bearer_token": "nope"})).status == 400
        assert (await client.put("/dashboard/api/config", json={"upstream_url": "http://other.test"})).status == 400
        response = await client.put("/dashboard/api/config", json={"debug": True})
        assert response.status == 409
        response = await client.put("/dashboard/api/config", json={"debug": True, "confirm_debug_capture": True, "daily_token_limit": 1000, "reporting_timezone": "America/Sao_Paulo"})
        body = await response.json()
        assert response.status == 200
        assert body["settings"]["debug"] is True
        assert body["settings"]["daily_token_limit"] == 1000
        assert body["settings"]["reporting_timezone"] == "America/Sao_Paulo"
        assert "bearer" not in json.dumps(body).lower()

    async def test_config_history_restore_is_auditable(self, aiohttp_client):
        app, _ = _app(_settings(no_ui=False))
        client = await aiohttp_client(app)
        await client.put("/dashboard/api/config", json={"daily_call_limit": 5})
        await client.put("/dashboard/api/config", json={"daily_call_limit": 3})
        config = await (await client.get("/dashboard/api/config")).json()
        old = config["history"][1]

        restored = await (await client.post(f"/dashboard/api/config/restore/{old['id']}")).json()

        assert restored["settings"]["daily_call_limit"] == 5
        assert restored["history"][0]["overrides"]["daily_call_limit"] == "5"

    async def test_health_and_ready_endpoints(self, aiohttp_client):
        app, _ = _app(_settings())
        client = await aiohttp_client(app)
        assert (await client.get("/healthz")).status == 200
        ready = await client.get("/readyz")
        assert ready.status == 200
        assert (await ready.json())["status"] == "ready"


class TestProxy:
    async def test_hop_by_hop_and_connection_nominated_headers_are_not_forwarded(self, aiohttp_client):
        app, fake = _app(_settings())
        client = await aiohttp_client(app)

        response = await client.post(
            "/beacon/v1/messages",
            json={"model": "m"},
            headers={
                "Connection": "X-Client-Only",
                "X-Client-Only": "must-not-forward",
                "Proxy-Authorization": "Basic c2VjcmV0",
                "TE": "trailers",
                "X-Trace": "keep-me",
            },
        )

        assert response.status == 200
        forwarded = {key.lower(): value for key, value in fake.requests[0][2]["headers"].items()}
        assert "x-client-only" not in forwarded
        assert "proxy-authorization" not in forwarded
        assert "te" not in forwarded
        assert forwarded["x-trace"] == "keep-me"

    async def test_upstream_hop_by_hop_headers_are_not_returned_to_client(self, aiohttp_client):
        fake = FakeHttpClient([
            FakeResponse(headers={
                "Content-Type": "application/json",
                "Connection": "X-Upstream-Only",
                "X-Upstream-Only": "must-not-return",
                "Proxy-Authenticate": 'Basic realm="upstream"',
            })
        ])
        app, _ = _app(_settings(), fake)
        client = await aiohttp_client(app)

        response = await client.post("/beacon/v1/messages", json={"model": "m"})

        assert response.status == 200
        returned = {key.lower(): value for key, value in response.headers.items()}
        assert "x-upstream-only" not in returned
        assert "proxy-authenticate" not in returned

    async def test_persistent_http_client_is_created_once_and_reused(self, aiohttp_client):
        created = []
        fake = FakeHttpClient([FakeResponse(), FakeResponse()])
        app, _ = _app(_settings(), fake, created)
        client = await aiohttp_client(app)

        first = await client.post("/beacon/v1/messages", json={"model": "request-model"})
        second = await client.post("/beacon/v1/messages", json={"model": "request-model"})

        assert first.status == second.status == 200
        assert len(created) == 1
        assert len(fake.requests) == 2
        assert fake.requests[0][2]["headers"]["Authorization"] == "Bearer upstream-secret"

    async def test_transport_error_retains_request_model_and_explicit_outcome(self, aiohttp_client):
        fake = FakeHttpClient([httpx.ConnectError("offline")])
        app, _ = _app(_settings(), fake)
        client = await aiohttp_client(app)

        response = await client.post("/beacon/v1/messages", json={"model": "request-model"})
        row = repository.query_calls_recent(1)[0]

        assert response.status == 502
        assert row["status"] == 502
        assert row["outcome"] == "transport_error"
        assert row["model"] == "request-model"
        assert repository.query_billable_count_today(_today()) == 0

    async def test_openai_usage_cache_and_cost_metadata_are_normalized(self, aiohttp_client):
        fake = FakeHttpClient([FakeResponse(content=b'{"model":"priced","usage":{"prompt_tokens":1000,"completion_tokens":500}}')])
        settings = _settings(model_pricing={"priced": {"input_per_million": 2, "output_per_million": 4}})
        app, _ = _app(settings, fake)
        client = await aiohttp_client(app)

        response = await client.post("/beacon/v1/responses", json={"model": "priced"})
        row = repository.query_calls_recent(1)[0]

        assert response.status == 200
        assert row["input_tok"] == 1000
        assert row["output_tok"] == 500
        assert row["estimated_cost"] == pytest.approx(0.004)

    async def test_incomplete_stream_preserves_http_status_and_records_outcome(self, aiohttp_client):
        stream = FakeStreamResponse(
            [b'data: {"model":"stream-model","usage":{"input_tokens":7,"output_tokens":2}}\n'],
            error=httpx.ReadError("upstream dropped"),
        )
        app, _ = _app(_settings(), FakeHttpClient(stream_response=stream))
        client = await aiohttp_client(app)

        response = await client.post("/beacon/v1/messages", json={"model": "stream-model", "stream": True})
        await response.read()
        row = repository.query_calls_recent(1)[0]

        assert response.status == 200
        assert row["status"] == 200
        assert row["outcome"] == "upstream_interrupted"
        assert repository.query_billable_count_today(_today()) == 0

    async def test_debug_stream_is_written_incrementally(self, aiohttp_client, tmp_path):
        stream = FakeStreamResponse([b"data: first\n", b"data: second\n"])
        settings = _settings(debug=True, debug_dir=tmp_path / "debug")
        app, _ = _app(settings, FakeHttpClient(stream_response=stream))
        client = await aiohttp_client(app)

        response = await client.post("/beacon/v1/messages", json={"stream": True})
        await response.read()
        files = list((tmp_path / "debug").glob("*.txt"))

        assert response.status == 200
        assert len(files) == 1
        assert files[0].read_bytes() == b"data: first\ndata: second\n"

    async def test_prefix_is_removed_and_unknown_paths_never_hit_upstream(self, aiohttp_client):
        app, fake = _app(_settings())
        client = await aiohttp_client(app)
        forwarded = await client.post("/beacon/chat/completions?provider=x", json={})
        unknown = await client.get("/robots.txt")

        assert forwarded.status == 200
        assert fake.requests[0][1] == "http://upstream.test/chat/completions?provider=x"
        assert unknown.status == 404
        assert len(fake.requests) == 1


class TestBudgets:
    async def test_daily_budget_reservation_prevents_concurrent_overshoot(self, aiohttp_client):
        fake = FakeHttpClient([FakeResponse(), FakeResponse()], delay=.05)
        app, _ = _app(_settings(daily_call_limit=1, daily_call_limit_blocking=True), fake)
        client = await aiohttp_client(app)

        first, second = await asyncio.gather(
            client.post("/beacon/v1/messages", json={"model": "m"}),
            client.post("/beacon/v1/messages", json={"model": "m"}),
        )

        assert sorted([first.status, second.status]) == [200, 429]
        assert repository.query_billable_count_today(_today()) == 1
        blocked = repository.query_calls(None, None, outcome="blocked")
        assert len(blocked) == 1

    async def test_token_limit_blocks_once_existing_usage_reaches_limit(self, aiohttp_client):
        repository.insert_call(
            repository.CallRecord(
                f"{_today()}T10:00:00+00:00", "/v1/messages", "m", 6, 4, 10, 200,
                request_id="seed", outcome="completed",
            )
        )
        app, fake = _app(_settings(daily_token_limit=10, daily_call_limit_blocking=True))
        client = await aiohttp_client(app)

        response = await client.post("/beacon/v1/messages", json={"model": "m"})

        assert response.status == 429
        assert fake.requests == []

    async def test_monthly_call_limit_blocks_when_reached(self, aiohttp_client):
        _insert_billable(2)
        app, fake = _app(_settings(monthly_call_limit=2, daily_call_limit_blocking=True))
        client = await aiohttp_client(app)

        response = await client.post("/beacon/v1/messages", json={"model": "m"})

        assert response.status == 429
        assert fake.requests == []

    async def test_monthly_estimated_cost_limit_blocks_when_reached(self, aiohttp_client):
        repository.insert_call(
            repository.CallRecord(
                f"{_today()}T10:00:00+00:00", "/v1/messages", "m", 1, 1, 10, 200,
                request_id="cost-seed", outcome="completed", estimated_cost=2.5,
            )
        )
        app, fake = _app(_settings(monthly_cost_limit=2.5, daily_call_limit_blocking=True))
        client = await aiohttp_client(app)

        response = await client.post("/beacon/v1/messages", json={"model": "m"})

        assert response.status == 429
        assert fake.requests == []

    async def test_non_blocking_mode_only_reports_budget(self, aiohttp_client):
        _insert_billable(3)
        app, fake = _app(_settings(daily_call_limit=1, daily_call_limit_blocking=False))
        client = await aiohttp_client(app)
        response = await client.post("/beacon/v1/messages", json={})
        assert response.status == 200
        assert len(fake.requests) == 1


class TestSecurity:
    async def test_loopback_trusted_proxy_ignores_client_credentials_and_uses_upstream_token(self, aiohttp_client):
        settings = _settings(host="0.0.0.0", allow_remote=True, inbound_auth_required=False)
        app, fake = _app(settings)
        client = await aiohttp_client(app)

        response = await client.post(
            "/beacon/v1/messages",
            json={"model": "m"},
            headers={
                "Authorization": "Bearer claude-client-token",
                "x-api-key": "claude-client-key",
            },
        )

        assert response.status == 200
        forwarded = fake.requests[0][2]["headers"]
        assert forwarded["Authorization"] == "Bearer upstream-secret"
        assert all(key.lower() != "x-api-key" for key in forwarded)

    async def test_remote_bind_requires_inbound_authentication(self, aiohttp_client):
        settings = _settings(host="0.0.0.0", allow_remote=True, access_token="local-secret", no_ui=False)
        app, _ = _app(settings)
        client = await aiohttp_client(app)

        unauthorized = await client.get("/")
        credentials = base64.b64encode(b"beacon:local-secret").decode()
        authorized = await client.get("/", headers={"Authorization": f"Basic {credentials}"})
        health = await client.get("/healthz")

        assert unauthorized.status == 401
        assert authorized.status == 200
        assert health.status == 200

    async def test_dashboard_reports_effective_inbound_authentication_mode(self, aiohttp_client):
        settings = _settings(
            host="0.0.0.0",
            allow_remote=True,
            access_token="configured-but-disabled",
            inbound_auth_required=False,
            no_ui=False,
        )
        app, _ = _app(settings)
        client = await aiohttp_client(app)

        response = await client.get("/dashboard/api/config")
        body = await response.json()

        assert response.status == 200
        assert body["settings"]["remote_access"] is True
        assert body["settings"]["inbound_authentication"] is False

    async def test_loopback_bind_rejects_foreign_host_header(self, aiohttp_client):
        app, _ = _app(_settings(no_ui=False))
        client = await aiohttp_client(app)

        response = await client.get("/", headers={"Host": "attacker.example"})

        assert response.status == 421

    async def test_cross_origin_admin_write_is_rejected(self, aiohttp_client):
        app, _ = _app(_settings(no_ui=False))
        client = await aiohttp_client(app)
        response = await client.put(
            "/dashboard/api/config",
            json={"daily_call_limit": 3},
            headers={"Origin": "https://attacker.example"},
        )
        assert response.status == 403
        assert repository.get_config_overrides() == {}


class TestDataManagement:
    async def test_online_export_is_valid_sqlite(self, aiohttp_client, tmp_path):
        repository.insert_call(repository.CallRecord(f"{_today()}T10:00:00+00:00", "/v1/messages", "m", 1, 1, 10, 200, request_id="exported"))
        app, _ = _app(_settings(no_ui=False))
        client = await aiohttp_client(app)

        response = await client.get("/dashboard/api/data/export")
        path = tmp_path / "export.db"
        path.write_bytes(await response.read())
        conn = sqlite3.connect(path)
        try:
            assert conn.execute("SELECT request_id FROM calls").fetchone()[0] == "exported"
        finally:
            conn.close()

    async def test_import_replaces_database_and_reload_settings(self, aiohttp_client, tmp_path):
        backup = tmp_path / "incoming.db"
        repository.insert_call(repository.CallRecord(f"{_today()}T10:00:00+00:00", "/old", "m", 1, 1, 10, 200, request_id="incoming"))
        repository.update_config_overrides({"daily_call_limit": "9"})
        repository.backup_to(backup)
        repository.delete_all_calls()
        repository.update_config_overrides({"daily_call_limit": "2"})
        app, _ = _app(_settings(no_ui=False, daily_call_limit=2))
        client = await aiohttp_client(app)
        form = FormData()
        form.add_field("database", backup.read_bytes(), filename="incoming.db", content_type="application/vnd.sqlite3")

        response = await client.post("/dashboard/api/data/import", data=form)

        assert response.status == 200
        assert repository.query_calls_recent(1)[0]["request_id"] == "incoming"
        assert app[server._SETTINGS_REF_KEY]["value"].daily_call_limit == 9

    async def test_retention_cleanup_and_delete_all(self, aiohttp_client):
        repository.insert_call(repository.CallRecord("2020-01-01T00:00:00+00:00", "/old", "m", 1, 1, 10, 200, request_id="old"))
        repository.insert_call(repository.CallRecord(f"{_today()}T10:00:00+00:00", "/new", "m", 1, 1, 10, 200, request_id="new"))
        app, _ = _app(_settings(no_ui=False, retention_days=90))
        client = await aiohttp_client(app)

        cleanup = await (await client.post("/dashboard/api/data/cleanup")).json()
        assert cleanup["deleted"] in {0, 1}  # startup retention may already have removed the old row
        assert [row["request_id"] for row in repository.query_calls_recent()] == ["new"]
        assert (await client.delete("/dashboard/api/data", json={"confirm": "wrong"})).status == 400
        assert (await client.delete("/dashboard/api/data", json={"confirm": "DELETE"})).status == 200
        assert repository.query_calls_recent() == []
