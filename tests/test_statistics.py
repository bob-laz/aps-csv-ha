"""Offline tests for hourly readings. All examples are synthetic."""

import json
import unittest
from datetime import UTC, date, datetime
from unittest.mock import AsyncMock, MagicMock

import aiohttp

from custom_components.aps_usage.api import APSApiError, APSUsageAPI
from custom_components.aps_usage.statistics import (
    ARIZONA,
    APSStatistics,
    hourly_usage,
    range_usage,
)


def label(hour):
    return f"{hour % 12 or 12:02d}:00 {'AM' if hour % 24 < 12 else 'PM'}"


def day_response(hours=range(24), end_labels=True, kwh=1.0, **extra):
    """Readings where 4-7 PM is on-peak."""
    return {
        "series": [
            {
                "readTime": label(hour + end_labels),
                "totalUsage": str(kwh),
                "onPeakUsage": str(kwh) if 16 <= hour < 19 else "",
                "offPeakUsage": "" if 16 <= hour < 19 else kwh,
                "superOffPeakUsage": "",
            }
            for hour in hours
        ],
        **extra,
    }


class HourlyTests(unittest.TestCase):
    def test_start_and_end_labels_give_the_same_hours(self):
        for end_labels in (True, False):
            hours, found = hourly_usage(day_response(end_labels=end_labels))
            self.assertEqual(found, end_labels)
            self.assertEqual(hours["usage"], dict.fromkeys(range(24), 1.0))
            self.assertEqual(sorted(hours["on_peak"]), [16, 17, 18])
            self.assertNotIn("super_off_peak", hours)

    def test_ambiguous_partial_day_needs_known_labels(self):
        partial = day_response(range(10))
        self.assertEqual(hourly_usage(partial), ({}, None))
        hours, _ = hourly_usage(partial, True)
        self.assertEqual(sorted(hours["usage"]), list(range(10)))

    def test_shorter_intervals_and_bad_responses(self):
        series = [
            {"readTime": f"{m // 60:02d}:{m % 60:02d}", "totalUsage": 0.25}
            for m in range(0, 1440, 15)
        ]
        hours, _ = hourly_usage({"series": series, "periodicity": "15"})
        self.assertEqual(hours["usage"], dict.fromkeys(range(24), 1.0))
        for bad in ({}, {"series": None}, {"series": [None, {"readTime": "x"}]}):
            self.assertEqual(hourly_usage(bad)[0], {})

    def test_range_is_read_by_the_hour(self):
        rows = [
            {"Dt": "2027-02-08T17:30:00", "Usg": 0.5},
            {"Dt": "2027-02-08T17:00:00", "Usg": 0.25},
            {"Dt": "2027-02-08T17:00:00", "Usg": 0.25},  # sent twice
            {"Dt": "2027-02-08T00:00:00", "Usg": 0},
            {"Dt": "2027-02-08T01:00:00", "Usg": -1},
            {"Dt": "2027-02-08T02:00:00", "Usg": ""},
            {"Dt": "2027-02-08T03:00:00+00:00", "Usg": 1},
            {"Dt": "x", "Usg": 1},
            {"Usg": 1},
            None,
        ]
        self.assertEqual(
            range_usage(rows),
            {
                datetime(2027, 2, 8, 0, tzinfo=ARIZONA): 0,
                datetime(2027, 2, 8, 17, tzinfo=ARIZONA): 0.75,
            },
        )
        for bad in ([], [None], [{"Dt": "2027-02-08T00:00:00"}]):
            with self.assertRaises(APSApiError):
                range_usage(bad)

    def test_statistic_id_hides_account_number(self):
        statistic_id = APSStatistics.statistic_id("1234567890", "usage")
        self.assertRegex(statistic_id, r"^aps_usage:[0-9a-f]{8}_usage$")
        self.assertNotIn("1234567890", statistic_id)


