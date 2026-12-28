"""Exercise the hourly import against a real Home Assistant recorder database.

Run from the repository root with PYTHONPATH=. python tests/statistics_smoke.py.
"""

import asyncio
import tempfile
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import test_statistics as t
from homeassistant import bootstrap, config_entries, core, loader, setup
from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.helpers.recorder import async_initialize_recorder
from homeassistant.util import dt as dt_util

from custom_components.aps_usage.api import APSApiError, APSUsageData
from custom_components.aps_usage.statistics import APSStatistics

DAY1 = date(2027, 2, 20)


def usage(totals):
    series = [
        {"date": (DAY1 + timedelta(days=i)).isoformat(), "totalUsage": total}
        for i, total in enumerate(totals)
    ]
    today = DAY1 + timedelta(days=len(totals))
    return APSUsageData(series, [], "1234567890", "a", "p", "", "", today)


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

        async def stored(key):
            await get_instance(hass).async_block_till_done()
            statistic_id = APSStatistics.statistic_id("1234567890", key)
            found = await get_instance(hass).async_add_executor_job(
                statistics_during_period,
                hass,
                dt_util.utc_from_timestamp(0),
                None,
                {statistic_id},
                "hour",
                None,
                {"state", "sum"},
            )
            rows = found.get(statistic_id, [])
            running = 0
            for row in rows:  # The sum must always match the hours before it.
                running += row["state"]
                assert abs(row["sum"] - running) < 0.01, (key, row, running)
            return rows

        replies = {DAY1 + timedelta(days=i): t.day_response() for i in range(6)}

        async def fetch(day):
            if isinstance(replies[day], Exception):
                raise replies[day]
            return replies[day]

        api = MagicMock()
        api.get_hourly_usage = AsyncMock(side_effect=fetch)

        def requested():
            days = [call.args[0].day for call in api.get_hourly_usage.await_args_list]
            api.get_hourly_usage.reset_mock()
            return days

        with patch("custom_components.aps_usage.statistics.asyncio.sleep", AsyncMock()):
            stats = APSStatistics(hass, api, "example")
            await stats.async_update(usage([24, 24, 24]))
            rows = await stored("usage")
            assert len(rows) == 72 and rows[-1]["sum"] == 72
            # Midnight in Arizona is 7 AM UTC.
            assert dt_util.utc_from_timestamp(rows[0]["start"]).hour == 7
            on_peak = await stored("on_peak")
            assert on_peak[-1]["sum"] == 9
            assert [i for i, r in enumerate(on_peak[:24]) if r["state"]] == [16, 17, 18]
            assert await stored("super_off_peak") == []
            assert requested() == [20, 21, 22]

            await stats.async_update(usage([24, 24, 24]))
            assert requested() == []  # Nothing changed.

            # APS revises day 2, which moves every later sum.
            replies[date(2027, 2, 21)] = t.day_response(kwh=2.0)
            await stats.async_update(usage([24, 48, 24]))
            assert requested() == [21, 22]
            assert (await stored("usage"))[-1]["sum"] == 96

            # After a restart, recent days are read again without counting twice.
            stats = APSStatistics(hass, api, "example")
            await stats.async_update(usage([24, 48, 24]))
            assert requested() == [20, 21, 22]
            assert (await stored("usage"))[-1]["sum"] == 96

            # A partial day is stored, then completed.
            replies[date(2027, 2, 23)] = t.day_response(range(10))
            await stats.async_update(usage([24, 48, 24, 10]))
            assert (await stored("usage"))[-1]["sum"] == 106
            replies[date(2027, 2, 23)] = t.day_response()
            requested()
            await stats.async_update(usage([24, 48, 24, 24]))
            assert requested() == [23]
            assert (await stored("usage"))[-1]["sum"] == 120

            # A stored day that comes back empty keeps its readings.
            replies[date(2027, 2, 22)] = {"series": []}
            replies[date(2027, 2, 24)] = t.day_response()
            await stats.async_update(usage([24, 48, 23, 24, 24]))
            rows = await stored("usage")
            assert len(rows) == 120 and rows[-1]["sum"] == 144

            # A failure keeps the days before it and recovers later.
            replies[date(2027, 2, 22)] = t.day_response()
            replies[date(2027, 2, 25)] = APSApiError("down")
            await stats.async_update(usage([24, 48, 24, 24, 24, 24]))
            assert (await stored("usage"))[-1]["sum"] == 144
            replies[date(2027, 2, 25)] = t.day_response()
            await stats.async_update(usage([24, 48, 24, 24, 24, 24]))
            rows = await stored("usage")
            assert len(rows) == 144 and rows[-1]["sum"] == 168
        print("statistics ok")
        await hass.async_stop(force=True)


if __name__ == "__main__":
    asyncio.run(main())
