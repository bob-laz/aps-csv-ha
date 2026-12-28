"""Offline tests for optional requests. All examples are synthetic."""

import json
import logging
import unittest
from datetime import UTC, date, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp

from custom_components.aps_usage.api import APSUsageAPI, APSUsageData
from custom_components.aps_usage.billing import ARIZONA
from custom_components.aps_usage.optional import APSOptionalData

LOGGER = logging.getLogger("custom_components.aps_usage")
START = date(2027, 2, 8)
PEAK_DAY = date(2027, 2, 16)
PEAK = "getbilledpeakdemandsbydates"
USAGE = "getbilledusagehistory"
COSTS = "billandbudgetinfo"
PLANS = "getresidentialratecompare"


def peak(day="2027-02-16", time="05:00 PM", asked="2027-02-23"):
    return {
        "peakDemands": [
            {
                "billingDate": asked,
                "peakDemandDate": day,
                "peakDemandTime": time,
                "peakDemand": 2.74,
            }
        ],
        "returnCode": None,
    }


def bills(*ends, **row):
    """Bills of 100 kWh plus one for each earlier bill, unless given."""
    return {
        "getBilledUsageHistoryResponse": {
            "getBilledUsageHistoryRes": {
                "bills": [
                    {
                        "billID": f"SECRET-{end}",
                        "billDate": end,
                        "billCycleEndDate": end,
                        "totalUsg": str(100 + n),
                        **row,
                    }
                    for n, end in enumerate(ends)
                ],
                "returnCode": "",
            }
        }
    }


def costs(**amounts):
    return {
        "getBillAndBudgetInfoResponse": {
            "getBillAndBudgetInfoRes": {
                "bills": [
                    {"billId": f"SECRET-{end}", "totalChargeAmt": amount}
                    for end, amount in amounts.items()
                ],
                "returnCode": "",
            }
        }
    }


def plan(name, total, current=False, count=12):
    return {
        "rateScheduleCode": f"R-{name}",
        "rateScheduleDescription": name,
        "isCurrentRatePlan": current,
        "isMEP": False,
        "totalBilledAmount": total,
        "billDetailsList": [{}] * count,
    }


def plans(*rows, **extra):
    return {
        "getResidentialRateCompareResponse": {
            "getResidentialRateCompareRes": {
                "ineligibleReasons": [],
                "rateComparisonList": list(rows),
                "returnCode": "",
                **extra,
            }
        }
    }


ENDS = ("2026-01-08", "2026-02-06", "2026-03-10", "2027-01-08", "2027-02-08")
# What APS answers when all is well, by the end of the address
ANSWERS = {
    PEAK: (200, peak()),
    USAGE: (200, bills(*ENDS)),
    PLANS: (200, plans(plan("Fixed", "1500"), plan("Demand", "1420.5", True))),
    COSTS: (200, costs(**{"2026-02-06": "80.50", "2027-02-08": "100.25"})),
}


class Case(unittest.IsolatedAsyncioTestCase):
    """A signed-in API with a given answer for each request, and a clock."""

    def setUp(self):
        self.answers = dict(ANSWERS)
        self.now = datetime(2027, 2, 24, 18, tzinfo=UTC)
        self.requests = []
        api = self.api = APSUsageAPI(MagicMock(), "SECRET", "SECRET")
        api.authenticate = AsyncMock()
        api._refresh = AsyncMock()
        api._b2c_access_token = "SECRET"
        api._token_expiry = datetime(2100, 1, 1, tzinfo=UTC)
        api._account_id = "SECRET"
        api._select_service(
            [
                {
                    "sASPDetails": [
                        {
                            "sAID": "a",
                            "sPID": "p",
                            "sAEndDate": "",
                            "sAStartDate": "2024-02-08",
                            "meterBadgeNumber": "SECRET",
                        }
                    ]
                }
            ]
        )
        api._session.request = MagicMock(side_effect=self.reply)
        self.optional = APSOptionalData(api)
        self.financial = {
            "bill_date": START,
            "cycle_peak_date": PEAK_DAY,
            "cycle_peak_demand": 2.7,
        }
        clock = patch(
            "custom_components.aps_usage.optional.datetime", wraps=datetime
        ).start()
        clock.now.side_effect = lambda tz: self.now.astimezone(tz)
        self.addCleanup(patch.stopall)

    def reply(self, method, url, **kwargs):
        name = url.partition("?")[0].rpartition("/")[2]
        self.requests.append((name, url, kwargs))
        answer = self.answers[name]
        context = MagicMock()
        context.__aexit__ = AsyncMock(return_value=None)
        if isinstance(answer, Exception):
            context.__aenter__ = AsyncMock(side_effect=answer)
            return context
        status, body = answer
        text = body if isinstance(body, str) else json.dumps(body)
        context.__aenter__ = AsyncMock(
            return_value=MagicMock(status=status, text=AsyncMock(return_value=text))
        )
        return context

    async def update(self, **hours):
        """Update after some time and return the values and the requests made."""
        self.now += timedelta(**hours)
        self.requests.clear()
        today = self.now.astimezone(ARIZONA).date()
        usage = APSUsageData([], [], "SECRET", "a", "p", "", "", today)
        usage.cycle_start = START
        with self.assertLogs("custom_components.aps_usage", "DEBUG") as logs:
            LOGGER.debug("assertLogs needs at least one line")
            values = await self.optional.async_update(usage, self.financial)
        self.assertNotIn("SECRET", "\n".join(logs.output))
        self.api.authenticate.assert_not_awaited()
        self.api._refresh.assert_not_awaited()
        return values, [name for name, *_ in self.requests]


