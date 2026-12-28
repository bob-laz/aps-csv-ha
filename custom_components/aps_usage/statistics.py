"""Import APS hourly readings into Home Assistant's long-term statistics.

APS posts readings hours to days late, so a live sensor cannot show when energy was
used. External statistics can: each reading is stored under the hour it covers.

Based on work in github.com/anuroopranghat/aps-csv-ha and
github.com/damianharouff/aps-csv-ha (both MIT).
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from datetime import date, datetime, timedelta

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    get_last_statistics,
    statistics_during_period,
)
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import EnergyConverter

from .api import APSUsageAPI, APSUsageData
from .billing import ARIZONA, number
from .const import (
    DOMAIN,
    STATS_BACKFILL_DAYS,
    STATS_RECHECK_DAYS,
    STATS_REQUEST_DELAY_SECONDS,
)

_LOGGER = logging.getLogger(__name__)

USAGE = "usage"
# Statistic key: (name, APS field)
STREAMS = {
    USAGE: ("APS hourly usage", "totalUsage"),
    "on_peak": ("APS hourly on-peak usage", "onPeakUsage"),
    "off_peak": ("APS hourly off-peak usage", "offPeakUsage"),
    "super_off_peak": ("APS hourly super off-peak usage", "superOffPeakUsage"),
}
Hours = dict[str, dict[int, float]]

_TIME = re.compile(r"\b(\d{1,2}):(\d{2})(?::\d{2})?\s*([AP]M)?", re.IGNORECASE)
_DAY_MINUTES = 24 * 60


def _minute_of_day(label: object) -> int | None:
    """Minutes after midnight for a label such as "01:00 AM" or "13:15"."""
    match = _TIME.search(str(label or ""))
    if not match:
        return None
    hour, minute = int(match[1]), int(match[2])
    if match[3]:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if match[3].upper() == "PM" else 0)
    return hour * 60 + minute if hour < 24 and minute < 60 else None


def hourly_usage(response: dict, labels_end: bool | None = None) -> tuple[Hours, bool]:
    """Sum one day's readings by hour of day, for each statistic.

    A reading may be labelled with the start of its interval (first label 12 AM) or
    the end (last label 12 AM). A partial day can be ambiguous; it is only used when
    the caller already knows the labelling from an earlier day (`labels_end`).
    Returns the hours and the labelling.
    """
    readings = [
        (minute, item)
        for item in response.get("series") or []
        if isinstance(item, dict)
        and (minute := _minute_of_day(item.get("readTime") or item.get("date")))
        is not None
    ]
    if readings and readings[0][0] == 0:
        labels_end = False
    elif readings and readings[-1][0] == 0:
        labels_end = True
    if not readings or labels_end is None:
        return {}, labels_end

    interval = int(number(response.get("periodicity")) or 60)
    if not 0 < interval <= 60:
        interval = 60
    result: Hours = {}
    for minute, item in readings:
        start = (minute or _DAY_MINUTES) - interval if labels_end else minute
        for key, (_, field) in STREAMS.items():
            if (value := number(item.get(field))) is not None and start >= 0:
                hours = result.setdefault(key, {})
                hours[start // 60] = hours.get(start // 60, 0.0) + value
    return (result if USAGE in result else {}), labels_end


class APSStatistics:
    """Keeps the hourly statistics of one APS account up to date."""

    def __init__(
        self, hass: HomeAssistant, api: APSUsageAPI, label: str | None = None
    ) -> None:
        self._suffix = f" ({label})" if label else ""
        self.hass = hass
        self.api = api
        self._lock = asyncio.Lock()
        self._labels_end: bool | None = None
        self._failed = False
        # Daily total each complete day had when it was imported. APS revises
        # recent days; a changed total means the hours must be read again.
        self._imported: dict[date, float | None] = {}

    @staticmethod
    def statistic_id(account_id: str, key: str) -> str:
        """Stable per account, without exposing the account number."""
        digest = hashlib.sha256(str(account_id).encode()).hexdigest()[:8]
        return f"{DOMAIN}:{digest}_{key}"

    async def async_update(self, usage: APSUsageData) -> None:
        """Import new and revised days. Never lets a failure reach the sensors."""
        if self._lock.locked() or not usage.account_id:
            return
        async with self._lock:
            try:
                await self._update(usage)
                self._failed = False
            except Exception as err:  # noqa: BLE001
                level = logging.DEBUG if self._failed else logging.WARNING
                _LOGGER.log(level, "APS: Hourly usage import failed: %s", err)
                self._failed = True

    async def _update(self, usage: APSUsageData) -> None:
        totals = {
            day: total
            for day, row in sorted(usage.days.items())
            if day < usage.today and (total := usage.total(row)) is not None
        }
        if not totals:
            return
        newest = max(totals)
        last = await self._last_day(usage.account_id)
        recheck_from = newest - timedelta(days=STATS_RECHECK_DAYS - 1)
        backfill_from = newest - timedelta(days=STATS_BACKFILL_DAYS - 1)
        pending = [
            day
            for day, total in totals.items()
            if (day >= backfill_from if last is None else day > last)
            or (day >= recheck_from and self._imported.get(day) != total)
        ]
        if not pending:
            return

        # Sums are cumulative, so everything after a revised day is written again.
        days: dict[date, Hours] = {}
        error: Exception | None = None
        for index, day in enumerate(day for day in totals if day >= pending[0]):
            if index:
                await asyncio.sleep(STATS_REQUEST_DELAY_SECONDS)
            already_stored = last is not None and day <= last
            try:
                response = await self.api.get_hourly_usage(day)
            except Exception as err:
                if already_stored:
                    raise  # Later stored sums could no longer be corrected.
                error = err
                break
            hours, self._labels_end = hourly_usage(response, self._labels_end)
            count = len(hours.get(USAGE, {}))
            _LOGGER.debug(
                "APS: %s has %d hours, hourly sum %.2f, daily total %.2f",
                day,
                count,
                sum(hours.get(USAGE, {}).values()),
                totals[day],
            )
            if hours:
                days[day] = hours
            elif already_stored:
                days.clear()  # Keep what is stored through this day.
            if count == 24:
                self._imported[day] = totals[day]
            else:
                self._imported.pop(day, None)

        if days:
            await self._write(usage.account_id, days)
        if error:
            raise error

    async def _write(self, account_id: str, days: dict[date, Hours]) -> None:
        """Write all 24 hours of each day so no stale row survives a revision."""
        first = datetime.combine(min(days), datetime.min.time(), ARIZONA)
        for key, (name, _) in STREAMS.items():
            statistic_id = self.statistic_id(account_id, key)
            total, exists = await self._sum_before(statistic_id, first)
            if not exists and not any(key in hours for hours in days.values()):
                continue  # The rate plan does not have this period.
            rows = []
            for day, hours in sorted(days.items()):
                midnight = datetime.combine(day, datetime.min.time(), ARIZONA)
                for hour in range(24):
                    kwh = hours.get(key, {}).get(hour, 0.0)
                    total += kwh
                    rows.append(
                        StatisticData(
                            start=midnight + timedelta(hours=hour),
                            state=round(kwh, 3),
                            sum=round(total, 3),
                        )
                    )
            metadata = StatisticMetaData(
                mean_type=StatisticMeanType.NONE,
                has_sum=True,
                name=name + self._suffix,
                source=DOMAIN,
                statistic_id=statistic_id,
                unit_class=EnergyConverter.UNIT_CLASS,
                unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
            )
            async_add_external_statistics(self.hass, metadata, rows)

    async def _last(self, statistic_id: str) -> dict | None:
        found = await get_instance(self.hass).async_add_executor_job(
            get_last_statistics, self.hass, 1, statistic_id, True, {"sum"}
        )
        return found[statistic_id][0] if found.get(statistic_id) else None

    async def _last_day(self, account_id: str) -> date | None:
        row = await self._last(self.statistic_id(account_id, USAGE))
        if row is None:
            return None
        return dt_util.utc_from_timestamp(row["start"]).astimezone(ARIZONA).date()

    async def _sum_before(
        self, statistic_id: str, start: datetime
    ) -> tuple[float, bool]:
        """Return the stored sum before `start`, and if the statistic exists."""
        last = await self._last(statistic_id)
        if last is None:
            return 0.0, False
        if last["start"] < start.timestamp():
            return last["sum"] or 0.0, True
        for begin in (start - timedelta(days=60), dt_util.utc_from_timestamp(0)):
            found = await get_instance(self.hass).async_add_executor_job(
                statistics_during_period,
                self.hass,
                begin,
                start,
                {statistic_id},
                "hour",
                None,
                {"sum"},
            )
            if found.get(statistic_id):
                return found[statistic_id][-1]["sum"] or 0.0, True
        return 0.0, True
