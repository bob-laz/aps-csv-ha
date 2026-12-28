"""Data that usage and billing do not depend on.

Every request here may fail. That leaves its own sensors unknown and nothing else:
it never fails the update and never signs in.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta

from homeassistant.util import dt as dt_util

from .api import APSApiError, APSUsageAPI, APSUsageData
from .billing import (
    ARIZONA,
    flag,
    minute_of_day,
    number,
    parse_date,
    rows,
    section,
    text,
)
from .const import OPTIONAL_REFRESH, OPTIONAL_RETRY
from .models import (
    ActiveIncident,
    BillCost,
    BillUsage,
    Charges,
    FinancialData,
    OptionalValues,
    OutageResponse,
    PastIncident,
    PastIncidents,
    PeakDemand,
    Period,
    RateComparison,
    RatePlan,
)

_LOGGER = logging.getLogger(__name__)

BILL_HISTORY = timedelta(days=730)
YEAR = timedelta(days=365)
# Meter reads move by some days, so "a year ago" is the bill closest to that date.
YEAR_AGO_TOLERANCE = timedelta(days=15)

# "No incidents found", "no active incident" and the like, but not "no response from
# the incident service"
_NO_INCIDENT = re.compile(
    r"\bno(?:\s+(?!response|reply|answer|connection|access)\w+){0,3}\s+incidents?\b",
    re.IGNORECASE,
)


class _Disagrees(APSApiError):
    """APS answered, but the answer does not fit the other data."""


def peak_start(peaks: list[PeakDemand], asked: date, expected: date) -> datetime:
    """Return the hour of the cycle's peak, if APS has it on the calculated date."""
    found = [peak for peak in peaks if parse_date(peak.get("billingDate")) == asked]
    if len(found) != 1:
        raise APSApiError("no single demand peak for the cycle")
    day = parse_date(found[0].get("peakDemandDate"))
    minute = minute_of_day(found[0].get("peakDemandTime"))
    if day is None or minute is None:
        raise APSApiError("unreadable time of the demand peak")
    if day != expected:
        raise _Disagrees("demand peak is on another date than the daily readings")
    return datetime.combine(day, time(*divmod(minute, 60)), ARIZONA)


def _by[K, R](key: Callable[[R], K | None], items: list[R]) -> dict[K, R | None]:
    """Index items. None stands for those that share a key: it is unclear which counts."""
    found: dict[K, list[R]] = {}
    for item in items:
        if value := key(item):
            found.setdefault(value, []).append(item)
    return {value: same[0] if len(same) == 1 else None for value, same in found.items()}


def compare_bills(
    usage: list[BillUsage], costs: list[BillCost], issued: date | None
) -> OptionalValues:
    """Return the last bill and the one a year before it.

    The cost comes from another response and is matched by bill ID.
    """
    bills = _by(lambda row: parse_date(row.get("billCycleEndDate")), usage)
    if not bills:
        return {}
    cost_by_id = _by(lambda row: text(row.get("billId")), costs)

    def values(end: date | None) -> tuple[float | None, float | None]:
        bill = bills[end] if end else None
        if not bill:
            return None, None
        cost = cost_by_id.get(text(bill.get("billID")) or "")
        return (
            number(bill.get("totalUsg")),
            number(cost.get("totalChargeAmt")) if cost else None,
        )

    last = max(bills)
    newest = bills[last]
    listed = (parse_date(newest.get("billDate")) if newest else None) or last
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


def compare_plans(comparison: RateComparison) -> OptionalValues:
    """Return the plan with the lowest cost, and how much less it is than this one."""
    listed = comparison.get("rateComparisonList")
    plans = rows(listed, RatePlan)
    if not isinstance(listed, list) or len(plans) != len(listed):
        raise APSApiError("no readable rate plans")
    if comparison.get("ineligibleReasons"):
        return {}
    current = [plan for plan in plans if flag(plan.get("isCurrentRatePlan"))]
    if len(current) != 1:
        raise APSApiError("no single current rate plan")

    def bills(plan: RatePlan) -> int:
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


def charges_so_far(charges: Charges) -> OptionalValues:
    """Return the cost of the open cycle through yesterday, with taxes and fees."""
    # APS's website takes 0 days as "not available".
    if not number(charges.get("billingDays")) or charges.get("ineligibleReasons"):
        return {}
    return {
        "cycle_charges": number(charges.get("totalChargeAmt")),
        "cycle_daily_cost": number(charges.get("avgDailyChargeAmt")),
    }


def _no_incident(*texts: object) -> bool:
    return any(isinstance(text, str) and _NO_INCIDENT.search(text) for text in texts)


