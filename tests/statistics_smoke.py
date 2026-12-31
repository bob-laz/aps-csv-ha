"""Exercise the hourly import against a real Home Assistant recorder database.

Run from the repository root with PYTHONPATH=. python tests/statistics_smoke.py.
"""

import asyncio
import logging
import os
import tempfile
import traceback
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import test_statistics as t
from homeassistant import bootstrap, config_entries, core, loader, setup
from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder import statistics as recorder_statistics
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.helpers.recorder import async_initialize_recorder
from homeassistant.util import dt as dt_util

from custom_components.aps_usage.api import APSApiError, APSUsageData
from custom_components.aps_usage.billing import ARIZONA
from custom_components.aps_usage.const import STATS_BACKFILL_DAYS
from custom_components.aps_usage.statistics import APSStatistics

DAY1 = date(2027, 2, 20)
SERVICE_START = date(2020, 1, 1)


def usage(totals, account="1234567890", first=DAY1):
    series = [
        {"date": (first + timedelta(days=i)).isoformat(), "totalUsage": total}
        for i, total in enumerate(totals)
    ]
    today = first + timedelta(days=len(totals))
    return APSUsageData(series, [], account, "a", "p", "", "", today)


def older_kwh(hour):
    """A different reading for every hour, so that a misplaced one is noticed."""
    return round((hour.timetuple().tm_yday * 24 + hour.hour) / 1000, 3)


def year_of_hours(start, end, skip=()):
    """Newest first, like APS. Slightly above the daily readings."""
    hours = [
        datetime.combine(start, datetime.min.time()) + timedelta(hours=n)
        for n in range(((end - start).days + 1) * 24)
    ]
    return [
        {"Dt": hour.isoformat(), "Usg": older_kwh(hour), "Dm": older_kwh(hour)}
        for hour in reversed(hours)
        if hour.date() not in skip
    ]


def ranged_api(answer):
    """An API whose daily requests always work, with the given yearly answer."""
    api = MagicMock()
    api.get_hourly_usage = AsyncMock(side_effect=lambda _: t.day_response())
    api.get_hourly_range = AsyncMock(side_effect=answer)
    return api


