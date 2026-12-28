"""Data that usage and billing do not depend on.

Every request here may fail. That leaves its own sensors unknown and nothing else:
it never fails the update and never signs in.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from .api import APSApiError, APSUsageAPI, APSUsageData
from .billing import ARIZONA, flag, minute_of_day, number, parse_date
from .const import OPTIONAL_REFRESH, OPTIONAL_RETRY

_LOGGER = logging.getLogger(__name__)

BILL_HISTORY = timedelta(days=730)
YEAR = timedelta(days=365)
# Meter reads move by some days, so "a year ago" is the bill closest to that date.
YEAR_AGO_TOLERANCE = timedelta(days=15)


class _Disagrees(APSApiError):
    """APS answered, but the answer does not fit the other data."""


def peak_start(rows: list[Any], asked: date, expected: date) -> datetime:
    """Return the hour of the cycle's peak, if APS has it on the calculated date."""
    found = [
        row
        for row in rows
        if isinstance(row, dict) and parse_date(row.get("billingDate")) == asked
    ]
    if len(found) != 1:
        raise APSApiError("no single demand peak for the cycle")
    day = parse_date(found[0].get("peakDemandDate"))
    minute = minute_of_day(found[0].get("peakDemandTime"))
    if day is None or minute is None:
        raise APSApiError("unreadable time of the demand peak")
    if day != expected:
        raise _Disagrees("demand peak is on another date than the daily readings")
    return datetime.combine(day, time(*divmod(minute, 60)), ARIZONA)


def _by(key: Callable[[dict], Any], rows: list[Any]) -> dict[Any, dict]:
    """Index rows, leaving out those that share a key: it is unclear which counts."""
    found: dict[Any, list[dict]] = {}
    for row in rows:
        if isinstance(row, dict) and (value := key(row)):
            found.setdefault(value, []).append(row)
    return {value: same[0] if len(same) == 1 else {} for value, same in found.items()}


def compare_bills(
    usage: list[Any], costs: list[Any], issued: date | None
) -> dict[str, Any]:
    """Return the last bill and the one a year before it.

    The cost comes from another response and is matched by bill ID.
    """
    bills = _by(lambda row: parse_date(row.get("billCycleEndDate")), usage)
    if not bills:
        return {}
    cost_by_id = _by(lambda row: row.get("billId"), costs)

    def values(end: date | None) -> tuple[float | None, float | None]:
        bill = bills[end] if end else {}
        cost = cost_by_id.get(bill.get("billID"), {})
        return number(bill.get("totalUsg")), number(cost.get("totalChargeAmt"))

    last = max(bills)
    listed = parse_date(bills[last].get("billDate")) or last
    if issued and listed < issued:
        raise _Disagrees("the latest bill is not listed yet")
    before = min(bills, key=lambda end: abs(last - YEAR - end))
    kwh, charges = values(last)
    old_kwh, old_charges = values(
        before if abs(last - YEAR - before) <= YEAR_AGO_TOLERANCE else None
    )

    def change(new: float | None, old: float | None) -> float | None:
        return None if new is None or old is None else round(new - old, 2)

    return {
        "last_bill_usage": kwh,
        "year_ago_bill_usage": old_kwh,
        "bill_usage_change": change(kwh, old_kwh),
        "year_ago_bill_charges": old_charges,
        "bill_charges_change": change(charges, old_charges),
    }