class ScheduleTests(Case):
    async def test_once_a_day(self):
        first, requests = await self.update()
        self.assertEqual(sorted(requests).count(PEAK), 1)
        for _ in range(23):
            values, requests = await self.update(hours=1)
            self.assertNotIn(PEAK, requests)
            self.assertEqual(values, first)
        self.answers[PEAK] = (200, peak(asked="2027-02-24"))
        _, requests = await self.update(hours=1)
        self.assertIn(PEAK, requests)

    async def test_failures_are_unknown_and_retried_later(self):
        for bad in (
            (401, {}),
            (408, "{not json"),
            (429, ""),
            (500, "SECRET"),
            (200, "SECRET"),
            (200, []),
            (200, {}),
            (200, {"returnCode": "SECRET"}),
            TimeoutError("SECRET"),
            aiohttp.ClientError("SECRET"),
        ):
            with self.subTest(bad=bad):
                self.optional = APSOptionalData(self.api)
                self.answers = dict.fromkeys(ANSWERS, bad)
                values, requests = await self.update()
                self.assertFalse([v for v in values.values() if v is not None])
                self.assertIn(PEAK, requests)
                _, requests = await self.update(hours=1)
                self.assertNotIn(PEAK, requests)
                self.answers = dict(ANSWERS)
                _, requests = await self.update(hours=5)
                self.assertIn(PEAK, requests)
                self.now = datetime(2027, 2, 24, 18, tzinfo=UTC)

    async def test_expired_token_makes_no_request(self):
        self.api._token_expiry = datetime(2027, 1, 1, tzinfo=UTC)
        with patch("custom_components.aps_usage.api.datetime", wraps=datetime) as clock:
            clock.now.side_effect = lambda tz: self.now.astimezone(tz)
            values, requests = await self.update()
        self.assertEqual(requests, [])
        self.assertFalse([v for v in values.values() if v is not None])


class PeakTests(Case):
    async def test_hour_of_the_peak(self):
        values, _ = await self.update()
        self.assertEqual(
            values["cycle_peak_time"], datetime(2027, 2, 16, 17, tzinfo=ARIZONA)
        )
        body = next(r for r in self.requests if r[0] == PEAK)[2]["json"]
        self.assertEqual(
            body["GetPeakDemandByDatesRequest"]["dateAndMeters"],
            [{"billingDate": "2027-02-23", "meterbadgenumber": "SECRET"}],
        )

    async def test_other_or_unreadable_date_is_unknown(self):
        for answer in (
            peak(day="2027-02-17"),
            peak(day=""),
            peak(time=""),
            peak(asked="2027-02-08"),
            {"peakDemands": []},
            {"peakDemands": [None]},
            {"peakDemands": peak()["peakDemands"] * 2},
        ):
            with self.subTest(answer=answer):
                self.optional = APSOptionalData(self.api)
                self.answers[PEAK] = (200, answer)
                values, _ = await self.update()
                self.assertIsNone(values.get("cycle_peak_time"))

    async def test_new_peak_is_read_at_once_and_the_old_hour_dropped(self):
        await self.update()
        self.financial.update(cycle_peak_date=date(2027, 2, 23), cycle_peak_demand=3.1)
        values, requests = await self.update(hours=1)
        self.assertIn(PEAK, requests)
        self.assertIsNone(values.get("cycle_peak_time"))

    async def test_kept_after_a_failure_while_the_peak_is_the_same(self):
        first, _ = await self.update()
        self.answers[PEAK] = (500, "")
        values, requests = await self.update(hours=24)
        self.assertIn(PEAK, requests)
        self.assertEqual(values["cycle_peak_time"], first["cycle_peak_time"])

    async def test_dropped_when_aps_moves_the_peak(self):
        await self.update()
        self.answers[PEAK] = (200, peak(day="2027-02-17", asked="2027-02-24"))
        values, _ = await self.update(hours=24)
        self.assertIsNone(values.get("cycle_peak_time"))
        # Asked again the same day, in case the two only differ in timing.
        _, requests = await self.update(hours=6)
        self.assertIn(PEAK, requests)

    async def test_no_request_without_a_peak_or_a_full_day(self):
        self.financial["cycle_peak_date"] = None
        _, requests = await self.update()
        self.assertNotIn(PEAK, requests)
        self.financial["cycle_peak_date"] = START
        self.now = datetime(2027, 2, 9, 18, tzinfo=UTC)
        _, requests = await self.update()
        self.assertNotIn(PEAK, requests)


