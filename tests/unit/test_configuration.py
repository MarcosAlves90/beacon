"""Configuration precedence and secret-boundary behavior."""

import pytest

from beacon import server


@pytest.fixture(autouse=True)
def tmp_db(tmp_path, monkeypatch):
    monkeypatch.setattr(server.repository, "DB_PATH", tmp_path / "beacon-test.db")
    server.repository.init()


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


def test_custom_status_codes_and_monthly_limit_are_persisted_overrides(monkeypatch):
    monkeypatch.setenv("BEACON_UPSTREAM_URL", "https://upstream.test")
    monkeypatch.setenv("BEACON_BEARER_TOKEN", "secret-token")
    monkeypatch.setattr(
        server.repository,
        "get_config_overrides",
        lambda: {"counted_status_codes": "[201, 429]", "monthly_call_limit": "100"},
    )

    settings = server._load_settings()

    assert settings.counted_status_codes == (201, 429)
    assert settings.monthly_call_limit == 100


def test_zero_limits_are_explicit_valid_values(monkeypatch):
    monkeypatch.setenv("BEACON_UPSTREAM_URL", "https://upstream.test")
    monkeypatch.setenv("BEACON_BEARER_TOKEN", "secret-token")
    monkeypatch.setattr(
        server.repository,
        "get_config_overrides",
        lambda: {"daily_call_limit": "0", "monthly_call_limit": "0"},
    )

    settings = server._load_settings()
    budget = server._monthly_budget(
        today=server.date(2026, 2, 10),
        used=1,
        daily_limit=settings.daily_call_limit,
        monthly_limit=settings.monthly_call_limit,
        include_suggestion=True,
    )

    assert settings.daily_call_limit == 0
    assert settings.monthly_call_limit == 0
    assert budget["daily_limit_validation"] == "valid"
    assert budget["monthly_usage_status"] == "exceeded"
    assert budget["suggested_daily_limit"] == 0
    assert "zero is valid" in budget["suggestion_explanation"].lower()


def test_monthly_budget_reports_consistency_and_remaining_suggestion():
    budget = server._monthly_budget(
        today=server.date(2026, 7, 10),
        used=20,
        daily_limit=4,
        monthly_limit=100,
        include_suggestion=True,
    )

    assert budget["days_in_month"] == 31
    assert budget["remaining"] == 80
    assert budget["monthly_budget_consistency"] == "exceeds_monthly_budget"
    assert budget["monthly_usage_status"] == "within_budget"
    assert budget["suggested_daily_limit"] == 3


def test_monthly_usage_warning_is_independent_from_daily_consistency():
    budget = server._monthly_budget(
        today=server.date(2026, 7, 10),
        used=101,
        daily_limit=3,
        monthly_limit=100,
        include_suggestion=True,
    )

    assert budget["monthly_budget_consistency"] == "consistent"
    assert budget["monthly_usage_status"] == "exceeded"
    assert budget["warning"]
    assert budget["suggested_daily_limit"] == 3


def test_monthly_budget_does_not_suggest_without_request():
    budget = server._monthly_budget(
        today=server.date(2026, 2, 10),
        used=2,
        daily_limit=3,
        monthly_limit=100,
        include_suggestion=False,
    )

    assert "suggested_daily_limit" not in budget


def test_configuration_history_keeps_previous_snapshots():
    server.repository.update_config_overrides({"daily_call_limit": "5", "monthly_call_limit": "100"})
    server.repository.update_config_overrides({"daily_call_limit": "3", "monthly_call_limit": "90"})

    history = server.repository.get_config_history()

    assert len(history) == 2
    assert history[0]["overrides"]["daily_call_limit"] == "3"
    assert history[1]["overrides"]["monthly_call_limit"] == "100"


def test_counted_status_codes_can_be_configured_from_environment(monkeypatch):
    monkeypatch.setenv("BEACON_UPSTREAM_URL", "https://upstream.test")
    monkeypatch.setenv("BEACON_BEARER_TOKEN", "secret-token")
    monkeypatch.setenv("BEACON_COUNTED_STATUS_CODES", "200,201,429")
    monkeypatch.setattr(server.repository, "get_config_overrides", lambda: {})

    settings = server._load_settings()

    assert settings.counted_status_codes == (200, 201, 429)


def test_upstream_allowlist_defaults_to_environment_host(monkeypatch):
    monkeypatch.setenv("BEACON_UPSTREAM_URL", "https://upstream.test/v1")
    monkeypatch.setenv("BEACON_BEARER_TOKEN", "secret-token")
    monkeypatch.delenv("BEACON_UPSTREAM_ALLOWLIST", raising=False)
    monkeypatch.setattr(server.repository, "get_config_overrides", lambda: {})

    settings = server._load_settings()

    assert settings.upstream_allowlist == ("upstream.test",)
    with pytest.raises(ValueError):
        server._serialize_runtime_override("upstream_url", "https://attacker.test", settings)
    assert server._serialize_runtime_override("upstream_url", "https://upstream.test/other", settings) == "https://upstream.test/other"


def test_upstream_url_rejects_embedded_credentials_or_query_secrets(monkeypatch):
    monkeypatch.setenv("BEACON_UPSTREAM_URL", "https://upstream.test")
    monkeypatch.setenv("BEACON_BEARER_TOKEN", "secret-token")
    monkeypatch.setattr(server.repository, "get_config_overrides", lambda: {})
    settings = server._load_settings()

    with pytest.raises(ValueError):
        server._serialize_runtime_override("upstream_url", "https://user:pass@upstream.test", settings)
    with pytest.raises(ValueError):
        server._serialize_runtime_override("upstream_url", "https://upstream.test?api_key=secret", settings)
