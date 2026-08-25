"""SQLite repository for Beacon.

The repository owns schema migration, connection policy and every SQL statement.
Connections are intentionally short-lived: WAL keeps readers independent from the
single SQLite writer while avoiding a process-global connection with hidden
cross-task state.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, TypedDict

DB_PATH = Path.cwd() / "beacon.db"
_INTEGER_NOT_NULL_DEFAULT_ZERO = "INTEGER NOT NULL DEFAULT 0"
_MIDNIGHT_SUFFIX = "T00:00:00"


class ConfigChange(TypedDict):
    key: str
    before: str | None
    after: str | None


class ConfigSnapshot(TypedDict):
    id: int
    changed_at: str
    overrides: dict[str, str]
    changes: list[ConfigChange]


@dataclass(frozen=True, slots=True)
class CallRecord:
    ts: str
    endpoint: str
    model: str | None
    input_tok: int
    output_tok: int
    duration_ms: int
    status: int
    request_id: str | None = None
    finished_at: str | None = None
    method: str = "POST"
    provider: str | None = None
    cache_read_tok: int = 0
    cache_write_tok: int = 0
    outcome: str = "completed"
    error_type: str | None = None
    stream: bool = False
    request_bytes: int = 0
    response_bytes: int = 0
    estimated_cost: float = 0.0

SCHEMA = """
CREATE TABLE IF NOT EXISTS calls (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    ts              TEXT    NOT NULL,
    endpoint        TEXT    NOT NULL,
    model           TEXT,
    input_tok       INTEGER DEFAULT 0,
    output_tok      INTEGER DEFAULT 0,
    duration_ms     INTEGER NOT NULL,
    status          INTEGER NOT NULL,
    request_id      TEXT,
    finished_at     TEXT,
    method          TEXT    NOT NULL DEFAULT 'POST',
    provider        TEXT,
    cache_read_tok  INTEGER NOT NULL DEFAULT 0,
    cache_write_tok INTEGER NOT NULL DEFAULT 0,
    outcome         TEXT    NOT NULL DEFAULT 'completed',
    error_type      TEXT,
    stream          INTEGER NOT NULL DEFAULT 0,
    request_bytes   INTEGER NOT NULL DEFAULT 0,
    response_bytes  INTEGER NOT NULL DEFAULT 0,
    estimated_cost  REAL    NOT NULL DEFAULT 0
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

_CALL_MIGRATIONS: dict[str, str] = {
    "request_id": "TEXT",
    "finished_at": "TEXT",
    "method": "TEXT NOT NULL DEFAULT 'POST'",
    "provider": "TEXT",
    "cache_read_tok": _INTEGER_NOT_NULL_DEFAULT_ZERO,
    "cache_write_tok": _INTEGER_NOT_NULL_DEFAULT_ZERO,
    "outcome": "TEXT NOT NULL DEFAULT 'completed'",
    "error_type": "TEXT",
    "stream": _INTEGER_NOT_NULL_DEFAULT_ZERO,
    "request_bytes": _INTEGER_NOT_NULL_DEFAULT_ZERO,
    "response_bytes": _INTEGER_NOT_NULL_DEFAULT_ZERO,
    "estimated_cost": "REAL NOT NULL DEFAULT 0",
}


def _configured_db_path() -> Path:
    configured = os.getenv("BEACON_DB_PATH", "").strip()
    return Path(configured).expanduser() if configured else DB_PATH


def _configure_connection(conn: sqlite3.Connection, *, readonly: bool = False) -> None:
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")
    if not readonly:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")


@contextmanager
def _conn(*, readonly: bool = False) -> Iterator[sqlite3.Connection]:
    path = _configured_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if readonly and path.exists():
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5.0)
    else:
        conn = sqlite3.connect(path, timeout=5.0)
    _configure_connection(conn, readonly=readonly)
    try:
        yield conn
        if not readonly:
            conn.commit()
    finally:
        conn.close()


def init() -> None:
    """Create or migrate the database without destructive schema changes."""
    with _conn() as conn:
        conn.executescript(SCHEMA)
        existing = {row["name"] for row in conn.execute("PRAGMA table_info(calls)")}
        for column, definition in _CALL_MIGRATIONS.items():
            if column not in existing:
                conn.execute(f"ALTER TABLE calls ADD COLUMN {column} {definition}")
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_calls_request_id ON calls(request_id) WHERE request_id IS NOT NULL"
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_calls_outcome ON calls(outcome)")