async def check_history(hass, stored):
    """Older total usage goes in front of what is stored."""
    days = STATS_BACKFILL_DAYS
    today = DAY1 + timedelta(days=days)
    start = today - timedelta(days=365)
    before = (DAY1 - start).days * 24  # hours older than the stored days
    year = [24] * days
    midnight = datetime.combine(start, datetime.min.time(), ARIZONA)
    older_total = sum(older_kwh(midnight + timedelta(hours=n)) for n in range(before))

    def check(rows, older=before):
        assert len(rows) == older + days * 24, len(rows)
        expected = days * 24
        for row in rows[: -days * 24]:
            hour = dt_util.utc_from_timestamp(row["start"]).astimezone(ARIZONA)
            expected += older_kwh(hour)
            assert row["state"] == older_kwh(hour), hour
            assert abs(row["change"] - row["state"]) < 0.002, hour
        assert abs(rows[-1]["sum"] - expected) < 0.01
        assert all(row["change"] > 0 for row in rows)
        assert [row["state"] for row in rows[-days * 24 :]] == [1] * days * 24

    # Fresh install: 30 daily requests with periods, and one for the rest.
    api = ranged_api(year_of_hours)
    stats = APSStatistics(hass, api, "example")
    await stats.async_update(usage(year, "fresh"), SERVICE_START)
    rows = await stored("usage", "fresh")
    check(rows)
    first = dt_util.utc_from_timestamp(rows[0]["start"]).astimezone(ARIZONA)
    assert first == datetime.combine(start, datetime.min.time(), ARIZONA)
    assert api.get_hourly_usage.await_count == days
    api.get_hourly_range.assert_awaited_once_with(start, DAY1)
    # No periods are made up for the older hours.
    assert len(await stored("on_peak", "fresh")) == days * 24

    # A second run, a restart and the next day never ask or add again.
    await stats.async_update(usage(year, "fresh"), SERVICE_START)
    for total in (year, [*year, 24]):
        stats = APSStatistics(hass, api, "example")
        await stats.async_update(usage(total, "fresh"), SERVICE_START)
    api.get_hourly_range.assert_awaited_once()
    rows = await stored("usage", "fresh")
    assert len(rows) == before + (days + 1) * 24
    assert abs(rows[-1]["sum"] - (older_total + (days + 1) * 24)) < 0.01

    # An existing install: a failed request, then a write that fails partway.
    api = ranged_api(APSApiError("down"))
    await APSStatistics(hass, api, "example").async_update(
        usage(year, "existing"), SERVICE_START
    )
    api.get_hourly_range.side_effect = year_of_hours
    existing = await stored("usage", "existing")
    on_peak = await stored("on_peak", "existing")
    assert len(existing) == days * 24
    insert = recorder_statistics._insert_statistics
    calls = 0

    def fail_later(*args):
        nonlocal calls
        calls += 1
        if calls > 100:
            raise RuntimeError("disk full")
        return insert(*args)

    logging.disable(logging.CRITICAL)
    with patch.object(recorder_statistics, "_insert_statistics", fail_later):
        stats = APSStatistics(hass, api, "example")
        await stats.async_update(usage(year, "existing"), SERVICE_START)
        assert await stored("usage", "existing") == existing
    logging.disable(logging.NOTSET)
    assert calls == 101
    # The same instance waits a day. Then, or after a restart, it works.
    await stats.async_update(usage(year, "existing"), SERVICE_START)
    assert api.get_hourly_range.await_count == 2
    stats._history_due = dt_util.utcnow()
    await stats.async_update(usage(year, "existing"), SERVICE_START)
    check(await stored("usage", "existing"))
    assert await stored("on_peak", "existing") == on_peak

    # A later revision of a recent day keeps the older hours.
    api.get_hourly_usage.side_effect = lambda _: t.day_response(kwh=2.0)
    await stats.async_update(usage([*year[:-1], 48], "existing"), SERVICE_START)
    rows = await stored("usage", "existing")
    assert len(rows) == before + days * 24
    assert abs(rows[-1]["sum"] - (older_total + (days + 1) * 24)) < 0.01

    # Days APS does not have are left out, not stored as zero.
    gap = {DAY1 - timedelta(days=1), start + timedelta(days=50)}
    api = ranged_api(lambda a, b: year_of_hours(a, b, gap))
    stats = APSStatistics(hass, api, "example")
    await stats.async_update(usage(year, "gap"), SERVICE_START)
    check(await stored("usage", "gap"), before - 48)

    # Nothing from before the service began, which may be someone else's usage.
    moved_in = DAY1 - timedelta(days=10)
    api = ranged_api(lambda *_: year_of_hours(start, DAY1))
    stats = APSStatistics(hass, api, "example")
    await stats.async_update(usage(year, "moved"), moved_in)
    api.get_hourly_range.assert_awaited_once_with(moved_in, DAY1)
    check(await stored("usage", "moved"), 240)

    # The start of service is unknown, so older usage could be someone else's.
    api = ranged_api(year_of_hours)
    stats = APSStatistics(hass, api, "example")
    await stats.async_update(usage(year, "unknown"))
    api.get_hourly_range.assert_not_awaited()
    check(await stored("usage", "unknown"), 0)

    # APS has nothing older: asked once.
    api = ranged_api(lambda *_: year_of_hours(DAY1, DAY1))
    stats = APSStatistics(hass, api, "example")
    await stats.async_update(usage(year, "new"), SERVICE_START)
    stats._history_due = stats._history_due and dt_util.utcnow()
    await stats.async_update(usage(year, "new"), SERVICE_START)
    api.get_hourly_range.assert_awaited_once()
    check(await stored("usage", "new"), 0)

    # A shortened answer that starts after a gap waits for the missing days.
    later = usage(year, "gap", DAY1 + timedelta(days=days + 5))
    later.shortened_to = DAY1 + timedelta(days=days + 5)
    await stats.async_update(later)
    check(await stored("usage", "gap"), before - 48)

    # Recent hours that did not reach the database stop the import.
    api = ranged_api(APSApiError("down"))
    stats = APSStatistics(hass, api, "example")
    await stats.async_update(usage(year, "lost"), SERVICE_START)
    stats._newest = (stats._newest[0] + 3600, stats._newest[1] + 1)
    stats._history_due = dt_util.utcnow()
    api.get_hourly_range.side_effect = year_of_hours
    await stats.async_update(usage(year, "lost"), SERVICE_START)
    api.get_hourly_range.assert_awaited_once()
    check(await stored("usage", "lost"), 0)