def outage_active(
    status: int, data: object, service_point: str | None, now: datetime
) -> bool:
    """Return whether APS reports an outage. Raises unless the answer is clear.

    The answer during an outage was never seen, only read about in APS's own code.
    """
    response = section(data, OutageResponse)
    if status == 400 and _no_incident(response.get("error"), response.get("message")):
        return False
    if status == 200:
        reply = response.get("activeIncidentCallReply")
        incident = section(reply, ActiveIncident)
        if _no_incident(reply, incident.get("mRID")):
            return False
        # An incident number, not another message or our own service point again
        incident_id = str(incident.get("mRID") or "").strip()
        if (
            re.fullmatch(r"\S*\d\S*", incident_id)
            and incident_id != str(service_point)
            and not str(response.get("returnCode") or "").strip()
        ):
            start = dt_util.parse_datetime(str(incident.get("powerWentOfAt") or ""))
            if start and start.replace(tzinfo=start.tzinfo or ARIZONA) > now:
                raise APSApiError("the outage has not started")
            return True
    raise APSApiError(f"unexpected outage answer (HTTP {status})")


def last_outage(status: int, data: object) -> OptionalValues:
    """Return the start and length in minutes of the last finished outage."""
    response = section(data, OutageResponse)
    reply = response.get("archivedIncidentCallReply")
    incidents = section(reply, PastIncidents).get("incident")
    if status in (200, 400) and _no_incident(
        response.get("error"), response.get("message"), reply, incidents
    ):
        return {}
    if status != 200 or not isinstance(incidents, list):
        raise APSApiError(f"unexpected outage history (HTTP {status})")
    periods = []
    for incident in incidents:
        # Skipping an unreadable outage would show an older one as the last.
        period = section(section(incident, PastIncident).get("period"), Period)
        start = dt_util.parse_datetime(str(period.get("start") or ""))
        end = dt_util.parse_datetime(str(period.get("end") or ""))
        if not start or not end or not start.tzinfo or not end.tzinfo or end < start:
            raise APSApiError("unreadable outage period")
        periods.append((start, end))
    if not periods:
        return {}
    start, end = max(periods)
    return {
        "last_outage": start,
        "last_outage_duration": round((end - start).total_seconds() / 60),
    }


@dataclass
class _Cached:
    """Values that stay valid as long as the key is the same."""

    key: tuple[object, ...]
    due: datetime
    values: OptionalValues = field(default_factory=OptionalValues)


class APSOptionalData:
    """Fetches optional data, most of it about once a day."""

    def __init__(self, api: APSUsageAPI) -> None:
        self.api = api
        self._cache: dict[str, _Cached] = {}

    async def async_update(
        self, usage: APSUsageData, financial: FinancialData
    ) -> OptionalValues:
        """Return the values that are known. Never raises for a failed request."""
        service = (usage.account_id, usage.sa_id, usage.sp_id)
        peak = financial.get("cycle_peak_date"), financial.get("cycle_peak_demand")
        issued = financial.get("bill_date")
        # These two change during the day, so they are read at every update.
        outage, charges = await asyncio.gather(self._outage(usage), self._charges())
        # The outage history is read again when an outage starts or ends. It is not
        # kept from an earlier day, because another outage may have followed.
        outages, peak_time, bills, plans = await asyncio.gather(
            self._daily(
                "last outage",
                (*service, usage.today, outage is True),
                self._last_outage,
            ),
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
        return {
            **outages,
            **peak_time,
            **bills,
            **plans,
            **charges,
            "power_outage": outage,
        }

    async def _daily(
        self,
        name: str,
        key: tuple[object, ...],
        fetch: Callable[[], Awaitable[OptionalValues]],
    ) -> OptionalValues:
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

    async def _peak(self, usage: APSUsageData, day: date | None) -> OptionalValues:
        yesterday = usage.today - timedelta(days=1)
        # The start of the cycle is also the end of the one before, so APS would
        # return the earlier peak for it.
        if not day or not usage.cycle_start or yesterday <= usage.cycle_start:
            return {}
        peaks = await self.api.get_peak_demand(yesterday)
        return {"cycle_peak_time": peak_start(peaks, yesterday, day)}

    async def _bills(self, usage: APSUsageData, issued: date | None) -> OptionalValues:
        period = (usage.today - BILL_HISTORY, usage.today)
        return compare_bills(
            await self.api.get_bill_usage(*period),
            await self.api.get_bill_costs(*period),
            issued,
        )

    async def _plans(self) -> OptionalValues:
        return compare_plans(await self.api.get_rate_comparison())

    async def _outage(self, usage: APSUsageData) -> bool | None:
        try:
            return outage_active(
                *await self.api.get_outage(), usage.sp_id, datetime.now(UTC)
            )
        except Exception as err:  # noqa: BLE001
            _log_failure("outage status", err)
            return None

    async def _charges(self) -> OptionalValues:
        try:
            return charges_so_far(await self.api.get_charges())
        except Exception as err:  # noqa: BLE001
            _log_failure("charges so far", err)
            return {}

    async def _last_outage(self) -> OptionalValues:
        return last_outage(*await self.api.get_past_outages())


def _log_failure(name: str, err: Exception) -> None:
    """Log our own messages only. Others can contain values from the response."""
    reason = err if isinstance(err, APSApiError) else type(err).__name__
    _LOGGER.debug("APS: No %s: %s", name, reason)