def ping() -> bool:
    try:
        with _conn(readonly=True) as conn:
            return conn.execute("SELECT 1").fetchone()[0] == 1
    except sqlite3.Error:
        return False


def database_size() -> int:
    path = _configured_db_path()
    return path.stat().st_size if path.exists() else 0


def insert_call(call: CallRecord) -> None:
    with _conn() as conn:
        conn.execute(
            """INSERT INTO calls (
                   ts, endpoint, model, input_tok, output_tok, duration_ms, status,
                   request_id, finished_at, method, provider, cache_read_tok,
                   cache_write_tok, outcome, error_type, stream, request_bytes,
                   response_bytes, estimated_cost
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                call.ts,
                call.endpoint,
                call.model,
                max(int(call.input_tok or 0), 0),
                max(int(call.output_tok or 0), 0),
                max(int(call.duration_ms or 0), 0),
                int(call.status or 0),
                call.request_id,
                call.finished_at,
                call.method.upper(),
                call.provider,
                max(int(call.cache_read_tok or 0), 0),
                max(int(call.cache_write_tok or 0), 0),
                call.outcome,
                call.error_type,
                1 if call.stream else 0,
                max(int(call.request_bytes or 0), 0),
                max(int(call.response_bytes or 0), 0),
                max(float(call.estimated_cost or 0), 0.0),
            ),
        )


def get_config_overrides() -> dict[str, str]:
    with _conn(readonly=True) as conn:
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


def get_config_history(limit: int = 25) -> list[ConfigSnapshot]:
    with _conn(readonly=True) as conn:
        rows = conn.execute(
            """SELECT id, changed_at, overrides FROM app_config_history
               ORDER BY id DESC LIMIT ?""",
            (max(1, min(limit, 100)),),
        ).fetchall()
    snapshots: list[ConfigSnapshot] = []
    for row in rows:
        overrides: dict[str, str] = json.loads(row["overrides"])
        snapshots.append({"id": row["id"], "changed_at": row["changed_at"], "overrides": overrides, "changes": []})
    for index, item in enumerate(snapshots):
        older = snapshots[index + 1]["overrides"] if index + 1 < len(snapshots) else {}
        current = item["overrides"]
        keys = sorted(set(older) | set(current))
        item["changes"] = [
            {"key": key, "before": older.get(key), "after": current.get(key)}
            for key in keys
            if older.get(key) != current.get(key)
        ]
    return snapshots


def restore_config_history(history_id: int) -> dict[str, str]:
    with _conn() as conn:
        row = conn.execute(
            "SELECT overrides FROM app_config_history WHERE id = ?", (history_id,)
        ).fetchone()
        if row is None:
            raise KeyError(history_id)
        values: dict[str, str] = json.loads(row["overrides"])
        conn.execute("DELETE FROM app_config")
        conn.executemany(
            "INSERT INTO app_config(key, value) VALUES (?, ?)", values.items()
        )
        conn.execute(
            "INSERT INTO app_config_history(changed_at, overrides) VALUES (?, ?)",
            (datetime.now(timezone.utc).isoformat(), json.dumps(values, sort_keys=True)),
        )
        return values


def _counted_status_clause(
    counted_status_codes: tuple[int, ...] | None,
    *,
    include_outcome: bool = True,
) -> tuple[str, list[int]]:
    if counted_status_codes is None:
        status_clause = "status >= 200 AND status < 300"
        params: list[int] = []
    elif not counted_status_codes:
        status_clause = "0"
        params = []
    else:
        placeholders = ", ".join("?" for _ in counted_status_codes)
        status_clause = f"status IN ({placeholders})"
        params = list(counted_status_codes)
    if include_outcome:
        status_clause = f"({status_clause}) AND outcome = 'completed'"
    return status_clause, params


def _stats_select(status_clause: str) -> str:
    return f"""SELECT
        COUNT(*) AS total,
        SUM(CASE WHEN status >= 200 AND status < 300 AND outcome = 'completed' THEN 1 ELSE 0 END) AS successful,
        SUM(CASE WHEN {status_clause} THEN 1 ELSE 0 END) AS counted,
        COALESCE(SUM(input_tok), 0) AS total_in,
        COALESCE(SUM(cache_read_tok), 0) AS cache_read,
        COALESCE(SUM(cache_write_tok), 0) AS cache_write,
        COALESCE(SUM(output_tok), 0) AS total_out,
        COALESCE(AVG(duration_ms), 0) AS avg_ms,
        SUM(CASE WHEN status >= 400 OR outcome != 'completed' THEN 1 ELSE 0 END) AS errors,
        COALESCE(SUM(estimated_cost), 0) AS estimated_cost
    FROM calls"""


def query_stats_alltime(counted_status_codes: tuple[int, ...] | None = None) -> sqlite3.Row:
    status_clause, params = _counted_status_clause(counted_status_codes)
    with _conn(readonly=True) as conn:
        return conn.execute(_stats_select(status_clause), params).fetchone()


def query_stats_range(
    date_from: str | None,
    date_to: str | None,
    counted_status_codes: tuple[int, ...] | None = None,
) -> sqlite3.Row:
    status_clause, status_params = _counted_status_clause(counted_status_codes)
    where, params = _build_where(date_from=date_from, date_to=date_to, inclusive_date_to=False)
    with _conn(readonly=True) as conn:
        return conn.execute(
            _stats_select(status_clause) + f" {where}", status_params + params
        ).fetchone()


def query_stats_today(today_prefix: str, counted_status_codes: tuple[int, ...] | None = None) -> sqlite3.Row:
    return query_stats_range(today_prefix + _MIDNIGHT_SUFFIX, None, counted_status_codes)


def query_stats_month(month_prefix: str, counted_status_codes: tuple[int, ...] | None = None) -> sqlite3.Row:
    return query_stats_range(month_prefix + "-01" + _MIDNIGHT_SUFFIX, None, counted_status_codes)


def query_billable_count_between(
    date_from: str,
    date_to: str | None,
    counted_status_codes: tuple[int, ...] | None = None,
) -> int:
    status_clause, status_params = _counted_status_clause(counted_status_codes)
    where, params = _build_where(date_from=date_from, date_to=date_to, inclusive_date_to=False)
    with _conn(readonly=True) as conn:
        row = conn.execute(
            f"SELECT COUNT(*) AS cnt FROM calls {where} {'AND' if where else 'WHERE'} {status_clause}",
            params + status_params,
        ).fetchone()
        return int(row["cnt"] or 0)


def query_billable_count_today(today_prefix: str, counted_status_codes: tuple[int, ...] | None = None) -> int:
    return query_billable_count_between(today_prefix + _MIDNIGHT_SUFFIX, None, counted_status_codes)


def query_token_count_between(date_from: str, date_to: str | None) -> int:
    where, params = _build_where(date_from=date_from, date_to=date_to, inclusive_date_to=False)
    with _conn(readonly=True) as conn:
        row = conn.execute(
            f"SELECT COALESCE(SUM(input_tok + cache_read_tok + cache_write_tok + output_tok), 0) AS tokens FROM calls {where} {'AND' if where else 'WHERE'} outcome = 'completed'",
            params,
        ).fetchone()
        return int(row["tokens"] or 0)


def query_estimated_cost_between(date_from: str, date_to: str | None) -> float:
    where, params = _build_where(date_from=date_from, date_to=date_to, inclusive_date_to=False)
    with _conn(readonly=True) as conn:
        row = conn.execute(
            f"SELECT COALESCE(SUM(estimated_cost), 0) AS cost FROM calls {where} {'AND' if where else 'WHERE'} outcome = 'completed'",
            params,
        ).fetchone()
        return float(row["cost"] or 0.0)


def query_calls_recent(limit: int = 25) -> list[sqlite3.Row]:
    return query_calls(None, None, limit=limit)


def query_usage_by_day(
    date_from: str,
    counted_status_codes: tuple[int, ...] | None = None,
) -> list[sqlite3.Row]:
    status_clause, status_params = _counted_status_clause(counted_status_codes)
    with _conn(readonly=True) as conn:
        return conn.execute(
            f"""SELECT substr(ts, 1, 10) AS day,
                      COUNT(*) AS successful,
                      COALESCE(SUM(input_tok), 0) AS total_in,
                      COALESCE(SUM(output_tok), 0) AS total_out
               FROM calls
               WHERE ts >= ? AND {status_clause}
               GROUP BY substr(ts, 1, 10)
               ORDER BY day""",
            [date_from + _MIDNIGHT_SUFFIX] + status_params,
        ).fetchall()


def query_usage_rows(date_from: str, date_to: str | None = None) -> list[sqlite3.Row]:
    where, params = _build_where(date_from=date_from, date_to=date_to, inclusive_date_to=False)
    with _conn(readonly=True) as conn:
        return conn.execute(
            f"""SELECT ts, status, outcome, input_tok, cache_read_tok, cache_write_tok,
                       output_tok, duration_ms, estimated_cost
                FROM calls {where} ORDER BY ts""",
            params,
        ).fetchall()


def query_report(
    date_from: str | None,
    date_to: str | None,
    endpoint: str | None = None,
    model: str | None = None,
    status: int | None = None,
) -> list[sqlite3.Row]:
    where, params = _build_where(
        date_from=date_from, date_to=date_to, endpoint=endpoint, model=model, status=status
    )
    with _conn(readonly=True) as conn:
        return conn.execute(
            f"""SELECT COUNT(*) AS total,
                       COALESCE(SUM(input_tok), 0) AS total_in,
                       COALESCE(SUM(output_tok), 0) AS total_out,
                       COALESCE(AVG(duration_ms), 0) AS avg_ms,
                       SUM(CASE WHEN status >= 400 OR outcome != 'completed' THEN 1 ELSE 0 END) AS errors
                  FROM calls {where}""",
            params,
        ).fetchall()


def query_calls(
    date_from: str | None,
    date_to: str | None,
    endpoint: str | None = None,
    model: str | None = None,
    status: int | None = None,
    *,
    q: str | None = None,
    outcome: str | None = None,
    method: str | None = None,
    stream: bool | None = None,
    cursor: int | None = None,
    limit: int = 50,
) -> list[sqlite3.Row]:
    where, params = _build_where(
        date_from=date_from,
        date_to=date_to,
        endpoint=endpoint,
        model=model,
        status=status,
        q=q,
        outcome=outcome,
        method=method,
        stream=stream,
        cursor=cursor,
    )
    with _conn(readonly=True) as conn:
        return conn.execute(
            f"""SELECT id, ts, request_id, finished_at, method, endpoint, provider, model,
                       input_tok, cache_read_tok, cache_write_tok, output_tok, duration_ms,
                       status, outcome, error_type, stream, request_bytes, response_bytes,
                       estimated_cost
                  FROM calls {where}
                 ORDER BY id DESC LIMIT ?""",
            params + [max(1, min(limit, 200))],
        ).fetchall()


def query_call(request_id: str) -> sqlite3.Row | None:
    with _conn(readonly=True) as conn:
        return conn.execute(
            """SELECT id, ts, request_id, finished_at, method, endpoint, provider, model,
                      input_tok, cache_read_tok, cache_write_tok, output_tok, duration_ms,
                      status, outcome, error_type, stream, request_bytes, response_bytes,
                      estimated_cost
                 FROM calls WHERE request_id = ?""",
            (request_id,),
        ).fetchone()


def query_breakdowns(date_from: str | None, date_to: str | None, limit: int = 8) -> dict[str, list[dict[str, Any]]]:
    where, params = _build_where(date_from=date_from, date_to=date_to, inclusive_date_to=False)
    token_expr = "input_tok + cache_read_tok + cache_write_tok + output_tok"
    with _conn(readonly=True) as conn:
        models = conn.execute(
            f"""SELECT COALESCE(model, 'unknown') AS name, COUNT(*) AS calls,
                       COALESCE(SUM({token_expr}), 0) AS tokens
                  FROM calls {where} GROUP BY COALESCE(model, 'unknown')
                 ORDER BY calls DESC LIMIT ?""",
            params + [limit],
        ).fetchall()
        endpoints = conn.execute(
            f"""SELECT endpoint AS name, COUNT(*) AS calls,
                       COALESCE(SUM({token_expr}), 0) AS tokens
                  FROM calls {where} GROUP BY endpoint
                 ORDER BY calls DESC LIMIT ?""",
            params + [limit],
        ).fetchall()
    return {
        "models": [dict(row) for row in models],
        "endpoints": [dict(row) for row in endpoints],
    }


def query_latency_values(date_from: str | None, date_to: str | None, limit: int = 10000) -> list[int]:
    where, params = _build_where(date_from=date_from, date_to=date_to, inclusive_date_to=False)
    with _conn(readonly=True) as conn:
        rows = conn.execute(
            f"SELECT duration_ms FROM calls {where} ORDER BY id DESC LIMIT ?",
            params + [max(1, limit)],
        ).fetchall()
        return [int(row["duration_ms"]) for row in rows]


def query_recent_health() -> sqlite3.Row | None:
    with _conn(readonly=True) as conn:
        return conn.execute(
            """SELECT ts, finished_at, status, outcome, error_type, duration_ms
                 FROM calls ORDER BY id DESC LIMIT 1"""
        ).fetchone()


def delete_calls_before(iso_timestamp: str) -> int:
    with _conn() as conn:
        cursor = conn.execute("DELETE FROM calls WHERE ts < ?", (iso_timestamp,))
        return max(cursor.rowcount, 0)


def delete_all_calls() -> int:
    with _conn() as conn:
        cursor = conn.execute("DELETE FROM calls")
        return max(cursor.rowcount, 0)


def backup_to(destination: Path) -> Path:
    """Create a transactionally consistent online SQLite backup."""
    destination = destination.expanduser().resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    source_path = _configured_db_path()
    if not source_path.exists():
        init()
    with _conn(readonly=True) as source:
        target = sqlite3.connect(destination)
        try:
            source.backup(target)
            target.commit()
        finally:
            target.close()
    return destination


def replace_from(source: Path) -> None:
    """Replace the database from a validated Beacon SQLite file.

    The caller is responsible for serializing imports with request processing.
    """
    source = source.expanduser().resolve()
    if not source.exists():
        raise FileNotFoundError(source)
    probe = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    try:
        tables = {row[0] for row in probe.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"calls", "app_config", "app_config_history"}.issubset(tables):
            raise ValueError("The uploaded file is not a Beacon database")
        check = probe.execute("PRAGMA quick_check").fetchone()
        if check is None or check[0] != "ok":
            raise ValueError("The uploaded Beacon database failed SQLite integrity validation")
    finally:
        probe.close()
    destination = _configured_db_path()
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(destination.suffix + ".import")
    shutil.copy2(source, temporary)
    os.replace(temporary, destination)
    for suffix in ("-wal", "-shm"):
        Path(str(destination) + suffix).unlink(missing_ok=True)
    init()


def _append_filter(
    clauses: list[str],
    params: list[Any],
    clause: str,
    *values: Any,
    enabled: bool,
) -> None:
    if enabled:
        clauses.append(clause)
        params.extend(values)


def _build_where(
    *,
    date_from: str | None = None,
    date_to: str | None = None,
    endpoint: str | None = None,
    model: str | None = None,
    status: int | None = None,
    q: str | None = None,
    outcome: str | None = None,
    method: str | None = None,
    stream: bool | None = None,
    cursor: int | None = None,
    inclusive_date_to: bool = True,
) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    date_to_value = date_to + "T23:59:59" if date_to and inclusive_date_to and "T" not in date_to else date_to
    needle = f"%{q}%"
    _append_filter(clauses, params, "ts >= ?", date_from, enabled=bool(date_from))
    _append_filter(clauses, params, "ts <= ?" if inclusive_date_to else "ts < ?", date_to_value, enabled=bool(date_to))
    _append_filter(clauses, params, "endpoint = ?", endpoint, enabled=bool(endpoint))
    _append_filter(clauses, params, "model = ?", model, enabled=bool(model))
    _append_filter(clauses, params, "status = ?", status, enabled=status is not None)
    _append_filter(
        clauses,
        params,
        "(endpoint LIKE ? OR model LIKE ? OR request_id LIKE ? OR error_type LIKE ?)",
        needle,
        needle,
        needle,
        needle,
        enabled=bool(q),
    )
    _append_filter(clauses, params, "outcome = ?", outcome, enabled=bool(outcome))
    _append_filter(clauses, params, "method = ?", method.upper() if method else method, enabled=bool(method))
    _append_filter(clauses, params, "stream = ?", 1 if stream else 0, enabled=stream is not None)
    _append_filter(clauses, params, "id < ?", cursor, enabled=cursor is not None)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    return where, params