async def check_late_corrections(hass, stored):
    """APS corrects a day long after it was stored."""
    totals = [24.0] * 40
    revised = {}

    async def fetch(day):
        if isinstance(revised.get(day), Exception):
            raise revised[day]
        return t.day_response(kwh=revised.get(day, 1.0))

    api = MagicMock()
    api.get_hourly_usage = AsyncMock(side_effect=fetch)
    # As at APS, the older hours are slightly higher than the daily totals.
    api.get_hourly_range = AsyncMock(
        side_effect=lambda start, end: [
            {**row, "Usg": 1.002} for row in year_of_hours(start, end)
        ]
    )
    moved_in = DAY1

    async def update(stats, account="late"):
        await stats.async_update(usage(totals, account), moved_in)
        days = [call.args[0] for call in api.get_hourly_usage.await_args_list]
        api.get_hourly_usage.reset_mock()
        return days

    def day_sum(rows, day):
        start = datetime.combine(day, datetime.min.time(), ARIZONA).timestamp()
        return sum(r["state"] for r in rows if 0 <= r["start"] - start < 86400)

    stats = APSStatistics(hass, api, "example")
    assert len(await update(stats)) == STATS_BACKFILL_DAYS
    before = await stored("usage", "late")
    assert len(before) == 40 * 24
    assert await update(stats) == []  # Rounding is not a correction.

    # Only the corrected day is read, and the days after it only move up.
    day = DAY1 + timedelta(days=15)
    revised[day] = 1.5
    totals[15] = 36.0
    assert await update(stats) == [day]
    rows = await stored("usage", "late")
    assert len(rows) == len(before)
    assert day_sum(rows, day) == 36
    assert [r["state"] for r in rows if r["state"] != 1.5] == [
        r["state"] for r in before[: 15 * 24] + before[16 * 24 :]
    ]
    assert abs(rows[-1]["sum"] - before[-1]["sum"] - 12) < 0.01
    on_peak = await stored("on_peak", "late")
    assert len(on_peak) == 30 * 24 and on_peak[-1]["sum"] == 91.5
    assert await update(stats) == []

    # A correction from while Home Assistant was off is found after a restart.
    revised[day] = 2.0
    totals[15] = 48.0
    stats = APSStatistics(hass, api, "example")
    recent = [DAY1 + timedelta(days=n) for n in (37, 38, 39)]
    assert await update(stats) == [day, *recent]
    assert day_sum(await stored("usage", "late"), day) == 48

    # Hours that never add up to the total are read once a day, not at every update.
    odd = DAY1 + timedelta(days=20)
    totals[20] = 30.0
    assert await update(stats) == [odd]
    assert await update(stats) == []
    read_total, read_at = stats._read[odd]
    stats._read[odd] = (read_total, read_at - timedelta(days=1))
    assert await update(stats) == [odd]

    # An answer without some of the hours keeps those that are stored.
    totals[20] = 31.0
    with patch.object(api, "get_hourly_usage", AsyncMock()) as partial:
        partial.return_value = t.day_response(range(17), kwh=1.5)
        await stats.async_update(usage(totals, "late"), moved_in)
        partial.assert_awaited_once_with(odd)
    assert day_sum(await stored("usage", "late"), odd) == 17 * 1.5 + 7
    assert day_sum(await stored("on_peak", "late"), odd) == 1.5 + 2

    # A day from before the periods were stored gets them, the days between do not.
    old = DAY1 + timedelta(days=5)
    revised[old] = 2.0
    totals[5] = 48.0
    assert await update(stats) == [old]
    assert day_sum(await stored("usage", "late"), old) == 48
    assert len(await stored("on_peak", "late")) == 31 * 24

    # A failed old day keeps its hours and does not hold up other days.
    other = DAY1 + timedelta(days=25)
    new = DAY1 + timedelta(days=40)
    revised[day] = APSApiError("down")
    totals[15] = 60.0
    revised[other] = 2.0
    totals[25] = 48.0
    totals.append(24.0)
    logging.disable(logging.CRITICAL)
    assert await update(stats) == [day, other, new]
    logging.disable(logging.NOTSET)
    rows = await stored("usage", "late")
    assert len(rows) == 41 * 24 and day_sum(rows, day) == 48
    assert day_sum(rows, other) == 48 and day_sum(rows, new) == 24
    revised[day] = 2.5
    assert await update(stats) == [day]
    rows = await stored("usage", "late")
    assert len(rows) == 41 * 24 and day_sum(rows, day) == 60

    # A day that was never stored, between days that were, is added.
    api.get_hourly_range.side_effect = lambda start, end: [
        {**row, "Usg": 1.002}
        for row in year_of_hours(start, end, {DAY1 + timedelta(days=4)})
    ]
    revised.clear()
    totals[:] = [24.0] * 40
    stats = APSStatistics(hass, api, "example")
    await update(stats, "hole")
    assert len(await stored("usage", "hole")) == 39 * 24
    hole = DAY1 + timedelta(days=4)
    revised[hole] = APSApiError("down")
    totals.append(24.0)
    logging.disable(logging.CRITICAL)
    assert await update(stats, "hole") == [hole, new]
    logging.disable(logging.NOTSET)
    assert len(await stored("usage", "hole")) == 40 * 24
    revised.clear()
    assert await update(stats, "hole") == [hole]
    assert len(await stored("usage", "hole")) == 41 * 24


