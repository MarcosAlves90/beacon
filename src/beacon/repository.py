"""Repository layer — all SQLite access lives here."""

from __future__ import annotations

import os
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

DB_PATH = Path.cwd() / "beacon.db"


def _counted_status_clause(
    counted_status_codes: tuple[int, ...] | None,
) -> tuple[str, list[int]]:
    if counted_status_codes is None:
        return "status >= 200 AND status < 300", []
    if not counted_status_codes:
        return "0", []
    placeholders = ", ".join("?" for _ in counted_status_codes)
    return f"status IN ({placeholders})", list(counted_status_codes)


def _configured_db_path() -> Path:
    configured = os.getenv("BEACON_DB_PATH", "").strip()
    return Path(configured).expanduser() if configured else DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS calls (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT    NOT NULL,
    endpoint    TEXT    NOT NULL,
    model       TEXT,
    input_tok   INTEGER DEFAULT 0,
    output_tok  INTEGER DEFAULT 0,
    duration_ms INTEGER NOT NULL,
    status      INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_calls_ts ON calls(ts);
CREATE INDEX IF NOT EXISTS idx_calls_endpoint ON calls(endpoint);
CREATE INDEX IF NOT EXISTS idx_calls_model ON calls(model);
CREATE INDEX IF NOT EXISTS idx_calls_status ON calls(status);

CREATE TABLE IF NOT EXISTS app_config (
    key         TEXT PRIMARY KEY,
    value       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS app_config_history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    changed_at  TEXT NOT NULL,
    overrides   TEXT NOT NULL
);
"""


def init() -> None:
    with _conn() as conn:
        conn.executescript(SCHEMA)


@contextmanager
def _conn():
    path = _configured_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def insert_call(
    ts: str,
    endpoint: str,
    model: str | None,
    input_tok: int,
    output_tok: int,
    duration_ms: int,
    status: int,
) -> None:
    with _conn() as conn:
        conn.execute(
            """INSERT INTO calls
               (ts, endpoint, model, input_tok, output_tok, duration_ms, status)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (ts, endpoint, model, input_tok, output_tok, duration_ms, status),
        )


def get_config_overrides() -> dict[str, str]:
    with _conn() as conn:
        rows = conn.execute("SELECT key, value FROM app_config ORDER BY key").fetchall()
        return {row["key"]: row["value"] for row in rows}


def update_config_overrides(values: dict[str, str | None]) -> None:
    with _conn() as conn:
        for key, value in values.items():
            if value is None:
                conn.execute("DELETE FROM app_config WHERE key = ?", (key,))
            else:
                conn.execute(
                    """INSERT INTO app_config(key, value) VALUES (?, ?)
                       ON CONFLICT(key) DO UPDATE SET value = excluded.value""",
                    (key, value),
                )
        snapshot = conn.execute("SELECT key, value FROM app_config ORDER BY key").fetchall()
        conn.execute(
            "INSERT INTO app_config_history(changed_at, overrides) VALUES (?, ?)",
            (
                datetime.now(timezone.utc).isoformat(),
                json.dumps({row["key"]: row["value"] for row in snapshot}, sort_keys=True),
            ),
        )


def get_config_history(limit: int = 10) -> list[dict[str, object]]:
    with _conn() as conn:
        rows = conn.execute(
            """SELECT changed_at, overrides FROM app_config_history
               ORDER BY id DESC LIMIT ?""",
            (max(1, min(limit, 100)),),
        ).fetchall()
        return [
            {"changed_at": row["changed_at"], "overrides": json.loads(row["overrides"])}
            for row in rows
        ]


def query_stats_alltime(
    counted_status_codes: tuple[int, ...] | None = None,
) -> sqlite3.Row:
    status_clause, status_params = _counted_status_clause(counted_status_codes)
    with _conn() as conn:
        return conn.execute(
            """SELECT
                COUNT(*)                                        AS total,
                SUM(CASE WHEN """ + status_clause + """ THEN 1 ELSE 0 END) AS successful,
                SUM(input_tok)                                  AS total_in,
                SUM(output_tok)                                 AS total_out,
                AVG(duration_ms)                                AS avg_ms,
                SUM(CASE WHEN status >= 400 THEN 1 ELSE 0 END) AS errors
               FROM calls""",
            status_params,
        ).fetchone()


def query_stats_today(
    today_prefix: str,
    counted_status_codes: tuple[int, ...] | None = None,
) -> sqlite3.Row:
    """today_prefix e.g. '2026-06-28'"""
    status_clause, status_params = _counted_status_clause(counted_status_codes)
    with _conn() as conn:
        return conn.execute(
            """SELECT
                COUNT(*)                                        AS total,
                SUM(CASE WHEN """ + status_clause + """ THEN 1 ELSE 0 END) AS successful,
                SUM(input_tok)                                  AS total_in,
                SUM(output_tok)                                 AS total_out,
                AVG(duration_ms)                                AS avg_ms,
                SUM(CASE WHEN status >= 400 THEN 1 ELSE 0 END) AS errors
               FROM calls
               WHERE ts >= ?""",
            status_params + [today_prefix + "T00:00:00"],
        ).fetchone()


