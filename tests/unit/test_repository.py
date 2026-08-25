import sqlite3

import pytest

from beacon import repository


@pytest.fixture(autouse=True)
def tmp_db(tmp_path, monkeypatch):
    monkeypatch.setattr(repository, "DB_PATH", tmp_path / "beacon-test.db")
    monkeypatch.delenv("BEACON_DB_PATH", raising=False)
    repository.init()


def _insert(date_str: str, status: int, **kwargs) -> None:
    repository.insert_call(
        repository.CallRecord(
            f"{date_str}T10:00:00+00:00", "/v1/messages", "provider-model", 10, 5, 100, status, **kwargs
        )
    )


def test_database_uses_wal_and_busy_timeout():
    with repository._conn() as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000


def test_migrates_legacy_calls_table_without_data_loss(tmp_path, monkeypatch):
    path = tmp_path / "legacy.db"
    monkeypatch.setattr(repository, "DB_PATH", path)
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE calls (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, endpoint TEXT NOT NULL, model TEXT, input_tok INTEGER DEFAULT 0, output_tok INTEGER DEFAULT 0, duration_ms INTEGER NOT NULL, status INTEGER NOT NULL)")
    conn.execute("CREATE TABLE app_config (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    conn.execute("CREATE TABLE app_config_history (id INTEGER PRIMARY KEY AUTOINCREMENT, changed_at TEXT NOT NULL, overrides TEXT NOT NULL)")
    conn.execute("INSERT INTO calls(ts, endpoint, model, input_tok, output_tok, duration_ms, status) VALUES ('2026-01-01T00:00:00+00:00','/v1/messages','m',1,2,3,200)")
    conn.commit(); conn.close()

    repository.init()
    row = repository.query_calls_recent(1)[0]

    assert row["model"] == "m"
    assert row["outcome"] == "completed"
    assert row["method"] == "POST"


def test_billable_count_requires_configured_status_and_completed_outcome():
    _insert("2026-07-04", 200, outcome="completed")
    _insert("2026-07-04", 201, outcome="completed")
    _insert("2026-07-04", 200, outcome="upstream_interrupted")
    _insert("2026-07-04", 404, outcome="completed")

    assert repository.query_billable_count_today("2026-07-04") == 2
    assert repository.query_billable_count_today("2026-07-04", (201, 404)) == 2


def test_token_budget_counts_cache_tokens():
    _insert("2026-07-04", 200, cache_read_tok=7, cache_write_tok=8)
    assert repository.query_token_count_between("2026-07-04T00:00:00+00:00", "2026-07-05T00:00:00+00:00") == 30


def test_server_side_search_pagination_and_outcome_filters():
    for index in range(4):
        repository.insert_call(
            repository.CallRecord(
                f"2026-07-04T10:0{index}:00+00:00", f"/v1/{index}", "target" if index == 2 else "other", 1, 1, 10, 200,
                request_id=f"r{index}", outcome="completed" if index != 3 else "client_disconnected",
            )
        )
    searched = repository.query_calls(None, None, q="target")
    assert [row["request_id"] for row in searched] == ["r2"]
    first_page = repository.query_calls(None, None, limit=2)
    second_page = repository.query_calls(None, None, cursor=first_page[-1]["id"], limit=2)
    assert {row["request_id"] for row in first_page}.isdisjoint({row["request_id"] for row in second_page})
    assert repository.query_calls(None, None, outcome="client_disconnected")[0]["request_id"] == "r3"


def test_online_backup_round_trip(tmp_path, monkeypatch):
    _insert("2026-07-04", 200, request_id="backup-row")
    destination = tmp_path / "backup.db"
    repository.backup_to(destination)
    monkeypatch.setattr(repository, "DB_PATH", tmp_path / "restored.db")
    repository.replace_from(destination)
    assert repository.query_calls_recent(1)[0]["request_id"] == "backup-row"


def test_configuration_history_exposes_diffs_and_restore():
    repository.update_config_overrides({"daily_call_limit": "5"})
    repository.update_config_overrides({"daily_call_limit": "3", "reporting_timezone": "UTC"})
    history = repository.get_config_history()
    assert history[0]["changes"]
    old_id = history[1]["id"]
    restored = repository.restore_config_history(old_id)
    assert restored == {"daily_call_limit": "5"}


def test_estimated_cost_budget_sums_only_completed_calls():
    _insert("2026-07-04", 200, estimated_cost=1.25, outcome="completed")
    _insert("2026-07-04", 200, estimated_cost=8.0, outcome="upstream_interrupted")
    assert repository.query_estimated_cost_between(
        "2026-07-04T00:00:00+00:00", "2026-07-05T00:00:00+00:00"
    ) == pytest.approx(1.25)


def test_success_metric_is_independent_from_custom_budget_status_rule():
    _insert("2026-07-04", 200, outcome="completed")
    _insert("2026-07-04", 429, outcome="completed")
    stats = repository.query_stats_range("2026-07-04T00:00:00+00:00", "2026-07-05T00:00:00+00:00", (429,))
    assert stats["successful"] == 1
    assert stats["counted"] == 1
