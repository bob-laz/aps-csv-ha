"""The diagnostics file must explain a problem without revealing the account."""

import json
import unittest
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import aiohttp
from test_refresh import LATER, TODAY, reply, token

from custom_components.aps_usage.api import APSUsageAPI
from custom_components.aps_usage.coordinator import APSDataCoordinator
from custom_components.aps_usage.diagnostics import async_get_config_entry_diagnostics
from custom_components.aps_usage.optional import APSOptionalData
from custom_components.aps_usage.statistics import APSStatistics

YESTERDAY = (TODAY - timedelta(days=1)).isoformat()
SECRETS = {
    "username": "SECRET-user",
    "password": "SECRET-password",
    "AccountID": "SECRET-account",
    "emailAddress": "SECRET@example.com",
    "PersonId": "SECRET-person",
    "refresh_token": "SECRET-refresh",
}
SERVICE = {
    "sAID": "SECRET-agreement",
    "sPID": "SECRET-point",
    "sAEndDate": "",
    "meterBadgeNumber": "SECRET-meter",
    "premiseAddress": "SECRET street",
    "sAStartDate": "2021-01-01",
}
DETAILS = {
    "Details": {
        "profileData": {**SECRETS, "B2C_AccessToken": token(LATER)},
        "AccountDetails": {
            "getAccountDetailsResponse": {
                "getAccountDetailsRes": {
                    "getAccountFinancialDetails": {
                        "currentBalance": "987.65",
                        "newField": "SECRET-new",
                    },
                    "getSASPListByAccountID": {
                        "premiseDetailsList": [
                            {
                                "premiseID": "SECRET-premise",
                                "sASPDetails": [
                                    SERVICE,
                                    {**SERVICE, "sAEndDate": "2020-01-01"},
                                ],
                            }
                        ],
                        "latestBillDetails": {"readType": "SECRET-type"},
                    },
                }
            }
        },
    }
}
USAGE = {
    "series": [
        {"date": YESTERDAY, "totalUsage": "876.54", "onPeakUsage": ""},
        {"date": TODAY.isoformat(), "totalUsage": 1, "note": "SECRET-note"},
    ]
}


def make_entry():
    api = APSUsageAPI(MagicMock(), SECRETS["username"], SECRETS["password"])
    coordinator = SimpleNamespace(
        api=api,
        optional=APSOptionalData(api),
        statistics=None,
        data=None,
        last_exception=None,
        last_update_success=False,
    )
    return api, SimpleNamespace(runtime_data=coordinator, data=SECRETS)


class DiagnosticsTests(unittest.IsolatedAsyncioTestCase):
    async def diagnose(self, entry):
        result = await async_get_config_entry_diagnostics(None, entry)
        text = json.dumps(result)
        for private in ("SECRET", "987.65", "876.54"):
            self.assertNotIn(private, text)
        return result

    async def test_working_account(self):
        api, entry = make_entry()
        api._session.post.return_value = reply(
            {"isLoginSuccess": True, "redirectUrl": "https://example.com/?u=SECRET"}
        )
        api._session.get.side_effect = lambda url, **_: reply(
            USAGE if "getdailyusagecharges" in url else DETAILS
        )
        api._session.request.side_effect = lambda *_, **__: reply(
            {"message": "SECRET"}, 400
        )
        coordinator = entry.runtime_data
        coordinator.data = await APSDataCoordinator._async_update_data(coordinator)
        coordinator.last_update_success = True
        coordinator.statistics = APSStatistics(None, api, SECRETS["username"])
        coordinator.statistics._imported = {TODAY: 876.54}

        result = await self.diagnose(entry)
        requests = result["api"]["requests"]
        self.assertEqual(requests["sign_in"]["count"], 1)
        self.assertIsNone(requests["sign_in"]["last_not_200"])
        self.assertEqual(requests["getdailyusagecharges"]["last"]["result"], 200)
        self.assertEqual(requests["getactiveincidents"]["last"]["result"], 400)
        self.assertTrue(result["api"]["token_valid"])
        self.assertTrue(result["api"]["has_refresh_token"])
        self.assertEqual(result["api"]["service_agreements"], 2)
        self.assertEqual(result["api"]["active_service_agreements"], 1)
        self.assertEqual(result["usage"]["days"], 2)
        self.assertEqual(result["usage"]["latest_complete_day"], YESTERDAY)
        self.assertEqual(
            result["usage"]["days_with_field"], {"date": 2, "note": 1, "totalUsage": 2}
        )
        self.assertTrue(result["known_values"]["outstanding_balance"])
        self.assertFalse(result["known_values"]["due_date"])
        self.assertEqual(result["hourly_statistics"]["days_imported"], 1)

    async def test_failed_requests_are_named(self):
        api, entry = make_entry()
        api._session.post.return_value = reply({"error": "SECRET"}, 429)
        coordinator = entry.runtime_data
        try:
            await APSDataCoordinator._async_update_data(coordinator)
        except Exception as err:  # noqa: BLE001
            coordinator.last_exception = err
        result = await self.diagnose(entry)
        self.assertEqual(result["last_error"], ["UpdateFailed", "APSAuthError"])
        self.assertEqual(
            result["api"]["requests"]["sign_in"]["last_not_200"]["result"], 429
        )
        self.assertFalse(result["api"]["token_valid"])
        self.assertIsNone(result["usage"])

        api._b2c_access_token = token(LATER)
        api._token_expiry = datetime.now(UTC) + timedelta(hours=1)
        api._sa_id, api._sp_id = SERVICE["sAID"], SERVICE["sPID"]
        for method, name, call in (
            ("get", "getdailyusagecharges", api.get_daily_usage),
            ("request", "getactiveincidents", api.get_outage),
        ):
            getattr(api._session, method).side_effect = aiohttp.ClientConnectionError(
                "SECRET"
            )
            with self.assertRaises(Exception):  # noqa: B017
                await call()
            result = await self.diagnose(entry)
            self.assertEqual(
                result["api"]["requests"][name]["last"]["result"],
                "ClientConnectionError",
            )

    async def test_not_loaded(self):
        self.assertEqual(
            await self.diagnose(SimpleNamespace(data=SECRETS)), {"loaded": False}
        )