class ServiceAgreementTests(unittest.IsolatedAsyncioTestCase):
    async def test_solar_production_meter_is_never_selected(self):
        solar = {"sAID": "", "sPID": "solar", "sAEndDate": ""}
        ended = {"sAID": "old", "sPID": "home", "sAEndDate": "2026-06-30"}
        active = {"sAID": "new", "sPID": "home", "sAEndDate": ""}
        for rows, expected in (
            ([solar, ended, active], "new"),
            ([solar, ended], "old"),
            ([solar], None),
        ):
            payload = {
                "Details": {
                    "profileData": {"B2C_AccessToken": "x", "AccountID": "1"},
                    "AccountDetails": {
                        "getAccountDetailsResponse": {
                            "getAccountDetailsRes": {
                                "getSASPListByAccountID": {
                                    "premiseDetailsList": [{"sASPDetails": rows}]
                                }
                            }
                        }
                    },
                }
            }
            api = APSUsageAPI(MagicMock(), "example", "example")
            response = api._session.get.return_value.__aenter__.return_value
            response.text = AsyncMock(return_value=json.dumps(payload))
            await api._fetch_user_details()
            self.assertEqual(api._sa_id, expected)

    async def test_hourly_request_uses_one_date(self):
        api = APSUsageAPI(MagicMock(), "example", "example")
        api._ensure_authenticated = AsyncMock()
        api._sa_id, api._sp_id = "a", "p"
        response = api._session.get.return_value.__aenter__.return_value
        response.status = 200
        response.json = AsyncMock(return_value={"series": []})
        await api.get_hourly_usage(date(2027, 2, 23))
        url = api._session.get.call_args.args[0]
        self.assertIn("/gethourlyusagecharges?", url)
        self.assertIn("&date=2027-02-23&", url)
        self.assertNotIn("startDate", url)

    async def test_range_request_never_signs_in(self):
        api = APSUsageAPI(MagicMock(), "example", "example")
        api.authenticate = AsyncMock()
        api._refresh = AsyncMock()
        api._account_id, api._sp_id = "1", "p"
        api._premises = [{"premiseID": "x"}]
        response = api._session.request.return_value.__aenter__.return_value
        good = {
            "getHourlyUsageDataResponse": {
                "getHourlyUsageDataRes": {"hourlyUsageDetail": [{"Usg": 1}]}
            }
        }
        first, last = date(2026, 2, 8), date(2027, 2, 7)
        # An expired token is not renewed for this.
        api._b2c_access_token = "SECRET"
        api._token_expiry = datetime(2026, 1, 1, tzinfo=UTC)
        with self.assertRaises(APSApiError):
            await api.get_hourly_range(first, last)
        api._session.request.assert_not_called()

        api._token_expiry = datetime(2100, 1, 1, tzinfo=UTC)
        response.status = 200
        response.text = AsyncMock(return_value=json.dumps(good))
        self.assertEqual(await api.get_hourly_range(first, last), [{"Usg": 1}])
        call = api._session.request.call_args
        self.assertEqual(call.args[0], "POST")
        body = call.kwargs["json"]["getSimpleUsageDataRequest"]["getSimpleUsageDataReq"]
        self.assertEqual(
            (body["deviceId"], body["startDate"], body["endDate"], body["sASPList"]),
            ("p", "2026-02-08", "2027-02-07", {"premiseDetailsList": api._premises}),
        )

        coded = json.dumps(
            {
                "getHourlyUsageDataResponse": {
                    "getHourlyUsageDataRes": {
                        "hourlyUsageDetail": [],
                        "returnCode": "SECRET",
                    }
                }
            }
        )
        for status, text in (
            (401, "{}"),
            (429, ""),
            (302, ""),
            (500, "<html>SECRET</html>"),
            (200, "<html>SECRET</html>"),
            (200, "[]"),
            (200, "{}"),
            (200, '{"getHourlyUsageDataResponse": "SECRET"}'),
            (200, coded),
        ):
            with self.subTest(status=status, text=text):
                response.status = status
                response.text = AsyncMock(return_value=text)
                with (
                    self.assertLogs("custom_components.aps_usage", "DEBUG") as logs,
                    self.assertRaises(APSApiError) as caught,
                ):
                    await api.get_hourly_range(first, last)
                self.assertNotIn(
                    "SECRET", "\n".join(logs.output) + str(caught.exception)
                )
        for error in (TimeoutError("SECRET"), aiohttp.ClientError("SECRET")):
            response.text = AsyncMock(side_effect=error)
            with self.assertRaises(APSApiError) as caught:
                await api.get_hourly_range(first, last)
            self.assertNotIn("SECRET", str(caught.exception))
        api.authenticate.assert_not_awaited()
        api._refresh.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