async def main():
    with tempfile.TemporaryDirectory() as d:
        hass = core.HomeAssistant(str(Path(d).resolve()))
        hass.config.skip_pip = True
        loader.async_setup(hass)
        hass.config_entries = config_entries.ConfigEntries(hass, {})
        await bootstrap.async_load_base_functionality(hass)
        async_initialize_recorder(hass)
        assert await setup.async_setup_component(hass, "recorder", {})
        await hass.async_start()

        async def stored(key, account="1234567890"):
            await APSStatistics(hass, None, "example")._wait_for_writes()
            statistic_id = APSStatistics.statistic_id(account, key)
            found = await get_instance(hass).async_add_executor_job(
                statistics_during_period,
                hass,
                dt_util.utc_from_timestamp(0),
                None,
                {statistic_id},
                "hour",
                None,
                {"state", "sum", "change"},
            )
            rows = found.get(statistic_id, [])
            running = 0
            for row in rows:  # The sum must always match the hours before it.
                running += row["state"]
                assert abs(row["sum"] - running) < 0.01 + running * 1e-3, (key, row)
                assert abs(row["change"] - row["state"]) < 0.002, (key, row)
            return rows

        replies = {DAY1 + timedelta(days=i): t.day_response() for i in range(6)}

        async def fetch(day):
            if isinstance(replies[day], Exception):
                raise replies[day]
            return replies[day]

        api = MagicMock()
        api.get_hourly_usage = AsyncMock(side_effect=fetch)
        # Without the older history, recent days are imported all the same.
        api.get_hourly_range = AsyncMock(side_effect=APSApiError("down"))

        def requested():
            days = [call.args[0].day for call in api.get_hourly_usage.await_args_list]
            api.get_hourly_usage.reset_mock()
            return days

        with patch("custom_components.aps_usage.statistics.asyncio.sleep", AsyncMock()):
            stats = APSStatistics(hass, api, "example")
            await stats.async_update(usage([24, 24, 24]), SERVICE_START)
            rows = await stored("usage")
            assert len(rows) == 72 and rows[-1]["sum"] == 72
            # Midnight in Arizona is 7 AM UTC.
            assert dt_util.utc_from_timestamp(rows[0]["start"]).hour == 7
            on_peak = await stored("on_peak")
            assert on_peak[-1]["sum"] == 9
            assert [i for i, r in enumerate(on_peak[:24]) if r["state"]] == [16, 17, 18]
            assert await stored("super_off_peak") == []
            assert requested() == [20, 21, 22]

            await stats.async_update(usage([24, 24, 24]), SERVICE_START)
            assert requested() == []  # Nothing changed.

            # APS revises day 2, which moves every later sum.
            replies[date(2027, 2, 21)] = t.day_response(kwh=2.0)
            await stats.async_update(usage([24, 48, 24]), SERVICE_START)
            assert requested() == [21]
            assert (await stored("usage"))[-1]["sum"] == 96

            # After a restart, recent days are read again without counting twice.
            stats = APSStatistics(hass, api, "example")
            await stats.async_update(usage([24, 48, 24]), SERVICE_START)
            assert requested() == [20, 21, 22]
            assert (await stored("usage"))[-1]["sum"] == 96

            # A partial day is stored, then completed.
            replies[date(2027, 2, 23)] = t.day_response(range(10))
            await stats.async_update(usage([24, 48, 24, 10]), SERVICE_START)
            assert (await stored("usage"))[-1]["sum"] == 106
            replies[date(2027, 2, 23)] = t.day_response()
            requested()
            await stats.async_update(usage([24, 48, 24, 24]), SERVICE_START)
            assert requested() == [23]
            assert (await stored("usage"))[-1]["sum"] == 120

            # A stored day that comes back empty keeps its readings.
            replies[date(2027, 2, 22)] = {"series": []}
            replies[date(2027, 2, 24)] = t.day_response()
            await stats.async_update(usage([24, 48, 23, 24, 24]), SERVICE_START)
            rows = await stored("usage")
            assert len(rows) == 120 and rows[-1]["sum"] == 144

            # A failure keeps the days before it and recovers later.
            replies[date(2027, 2, 22)] = t.day_response()
            replies[date(2027, 2, 25)] = APSApiError("down")
            await stats.async_update(usage([24, 48, 24, 24, 24, 24]), SERVICE_START)
            assert (await stored("usage"))[-1]["sum"] == 144
            replies[date(2027, 2, 25)] = t.day_response()
            await stats.async_update(usage([24, 48, 24, 24, 24, 24]), SERVICE_START)
            rows = await stored("usage")
            assert len(rows) == 144 and rows[-1]["sum"] == 168
            # Asked once by each of the two instances, not at every update.
            assert api.get_hourly_range.await_count == 2

            await check_history(hass, stored)
            await check_late_corrections(hass, stored)
        print("statistics ok")
        await hass.async_stop(force=True)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        os._exit(1)  # The recorder's thread would keep a failed test running.
