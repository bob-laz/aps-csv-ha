"""Import APS hourly readings into Home Assistant's long-term statistics.

APS posts readings hours to days late, so a live sensor cannot show when energy was
used. External statistics can: each reading is stored under the hour it covers.

Based on work in github.com/anuroopranghat/aps-csv-ha and
github.com/damianharouff/aps-csv-ha (both MIT).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import (
    StatisticsRow,
    async_add_external_statistics,
    get_last_statistics,
    statistics_during_period,
)
from homeassistant.components.recorder.tasks import SynchronizeTask
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import EnergyConverter

from .api import APSApiError, APSUsageAPI, APSUsageData, account_key
from .billing import ARIZONA, minute_of_day, number, rows, text
from .const import (
    DOMAIN,
    STATS_BACKFILL_DAYS,
    STATS_HISTORY_DAYS,
    STATS_HISTORY_RETRY_SECONDS,
    STATS_RECHECK_DAYS,
    STATS_REQUEST_DELAY_SECONDS,
)
from .models import HourTotal, Reading, UsageResponse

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

_DAY_MINUTES = 24 * 60


def hourly_usage(
    response: UsageResponse, labels_end: bool | None = None
) -> tuple[Hours, bool | None]:
    """Sum one day's readings by hour of day, for each statistic.

    A reading may be labelled with the start of its interval (first label 12 AM) or
    the end (last label 12 AM). A partial day can be ambiguous; it is only used when
    the caller already knows the labelling from an earlier day (`labels_end`).
    Returns the hours and the labelling.
    """
    readings = [
        (minute, item)
        for item in rows(response.get("series"), Reading)
        if (minute := minute_of_day(item.get("readTime") or item.get("date")))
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


def range_usage(totals: list[HourTotal]) -> dict[datetime, float]:
    """Read total usage by hour from the request that covers a whole year.

    Its times are the start of the hour, in Arizona time without an offset.
    """
    readings: dict[datetime, float] = {}
    for row in rows(totals, HourTotal):
        kwh = number(row.get("Usg"))
        try:
            start = datetime.fromisoformat(text(row.get("Dt")) or "")
        except ValueError:
            continue
        if kwh is None or kwh < 0 or start.tzinfo:
            continue
        readings[start.replace(tzinfo=ARIZONA)] = kwh
    if not readings:
        raise APSApiError("no readable hourly history")
    hours: dict[datetime, float] = {}
    for start, kwh in sorted(readings.items()):
        hour = start.replace(minute=0, second=0, microsecond=0)
        hours[hour] = hours.get(hour, 0.0) + kwh
    return hours


def differs(stored: float, total: float) -> bool:
    """Whether stored hours no longer match APS's daily total.

    Allows for rounding, and for the older hours, which APS rounds less.
    """
    return abs(stored - total) > max(0.2, total * 0.005)


class APSStatistics:
    """Keeps the hourly statistics of one APS account up to date."""

    def __init__(self, hass: HomeAssistant, api: APSUsageAPI, username: str) -> None:
        self.hass = hass
        self.api = api
        self._username = username
        self._lock = asyncio.Lock()
        self._labels_end: bool | None = None
        self._failed = False
        # Daily total each complete day had when it was imported. APS revises
        # recent days; a changed total means the hours must be read again.
        self._imported: dict[date, float | None] = {}
        # Daily total each day had when its hours were last read, and when that was.
        # Hours that still do not match it are tried once a day, not at every update.
        self._read: dict[date, tuple[float, datetime]] = {}
        # Start and sum of the newest hour of the last daily import, to check that it
        # was stored before older hours are added
        self._newest: tuple[float, float] | None = None
        # When to look for older hours again, or None if there are none to add
        self._history_due: datetime | None = dt_util.utcnow()

    def summary(self) -> dict[str, object]:
        """Describe the import since the last start, for diagnostics."""
        return {
            "running": self._lock.locked(),
            "last_import_failed": self._failed,
            "days_imported": len(self._imported),
            "newest_day": max(self._imported).isoformat() if self._imported else None,
            "older_hours_pending": self._history_due is not None,
        }

    @staticmethod
    def statistic_id(account_id: str, key: str) -> str:
        """Stable per account, without exposing the account number."""
        return f"{DOMAIN}:{account_key(account_id)}_{key}"

    async def async_update(
        self, usage: APSUsageData, service_start: date | None = None
    ) -> None:
        """Import new and revised days. Never lets a failure reach the sensors."""
        if self._lock.locked() or not usage.account_id:
            return
        async with self._lock:
            try:
                await self._update(usage)
                await self._add_history(usage, service_start)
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
        await self._wait_for_writes()
        newest = max(totals)
        last = await self._last_day(usage.account_id)
        if last is None:
            self._history_due = dt_util.utcnow()  # new, or deleted by the user
        elif usage.shortened_to and last < usage.shortened_to - timedelta(days=1):
            return  # Wait for the days in between, or they would never be added.
        recheck_from = newest - timedelta(days=STATS_RECHECK_DAYS - 1)
        backfill_from = newest - timedelta(days=STATS_BACKFILL_DAYS - 1)
        stored = await self._stored_days(usage.account_id, USAGE, min(totals))
        now = dt_util.utcnow()

        def outdated(day: date, total: float) -> bool:
            if not stored or day < min(stored):
                return False  # Older usage is up to _add_history.
            read_total, read_at = self._read.get(day, (None, now))
            waited = (now - read_at).total_seconds() >= STATS_HISTORY_RETRY_SECONDS
            return (read_total != total or waited) and differs(
                sum(stored.get(day, {}).values()), total
            )

        pending = [
            day
            for day, total in totals.items()
            if (day >= backfill_from if last is None else day > last)
            or (day >= recheck_from and self._imported.get(day) != total)
            or outdated(day, total)
        ]
        if not pending:
            return

        # Sums are cumulative, so everything after a revised day is written again. Days
        # that did not change keep their stored hours, without a request.
        kept: dict[date, Hours] = {}
        for key in STREAMS:
            period = await self._stored_days(usage.account_id, key, pending[0])
            for day, values in period.items():
                kept.setdefault(day, {})[key] = values
        days: dict[date, Hours] = {}
        complete: dict[date, bool] = {}
        error: Exception | None = None
        for day in pending:
            if complete or error:
                await asyncio.sleep(STATS_REQUEST_DELAY_SECONDS)
            try:
                response = await self.api.get_hourly_usage(day)
            except Exception as err:  # noqa: BLE001
                error = err
                if day in kept:
                    continue  # An old day must not hold up the new ones.
                break
            hours, self._labels_end = hourly_usage(response, self._labels_end)
            count = len(hours.get(USAGE, {}))
            hourly_sum = sum(hours.get(USAGE, {}).values())
            _LOGGER.debug(
                "APS: %s has %d hours, hourly sum %.2f, daily total %.2f",
                day,
                count,
                hourly_sum,
                totals[day],
            )
            complete[day] = count == 24
            old = kept.get(day, {}).get(USAGE)
            if old and not complete[day]:
                # Do not lose good hours to an answer that leaves some out.
                old_gap = abs(sum(old.values()) - totals[day])
                if old_gap <= abs(hourly_sum - totals[day]):
                    continue
            if hours:
                days[day] = hours
                kept.pop(day, None)

        if days:
            await self._write(usage.account_id, days, kept)
        for day, is_complete in complete.items():
            self._read[day] = (totals[day], now)
            if is_complete:
                self._imported[day] = totals[day]
            else:
                self._imported.pop(day, None)
        if error:
            raise error

    async def _add_history(
        self, usage: APSUsageData, service_start: date | None
    ) -> None:
        """Add up to a year of older total usage before the first stored hour.

        What is stored decides whether this is needed, so it happens once. These
        readings have no periods, so only the total gets them.
        """
        now = dt_util.utcnow()
        if self._history_due is None or now < self._history_due:
            return
        if not service_start:
            return  # Older usage could be someone else's.
        await self._wait_for_writes()
        statistic_id = self.statistic_id(usage.account_id, USAGE)
        stored = await self._rows(statistic_id, dt_util.utc_from_timestamp(0), None)
        if not stored:
            return
        first = dt_util.utc_from_timestamp(stored[0]["start"]).astimezone(ARIZONA)
        start = max(usage.today - timedelta(days=STATS_HISTORY_DAYS), service_start)
        if first.date() <= start:
            self._history_due = None
            return

        self._history_due = now + timedelta(seconds=STATS_HISTORY_RETRY_SECONDS)
        hours = [
            (row["start"], state, stored_sum)
            for row in stored
            if (state := row["state"]) is not None
            and (stored_sum := row["sum"]) is not None
        ]
        if len(hours) != len(stored):
            raise APSApiError("stored hourly usage is incomplete")
        if self._newest and (
            hours[-1][0] != self._newest[0]
            or abs(hours[-1][2] - self._newest[1]) > 0.01
        ):
            raise APSApiError("recent hourly usage is not stored yet")
        older = {
            hour: kwh
            for hour, kwh in range_usage(
                await self.api.get_hourly_range(start, first.date())
            ).items()
            if start <= hour.date() and hour < first
        }
        if not older:
            self._history_due = None
            return

        rows = []
        total = 0.0
        for hour, kwh in older.items():
            total += kwh
            rows.append(
                StatisticData(start=hour, state=round(kwh, 3), sum=round(total, 3))
            )
        # Sums have to start near zero, because Home Assistant takes the first one as
        # that hour's usage. So every stored sum moves up by the usage added before it.
        # One import is one database transaction: all of this is stored, or nothing.
        _, first_state, first_sum = hours[0]
        shift = total - (first_sum - first_state)
        rows.extend(
            StatisticData(
                start=dt_util.utc_from_timestamp(begin),
                state=state,
                sum=round(old_sum + shift, 3),
            )
            for begin, state, old_sum in hours
        )
        self._import(usage.account_id, USAGE, rows)
        self._newest = None
        _LOGGER.debug("APS: Added %d older hours of usage", len(older))

    async def _wait_for_writes(self) -> None:
        """Wait until earlier imports are stored, because new sums build on them.

        The recorder's own async_block_till_done does not wait for an import that it
        has already started.
        """
        done = self.hass.loop.create_future()
        get_instance(self.hass).queue_task(SynchronizeTask(done))
        await done

    def _import(self, account_id: str, key: str, rows: list[StatisticData]) -> None:
        """Send hours to the recorder, which adds new ones and replaces others."""
        metadata = StatisticMetaData(
            mean_type=StatisticMeanType.NONE,
            has_sum=True,
            # Unlike a device, a statistic cannot be renamed to tell accounts apart.
            name=f"{STREAMS[key][0]} ({self._username})",
            source=DOMAIN,
            statistic_id=self.statistic_id(account_id, key),
            unit_class=EnergyConverter.UNIT_CLASS,
            unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        )
        async_add_external_statistics(self.hass, metadata, rows)

    async def _write(
        self, account_id: str, days: dict[date, Hours], kept: dict[date, Hours]
    ) -> None:
        """Write all 24 hours of each day so no stale row survives a revision.

        `kept` are stored days. Those after the first new day only get new sums.
        """
        first = datetime.combine(min(days), datetime.min.time(), ARIZONA)
        later = {day: hours for day, hours in kept.items() if day > min(days)}
        # The total goes last: once it is stored, so are the periods.
        for key in sorted(STREAMS, key=lambda key: key == USAGE):
            statistic_id = self.statistic_id(account_id, key)
            total, exists = await self._sum_before(statistic_id, first)
            if not exists and not any(key in hours for hours in days.values()):
                continue  # The rate plan does not have this period.
            rows = []
            for day, hours in sorted((later | days).items()):
                midnight = datetime.combine(day, datetime.min.time(), ARIZONA)
                values = hours.get(key, {})
                for hour in range(24) if day in days else sorted(values):
                    kwh = values.get(hour, 0.0)
                    total += kwh
                    rows.append(
                        StatisticData(
                            start=midnight + timedelta(hours=hour),
                            state=round(kwh, 3),
                            sum=round(total, 3),
                        )
                    )
            self._import(account_id, key, rows)
            if key == USAGE:
                self._newest = (rows[-1]["start"].timestamp(), rows[-1]["sum"])

    async def _stored_days(
        self, account_id: str, key: str, first: date
    ) -> dict[date, dict[int, float]]:
        """Return the stored hours from `first` on, by day and hour of day."""
        start = datetime.combine(first, datetime.min.time(), ARIZONA)
        days: dict[date, dict[int, float]] = {}
        for row in await self._rows(self.statistic_id(account_id, key), start, None):
            hour = dt_util.utc_from_timestamp(row["start"]).astimezone(ARIZONA)
            days.setdefault(hour.date(), {})[hour.hour] = row["state"] or 0.0
        return days

    async def _rows(
        self, statistic_id: str, start: datetime, end: datetime | None
    ) -> list[StatisticsRow]:
        """Return the stored hours in a period, oldest first."""
        found = await get_instance(self.hass).async_add_executor_job(
            statistics_during_period,
            self.hass,
            start,
            end,
            {statistic_id},
            "hour",
            None,
            {"state", "sum"},
        )
        return found.get(statistic_id, [])

    async def _last(self, statistic_id: str) -> StatisticsRow | None:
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
            if rows := await self._rows(statistic_id, begin, start):
                return rows[-1]["sum"] or 0.0, True
        return 0.0, True
