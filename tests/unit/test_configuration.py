"""Configuration precedence and secret-boundary behavior."""

from beacon import server


def test_persisted_safe_overrides_take_precedence(monkeypatch):
    monkeypatch.setenv("BEACON_UPSTREAM_URL", "https://upstream.test")
    monkeypatch.setenv("BEACON_BEARER_TOKEN", "secret-token")
    monkeypatch.setenv("BEACON_READ_TIMEOUT", "600")
    monkeypatch.setenv("BEACON_UI_REFRESH_INTERVAL", "1.0")
    monkeypatch.setenv("BEACON_DAILY_CALL_LIMIT", "10")
    monkeypatch.setattr(
        server.repository,
        "get_config_overrides",
        lambda: {"read_timeout": "30", "daily_call_limit": "25", "debug": "true"},
    )

    settings = server._load_settings()

    assert settings.read_timeout == 30
    assert settings.upstream_url == "https://upstream.test"
    assert settings.daily_call_limit == 25
    assert settings.debug is True
    assert settings.bearer_token == "secret-token"


def test_invalid_persisted_override_falls_back_to_environment(monkeypatch):
    monkeypatch.setenv("BEACON_UPSTREAM_URL", "https://upstream.test")
    monkeypatch.setenv("BEACON_BEARER_TOKEN", "secret-token")
    monkeypatch.setenv("BEACON_READ_TIMEOUT", "600")
    monkeypatch.setattr(server.repository, "get_config_overrides", lambda: {"read_timeout": "nope"})

    settings = server._load_settings()

    assert settings.read_timeout == 600


def test_invalid_persisted_upstream_falls_back_to_environment(monkeypatch):
    monkeypatch.setenv("BEACON_UPSTREAM_URL", "https://upstream.test")
    monkeypatch.setenv("BEACON_BEARER_TOKEN", "secret-token")
    monkeypatch.setattr(server.repository, "get_config_overrides", lambda: {"upstream_url": "bad"})

    settings = server._load_settings()

    assert settings.upstream_url == "https://upstream.test"