def query_billable_count_today(
    today_prefix: str,
    counted_status_codes: tuple[int, ...] | None = None,
) -> int:
    """Count today's successful upstream executions used by the daily limit."""
    status_clause, status_params = _counted_status_clause(counted_status_codes)
    with _conn() as conn:
        row = conn.execute(
            """SELECT COUNT(*) AS cnt FROM calls
               WHERE ts >= ? AND """ + status_clause,
            [today_prefix + "T00:00:00"] + status_params,
        ).fetchone()
        return row["cnt"] or 0


def query_stats_month(
    month_prefix: str,
    counted_status_codes: tuple[int, ...] | None = None,
) -> sqlite3.Row:
    """month_prefix e.g. '2026-07'"""
    status_clause, status_params = _counted_status_clause(counted_status_codes)
    with _conn() as conn:
        return conn.execute(
            """SELECT
                COUNT(*)                                        AS total,
                SUM(CASE WHEN """ + status_clause + """ THEN 1 ELSE 0 END) AS successful,
                SUM(input_tok)                                  AS total_in,
                SUM(output_tok)                                 AS total_out,
                AVG(duration_ms)                                AS avg_ms,
                SUM(CASE WHEN status >= 400 THEN 1 ELSE 0 END) AS errors
               FROM calls
               WHERE ts >= ?""",
            status_params + [month_prefix + "-01T00:00:00"],
        ).fetchone()


def query_calls_recent(limit: int = 25) -> list[sqlite3.Row]:
    with _conn() as conn:
        return conn.execute(
            """SELECT ts, endpoint, model, input_tok, output_tok, duration_ms, status
               FROM calls
               ORDER BY ts DESC
               LIMIT ?""",
            (limit,),
        ).fetchall()


def query_usage_by_day(
    date_from: str,
    counted_status_codes: tuple[int, ...] | None = None,
) -> list[sqlite3.Row]:
    """Return successful usage grouped by UTC calendar day."""
    status_clause, status_params = _counted_status_clause(counted_status_codes)
    with _conn() as conn:
        return conn.execute(
            """SELECT substr(ts, 1, 10) AS day,
                      COUNT(*) AS successful,
                      SUM(input_tok) AS total_in,
                      SUM(output_tok) AS total_out
               FROM calls
               WHERE ts >= ? AND """ + status_clause + """
               GROUP BY substr(ts, 1, 10)
               ORDER BY day""",
            [date_from + "T00:00:00"] + status_params,
        ).fetchall()


def query_report(
    date_from: str | None,
    date_to: str | None,
    endpoint: str | None = None,
    model: str | None = None,
    status: int | None = None,
) -> list[sqlite3.Row]:
    where, params = _build_where(
        date_from=date_from,
        date_to=date_to,
        endpoint=endpoint,
        model=model,
        status=status,
    )
    with _conn() as conn:
        return conn.execute(
            f"""SELECT
                    COUNT(*)            AS total,
                    SUM(input_tok)      AS total_in,
                    SUM(output_tok)     AS total_out,
                    AVG(duration_ms)    AS avg_ms,
                    SUM(CASE WHEN status >= 400 THEN 1 ELSE 0 END) AS errors
                FROM calls {where}""",
            params,
        ).fetchall()


def query_calls(
    date_from: str | None,
    date_to: str | None,
    endpoint: str | None = None,
    model: str | None = None,
    status: int | None = None,
) -> list[sqlite3.Row]:
    where, params = _build_where(
        date_from=date_from,
        date_to=date_to,
        endpoint=endpoint,
        model=model,
        status=status,
    )
    with _conn() as conn:
        return conn.execute(
            f"SELECT ts, endpoint, model, input_tok, output_tok, duration_ms, status FROM calls {where} ORDER BY ts DESC LIMIT 50",
            params,
        ).fetchall()


def _build_where(
    *,
    date_from: str | None = None,
    date_to: str | None = None,
    endpoint: str | None = None,
    model: str | None = None,
    status: int | None = None,
) -> tuple[str, list]:
    clauses = []
    params: list = []
    if date_from:
        clauses.append("ts >= ?")
        params.append(date_from)
    if date_to:
        clauses.append("ts <= ?")
        params.append(date_to + "T23:59:59")
    if endpoint:
        clauses.append("endpoint = ?")
        params.append(endpoint)
    if model:
        clauses.append("model = ?")
        params.append(model)
    if status is not None:
        clauses.append("status = ?")
        params.append(status)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    return where, params
