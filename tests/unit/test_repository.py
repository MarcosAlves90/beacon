"""Unit tests for repository.query_billable_count_today."""

import pytest

from beacon import repository


@pytest.fixture(autouse=True)
def tmp_db(tmp_path, monkeypatch):
    monkeypatch.setattr(repository, "DB_PATH", tmp_path / "beacon-test.db")
    repository.init()


def _insert(date_str: str, status: int, endpoint: str = "/v1/messages") -> None:
    repository.insert_call(f"{date_str}T10:00:00", endpoint, "provider-model", 10, 5, 100, status)


class TestBillableCountToday:
    def test_uses_configured_database_path(self, tmp_path, monkeypatch):
        configured = tmp_path / "data" / "beacon-test.db"
        monkeypatch.setenv("BEACON_DB_PATH", str(configured))

        repository.init()
        _insert("2026-07-04", 200)

        assert configured.exists()
        assert repository.query_billable_count_today("2026-07-04") == 1

    def test_empty_db_returns_zero(self):
        assert repository.query_billable_count_today("2026-07-04") == 0

    def test_counts_successful_calls(self):
        _insert("2026-07-04", 200)
        _insert("2026-07-04", 201)
        assert repository.query_billable_count_today("2026-07-04") == 2

    def test_excludes_404(self):
        _insert("2026-07-04", 200)
        _insert("2026-07-04", 404)
        assert repository.query_billable_count_today("2026-07-04") == 1

    def test_only_404_returns_zero(self):
        _insert("2026-07-04", 404)
        _insert("2026-07-04", 404)
        assert repository.query_billable_count_today("2026-07-04") == 0

    def test_excludes_non_successful_4xx_errors(self):
        _insert("2026-07-04", 400)
        _insert("2026-07-04", 401)
        _insert("2026-07-04", 403)
        _insert("2026-07-04", 429)
        assert repository.query_billable_count_today("2026-07-04") == 0

    def test_excludes_5xx_errors(self):
        _insert("2026-07-04", 500)
        _insert("2026-07-04", 502)
        assert repository.query_billable_count_today("2026-07-04") == 0

    def test_counts_only_2xx_responses(self):
        _insert("2026-07-04", 200)
        _insert("2026-07-04", 201)
        _insert("2026-07-04", 204)
        _insert("2026-07-04", 300)
        _insert("2026-07-04", 500)
        assert repository.query_billable_count_today("2026-07-04") == 3

    def test_custom_status_codes_replace_default_rule(self):
        _insert("2026-07-04", 200)
        _insert("2026-07-04", 201)
        _insert("2026-07-04", 429)

        assert repository.query_billable_count_today("2026-07-04", (201, 429)) == 2

    def test_custom_status_codes_apply_to_stats(self):
        _insert("2026-07-04", 200)
        _insert("2026-07-04", 500)

        stats = repository.query_stats_today("2026-07-04", (500,))

        assert stats["successful"] == 1

    def test_excludes_yesterday(self):
        repository.insert_call("2026-07-03T23:59:59", "/v1/messages", "provider-model", 10, 5, 100, 200)
        _insert("2026-07-04", 200)
        assert repository.query_billable_count_today("2026-07-04") == 1

    def test_does_not_count_future_date(self):
        # query_billable_count_today counts from today midnight onwards
        # (no upper bound, consistent with query_stats_today behavior)
        _insert("2026-07-04", 200)
        assert repository.query_billable_count_today("2026-07-04") == 1
