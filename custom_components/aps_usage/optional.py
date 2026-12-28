"""Data that usage and billing do not depend on.

Every request here may fail. That leaves its own sensors unknown and nothing else:
it never fails the update and never signs in.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from .api import APSApiError, APSUsageAPI, APSUsageData
from .billing import ARIZONA, minute_of_day, parse_date
from .const import OPTIONAL_REFRESH, OPTIONAL_RETRY

_LOGGER = logging.getLogger(__name__)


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
        return await self._daily(
            "demand peak",
            (*service, usage.cycle_start, *peak),
            lambda: self._peak(usage, peak[0]),
        )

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


def _log_failure(name: str, err: Exception) -> None:
    """Log our own messages only. Others can contain values from the response."""
    reason = err if isinstance(err, APSApiError) else type(err).__name__
    _LOGGER.debug("APS: No %s: %s", name, reason)
