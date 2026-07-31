"""Time-window helpers for reporting and budgets."""

from __future__ import annotations

from datetime import date, datetime, time as dt_time, timedelta, timezone
from zoneinfo import ZoneInfo


def period_bounds(timezone_name: str) -> tuple[str, str, str, str, date]:
    tz = ZoneInfo(timezone_name)
    now_local = datetime.now(tz)
    day_start_local = datetime.combine(now_local.date(), dt_time.min, tzinfo=tz)
    day_end_local = day_start_local + timedelta(days=1)
    month_start_local = day_start_local.replace(day=1)
    if month_start_local.month == 12:
        month_end_local = month_start_local.replace(year=month_start_local.year + 1, month=1)
    else:
        month_end_local = month_start_local.replace(month=month_start_local.month + 1)
    iso = lambda value: value.astimezone(timezone.utc).isoformat()
    return iso(day_start_local), iso(day_end_local), iso(month_start_local), iso(month_end_local), now_local.date()


def range_bounds(range_name: str) -> tuple[str | None, str | None]:
    now = datetime.now(timezone.utc)
    if range_name == "1h":
        return (now - timedelta(hours=1)).isoformat(), now.isoformat()
    if range_name == "24h":
        return (now - timedelta(hours=24)).isoformat(), now.isoformat()
    if range_name == "30d":
        return (now - timedelta(days=30)).isoformat(), now.isoformat()
    if range_name == "all":
        return None, None
    return (now - timedelta(days=7)).isoformat(), now.isoformat()
