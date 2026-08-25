"""Budget projection and atomic in-process request reservations."""

from __future__ import annotations

import asyncio
from calendar import monthrange
from datetime import date
from typing import NotRequired, TypedDict

from . import repository
from .periods import period_bounds
from .settings import Settings


class MonthlyBudget(TypedDict):
    limit: int | None
    used: int
    remaining: int | None
    days_in_month: int
    days_elapsed: int
    days_remaining: int
    daily_limit: int | None
    daily_limit_valid: bool
    daily_limit_validation: str
    monthly_budget_consistency: str
    monthly_usage_status: str
    daily_limit_status: str
    warning: NotRequired[str]
    suggested_daily_limit: NotRequired[int]
    suggestion_explanation: NotRequired[str]


class BudgetGuard:
    """Serialize quota reservations for one Beacon process.

    SQLite remains the source of completed usage while reservations close the
    check-then-forward race between concurrent requests in this process.
    """

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._reservations = 0

    async def reserve(self, settings: Settings) -> tuple[bool, str | None]:
        if not settings.daily_call_limit_blocking:
            return True, None
        day_start, day_end, month_start, month_end, _ = period_bounds(settings.reporting_timezone)
        async with self._lock:
            calls = await asyncio.to_thread(
                repository.query_billable_count_between,
                day_start,
                day_end,
                settings.counted_status_codes,
            )
            if settings.daily_call_limit is not None and calls + self._reservations >= settings.daily_call_limit:
                return False, f"Daily call limit of {settings.daily_call_limit} reached."
            monthly_calls = await asyncio.to_thread(
                repository.query_billable_count_between,
                month_start,
                month_end,
                settings.counted_status_codes,
            )
            if settings.monthly_call_limit is not None and monthly_calls + self._reservations >= settings.monthly_call_limit:
                return False, f"Monthly call limit of {settings.monthly_call_limit} reached."
            daily_tokens = await asyncio.to_thread(repository.query_token_count_between, day_start, day_end)
            if settings.daily_token_limit is not None and daily_tokens >= settings.daily_token_limit:
                return False, f"Daily token limit of {settings.daily_token_limit} reached."
            monthly_tokens = await asyncio.to_thread(repository.query_token_count_between, month_start, month_end)
            if settings.monthly_token_limit is not None and monthly_tokens >= settings.monthly_token_limit:
                return False, f"Monthly token limit of {settings.monthly_token_limit} reached."
            monthly_cost = await asyncio.to_thread(repository.query_estimated_cost_between, month_start, month_end)
            if settings.monthly_cost_limit is not None and monthly_cost >= settings.monthly_cost_limit:
                return False, f"Monthly estimated cost limit of {settings.monthly_cost_limit:g} reached."
            self._reservations += 1
            return True, None

    async def release(self) -> None:
        async with self._lock:
            self._reservations = max(self._reservations - 1, 0)


def monthly_budget(
    *,
    today: date,
    used: int,
    daily_limit: int | None,
    monthly_limit: int | None,
    include_suggestion: bool = False,
) -> MonthlyBudget:
    days_in_month = monthrange(today.year, today.month)[1]
    days_remaining = max(days_in_month - today.day, 0)
    remaining = max(monthly_limit - used, 0) if monthly_limit is not None else None
    daily_validation = "not_configured" if daily_limit is None else "valid"
    if monthly_limit is None or daily_limit is None:
        consistency = "not_configured"
    elif daily_limit * days_in_month <= monthly_limit:
        consistency = "consistent"
    else:
        consistency = "exceeds_monthly_budget"
    if monthly_limit is None:
        usage_status = "not_configured"
    elif used > monthly_limit:
        usage_status = "exceeded"
    elif used == monthly_limit:
        usage_status = "at_limit"
    else:
        usage_status = "within_budget"
    result: MonthlyBudget = {
        "limit": monthly_limit,
        "used": used,
        "remaining": remaining,
        "days_in_month": days_in_month,
        "days_elapsed": today.day,
        "days_remaining": days_remaining,
        "daily_limit": daily_limit,
        "daily_limit_valid": daily_limit is None or daily_limit >= 0,
        "daily_limit_validation": daily_validation,
        "monthly_budget_consistency": consistency,
        "monthly_usage_status": usage_status,
        "daily_limit_status": consistency,
    }
    if usage_status == "exceeded":
        result["warning"] = "Monthly budget exceeded by current usage."
    if include_suggestion and monthly_limit is not None:
        suggested = monthly_limit // days_in_month
        result["suggested_daily_limit"] = suggested
        result["suggestion_explanation"] = (
            f"{monthly_limit} / {days_in_month} calendar days = {suggested}; zero is valid."
        )
    return result