def compare_plans(comparison: dict[str, Any]) -> dict[str, Any]:
    """Return the plan with the lowest cost, and how much less it is than this one."""
    plans = comparison.get("rateComparisonList")
    if not isinstance(plans, list) or not all(isinstance(p, dict) for p in plans):
        raise APSApiError("no readable rate plans")
    if comparison.get("ineligibleReasons"):
        return {}
    current = [plan for plan in plans if flag(plan.get("isCurrentRatePlan"))]
    if len(current) != 1:
        raise APSApiError("no single current rate plan")

    def bills(plan: dict) -> int:
        details = plan.get("billDetailsList")
        return len(details) if isinstance(details, list) else 0

    # A total over fewer bills would look cheaper. The current plan comes first, so
    # that it wins a tie.
    costs = [
        (cost, plan)
        for plan in (*current, *(plan for plan in plans if plan is not current[0]))
        if bills(plan) == bills(current[0])
        and (cost := number(plan.get("totalBilledAmount"))) is not None
    ]
    if not costs or costs[0][1] is not current[0]:
        raise APSApiError("no cost for the current rate plan")
    if len(costs) < 2:
        return {}  # nothing to compare with
    lowest, plan = min(costs, key=lambda item: item[0])
    name = plan.get("rateScheduleDescription") or plan.get("rateScheduleCode")
    return {
        "lowest_cost_plan": str(name).strip()[:255] if name else None,
        "lowest_cost_plan_savings": round(costs[0][0] - lowest, 2),
    }


@dataclass
class _Cached:
    """Values that stay valid as long as the key is the same."""

    key: tuple
    due: datetime
    values: dict[str, Any] = field(default_factory=dict)


class APSOptionalData:
    """Fetches optional data, most of it about once a day."""

    def __init__(self, api: APSUsageAPI) -> None:
        self.api = api
        self._cache: dict[str, _Cached] = {}

    async def async_update(
        self, usage: APSUsageData, financial: dict[str, Any]
    ) -> dict[str, Any]:
        """Return the values that are known. Never raises for a failed request."""
        service = (usage.account_id, usage.sa_id, usage.sp_id)
        peak = financial.get("cycle_peak_date"), financial.get("cycle_peak_demand")
        issued = financial.get("bill_date")
        found = await asyncio.gather(
            self._daily(
                "demand peak",
                (*service, usage.cycle_start, *peak),
                lambda: self._peak(usage, peak[0]),
            ),
            self._daily(
                "past bills", (*service, issued), lambda: self._bills(usage, issued)
            ),
            self._daily(
                "rate comparison",
                (*service, issued, financial.get("rate_plan")),
                self._plans,
            ),
        )
        return {key: value for values in found for key, value in values.items()}

    async def _daily(
        self,
        name: str,
        key: tuple,
        fetch: Callable[[], Awaitable[dict[str, Any]]],
    ) -> dict[str, Any]:
        """Fetch once a day, or at once if the key changes.

        The key holds what the values depend on, so after a failure the earlier ones
        are only kept while they still apply.
        """
        now = datetime.now(UTC)
        cached = self._cache.get(name)
        if cached is None or cached.key != key:
            cached = self._cache[name] = _Cached(key, now)
        if now >= cached.due:
            try:
                cached.values = await fetch()
                cached.due = now + OPTIONAL_REFRESH
            except Exception as err:  # noqa: BLE001
                if isinstance(err, _Disagrees):
                    cached.values = {}
                cached.due = now + OPTIONAL_RETRY
                _log_failure(name, err)
        return cached.values

    async def _peak(self, usage: APSUsageData, day: date | None) -> dict[str, Any]:
        yesterday = usage.today - timedelta(days=1)
        # The start of the cycle is also the end of the one before, so APS would
        # return the earlier peak for it.
        if not day or not usage.cycle_start or yesterday <= usage.cycle_start:
            return {}
        rows = await self.api.get_peak_demand(yesterday)
        return {"cycle_peak_time": peak_start(rows, yesterday, day)}

    async def _bills(self, usage: APSUsageData, issued: date | None) -> dict[str, Any]:
        period = (usage.today - BILL_HISTORY, usage.today)
        return compare_bills(
            await self.api.get_bill_usage(*period),
            await self.api.get_bill_costs(*period),
            issued,
        )

    async def _plans(self) -> dict[str, Any]:
        return compare_plans(await self.api.get_rate_comparison())


def _log_failure(name: str, err: Exception) -> None:
    """Log our own messages only. Others can contain values from the response."""
    reason = err if isinstance(err, APSApiError) else type(err).__name__
    _LOGGER.debug("APS: No %s: %s", name, reason)