class BillTests(Case):
    async def test_last_bill_and_a_year_ago(self):
        values, requests = await self.update()
        self.assertEqual((requests.count(USAGE), requests.count(COSTS)), (1, 1))
        for key, expected in {
            "last_bill_usage": 104,
            "year_ago_bill_usage": 101,
            "bill_usage_change": 3,
            "year_ago_bill_charges": 80.5,
            "bill_charges_change": 19.75,
        }.items():
            self.assertEqual(values[key], expected, key)

    async def test_no_bill_a_year_ago(self):
        self.answers[USAGE] = (200, bills("2026-03-10", "2027-02-08"))
        values, _ = await self.update()
        self.assertEqual(values["last_bill_usage"], 101)
        self.assertIsNone(values["bill_usage_change"])
        self.assertIsNone(values["bill_charges_change"])
        self.answers[USAGE] = (200, bills())
        values, _ = await self.update(hours=24)
        self.assertIsNone(values.get("last_bill_usage"))

    async def test_unclear_bills_are_unknown(self):
        # Two bills for the same period, and a blank cost
        self.answers[USAGE] = (200, bills("2026-02-06", "2027-02-08", "2027-02-08"))
        self.answers[COSTS] = (200, costs(**{"2027-02-08": ""}))
        values, _ = await self.update()
        self.assertEqual(values["year_ago_bill_usage"], 100)
        for key in ("last_bill_usage", "bill_usage_change", "bill_charges_change"):
            self.assertIsNone(values[key])

    async def test_new_bill_replaces_the_old_values(self):
        await self.update()
        self.financial["bill_date"] = date(2027, 2, 20)
        values, requests = await self.update(hours=1)
        self.assertIn(USAGE, requests)
        self.assertIsNone(values.get("last_bill_usage"))  # not listed yet
        self.answers[USAGE] = (200, bills(*ENDS, billDate="2027-02-20"))
        values, _ = await self.update(hours=6)
        self.assertEqual(values["last_bill_usage"], 104)

    async def test_kept_after_a_failure_while_the_bill_is_the_same(self):
        await self.update()
        self.answers[COSTS] = (500, "")
        values, requests = await self.update(hours=24)
        self.assertIn(COSTS, requests)
        self.assertEqual(values["bill_charges_change"], 19.75)


class PlanTests(Case):
    async def compare(self, *rows, **extra):
        self.optional = APSOptionalData(self.api)
        self.answers[PLANS] = (200, plans(*rows, **extra))
        values, _ = await self.update()
        return values.get("lowest_cost_plan"), values.get("lowest_cost_plan_savings")

    async def test_lowest_cost(self):
        now = plan("Demand", "1420.50", True)
        self.assertEqual(
            await self.compare(plan("Fixed", "1500"), now, plan("Time", "1400.25")),
            ("Time", 20.25),
        )
        self.assertEqual(await self.compare(plan("Fixed", 1500), now), ("Demand", 0))
        # A tie stays with the current plan.
        same = plan("Fixed", "1420.50")
        self.assertEqual(await self.compare(same, now), ("Demand", 0))
        # Not over the same bills, or without a cost
        for other in (plan("Fixed", "900", count=8), plan("Fixed", "")):
            self.assertEqual(
                await self.compare(other, now, plan("Time", "1400.25")), ("Time", 20.25)
            )
        nameless = {**plan("Time", "1400"), "rateScheduleDescription": ""}
        self.assertEqual(await self.compare(now, nameless), ("R-Time", 20.5))

    async def test_no_comparison_is_unknown(self):
        now = plan("Demand", "1420.50", True)
        for rows in (
            (),
            (None,),
            (now,),
            (now, now),
            (plan("Fixed", "1500"),),
            (plan("Fixed", "1500"), plan("Demand", "", True)),
        ):
            with self.subTest(rows=rows):
                self.assertEqual(await self.compare(*rows), (None, None))
        self.assertEqual(
            await self.compare(plan("Fixed", 1), now, ineligibleReasons=["x"]),
            (None, None),
        )


if __name__ == "__main__":
    unittest.main()
