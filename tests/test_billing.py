"""Offline APS tests. All examples are synthetic."""

import asyncio
import base64
import json
import unittest
from datetime import date, datetime, timedelta
from http.cookies import SimpleCookie
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
from homeassistant.components.sensor import SensorEntity
from homeassistant.components.sensor.const import DEVICE_CLASS_STATE_CLASSES
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.aps_usage import binary_sensor, sensor
from custom_components.aps_usage.api import (
    APSApiError,
    APSAuthError,
    APSInvalidCredentials,
    APSUsageAPI,
    APSUsageData,
    account_key,
)
from custom_components.aps_usage.billing import (
    billing_details,
    flag,
    minute_of_day,
    number,
    parse_date,
    text,
)
from custom_components.aps_usage.const import DOMAIN
from custom_components.aps_usage.coordinator import APSDataCoordinator
from custom_components.aps_usage.optional import APSOptionalData

TODAY = date(2027, 2, 24)


def device_ids(entity):
    info = entity.device_info
    return info["identifiers"] if isinstance(info, dict) else info.identifiers


def texts(name):
    """Read strings.json or icons.json."""
    return json.loads((Path(binary_sensor.__file__).parent / name).read_text())


def defined_name(entity):
    """Translated names need a platform; registry_smoke.py checks the real ones."""
    platform = "sensor" if isinstance(entity, SensorEntity) else "binary_sensor"
    names = texts("strings.json")["entity"][platform]
    return names[entity.translation_key]["name"]


def service(end="2027-02-08", **kw):
    return {"sAID": "a", "sPID": "p", "billSegmentEndDate": end, **kw}


def account(*agreements, issued="2027-02-08"):
    return {
        "premiseDetailsList": [{"sASPDetails": list(agreements)}],
        "latestBillDetails": {
            "billDate": issued,
            "billPeriodbillingDays": "29",
            "billTotalCurrentChargesAmount": "12.50",
            "isBillPastDue": "N",
            "readType": "Regular",
        },
    }


def usage_data():
    return APSUsageData(
        [
            {"date": "2027-02-07", "totalUsage": 99, "onPeakDemand": 9},
            {
                "date": "2027-02-08",
                "totalUsage": 12,
                "onPeakDemand": 2.7,
                "onPeakDemandChargeAmt": "23.55",
            },
            {
                "date": "2027-02-23",
                "totalUsage": 8,
                "onPeakDemand": 1.4,
                "onPeakDemandChargeAmt": 12,
                "onPeakUsage": "3.2",
                "offPeakUsage": 4,
            },
            {
                "date": "2027-02-24",
                "totalUsage": "",
                "onPeakUsage": "",
                "offPeakUsage": 0,
                "superOffPeakUsage": "0",
                "onPeakDemand": "",
                "hasEstimatedData": "false",
                "hasMissingData": "Y",
            },
            {"date": "2027-02-25", "onPeakDemand": 7},
            {"date": "bad", "totalUsage": 500},
        ],
        [{"billCycleDate": day} for day in ("2027-01-09", "2027-02-08", "2027-02-23")],
        "account",
        "a",
        "p",
        "premise",
        "address",
        today=date(2027, 2, 25),
    )


class BillingTests(unittest.TestCase):
    def test_only_matched_active_service(self):
        for records in [
            [],
            [service(sAEndDate="2027-02-11")],
            [service(sPID="other")],
            [service(sAID="other")],
            [service(), service()],
            [service("invalid")],
            [service("2027-03-01")],
            [service("2027-01-08")],
        ]:
            with self.subTest(records=records):
                self.assertIsNone(
                    billing_details(account(*records), "a", "p", TODAY)[
                        "bill_segment_end_date"
                    ]
                )
        parsed = billing_details(
            account(service(sPID="else"), service()), "a", "p", TODAY
        )
        self.assertEqual(parsed["bill_segment_end_date"], date(2027, 2, 8))

    def test_unconfirmed_date_never_sums_history(self):
        usage = usage_data()
        self.assertIsNone(usage.current_cycle_kwh)
        self.assertIsNone(usage.current_bill_cycle_start)
        self.assertEqual(usage.cycle_peak(), {})
        usage.cycle_start = date(2026, 12, 3)
        self.assertIsNone(usage.current_cycle_kwh)
        usage.cycle_start = date(2027, 2, 8)
        usage.bill_cycle_dates.reverse()
        self.assertEqual(usage.current_cycle_kwh, 20)
        self.assertEqual(
            usage.cycle_peak(),
            {
                "cycle_peak_demand": 2.7,
                "cycle_peak_date": date(2027, 2, 8),
                "cycle_demand_charge": 23.55,
            },
        )
        usage.cycle_start = date(2027, 2, 23)
        self.assertEqual(usage.current_cycle_kwh, 8)
        self.assertEqual(usage.cycle_peak()["cycle_peak_demand"], 1.4)

    def test_holiday_missing_and_zero(self):
        usage = usage_data()
        self.assertIsNone(usage.on_peak_kwh_yesterday)
        self.assertEqual(usage.off_peak_kwh_yesterday, 0)
        self.assertIsNone(usage.yesterday_kwh)
        usage.yesterday["totalUsage"] = 0
        self.assertEqual(usage.yesterday_kwh, 0)
        self.assertEqual(usage.latest_date, "2027-02-24")
        self.assertIsNone(number("NaN"))
        self.assertIsNone(number("inf"))
        self.assertIsNone(flag(""))
        self.assertFalse(flag("false"))
        self.assertTrue(flag("Y"))
        self.assertEqual(parse_date("02/08/2027"), date(2027, 2, 8))

    def test_service_and_issue_dates_can_differ(self):
        parsed = billing_details(
            account(service(), issued="2027-02-09"), "a", "p", TODAY
        )
        self.assertEqual(parsed["bill_segment_end_date"], date(2027, 2, 8))
        self.assertEqual(parsed["bill_date"], date(2027, 2, 9))
        for issued, expected in (
            ("2027-01-08", date(2027, 2, 8)),  # read posted before its bill
            ("", date(2027, 2, 8)),
            ("2027-02-22", date(2027, 2, 8)),
            ("2027-02-23", None),  # read is too old for this bill
        ):
            with self.subTest(issued=issued):
                self.assertEqual(
                    billing_details(account(service(), issued=issued), "a", "p", TODAY)[
                        "bill_segment_end_date"
                    ],
                    expected,
                )

    def test_realistic_statement_markers_and_late_posting(self):
        usage = usage_data()
        usage.bill_cycle_dates = [
            {"billCycleDate": x} for x in ("2026-11-09", "2026-12-09", "2026-12-25")
        ]
        self.assertIsNone(usage.current_bill_cycle_start)
        # Confirm only when a service response arrives, even if several days late.
        usage.cycle_start = billing_details(
            account(service(), issued="2027-02-08"), "a", "p", TODAY
        )["bill_segment_end_date"]
        self.assertEqual(usage.current_bill_cycle_start, "2027-02-08")
        self.assertEqual(usage.current_cycle_kwh, 20)
        usage.cycle_start = date(2027, 2, 25)
        self.assertIsNone(usage.current_cycle_kwh)
        self.assertEqual(usage.cycle_peak(), {})

    def test_billing_fields_and_service_isolation(self):
        data = account(
            service(sAStartDate="01/01/2025", sARatePlanEffDate="2025-01-02")
        )
        bill = data["latestBillDetails"]
        bill.update(
            {
                "averageTemperature": "57",
                "billTotalAdjustmentsAmount": "-2.23",
                "isBillReadyForview": "true",
                "latePayChargeDate": "03/10/2027",
                "billTotalCorrectionsAmount": 0,
                "autoPayExtractionDate": "",
                "autoPayAmount": None,
            }
        )
        parsed = billing_details(data, "a", "p", TODAY)
        self.assertEqual(parsed["service_start"], date(2025, 1, 1))
        self.assertEqual(parsed["rate_plan_start"], date(2025, 1, 2))
        self.assertEqual(parsed["bill_average_temperature"], 57)
        for blank in ("0", 0, "0.0", ""):
            bill["averageTemperature"] = blank
            self.assertIsNone(
                billing_details(data, "a", "p", TODAY)["bill_average_temperature"]
            )
        self.assertEqual(parsed["bill_adjustments"], -2.23)
        self.assertTrue(parsed["bill_ready"])
        self.assertEqual(parsed["bill_corrections"], 0)
        self.assertIsNone(parsed["auto_pay_date"])
        self.assertEqual(parsed["late_payment_charge_date"], date(2027, 3, 10))
        self.assertIsNone(billing_details({}, "a", "p", TODAY)["bill_segment_end_date"])
        self.assertIsNone(
            billing_details({"premiseDetailsList": [None]}, "a", "p", TODAY)[
                "bill_segment_end_date"
            ]
        )

    def test_dates_and_missing_daily_usage(self):
        usage = usage_data()
        usage.today = date(2027, 2, 27)
        self.assertIsNone(usage.yesterday_kwh)
        self.assertIsNone(usage.off_peak_kwh_yesterday)
        self.assertIsNone(parse_date("2026-13-01"))
        self.assertIsNone(parse_date(False))
        self.assertIsNone(number(True))

    def test_latest_date_is_never_today(self):
        # APS says nothing is missing from a day that has only begun.
        rows = [
            {"date": "2027-02-23", "totalUsage": 8},
            {"date": "2027-02-24", "totalUsage": 1, "hasMissingData": "false"},
        ]
        usage = APSUsageData(rows, [], *[""] * 5, today=TODAY)
        self.assertEqual(usage.latest_date, "2027-02-23")
        usage.today = date(2027, 2, 25)
        self.assertEqual(usage.latest_date, "2027-02-24")
        usage.today = date(2027, 2, 23)
        self.assertIsNone(usage.latest_date)

    def test_period_covers_complete_days_only(self):
        rows = [
            {"date": (TODAY - timedelta(days=n)).isoformat(), "totalUsage": 10}
            for n in range(40)
        ]
        rows[0]["totalUsage"] = 1  # today's first hour
        usage = APSUsageData(rows, [], *[""] * 5, today=TODAY)
        self.assertEqual(usage.period_kwh(30), 300)
        # The cycle total is a running one, so it does include today.
        usage.cycle_start = TODAY - timedelta(days=2)
        self.assertEqual(usage.current_cycle_kwh, 21)
        # Still 30 days while APS has not posted yesterday.
        rows[1]["totalUsage"] = ""
        self.assertEqual(usage.period_kwh(30), 300)
        self.assertIsNone(APSUsageData(rows[:2], [], *[""] * 5, TODAY).period_kwh(30))

    def test_shortened_history_is_not_a_total(self):
        first = TODAY - timedelta(days=30)
        rows = [
            {
                "date": (first + timedelta(days=n)).isoformat(),
                "totalUsage": 10,
                "onPeakDemand": 2,
            }
            for n in range(30)
        ]
        usage = APSUsageData(rows, [], *[""] * 5, TODAY, first)
        self.assertEqual(usage.period_kwh(30), 300)
        usage.cycle_start = first
        self.assertEqual(usage.current_cycle_kwh, 300)
        usage.cycle_start = first - timedelta(days=1)
        self.assertIsNone(usage.current_cycle_kwh)
        self.assertEqual(usage.cycle_peak(), {})
        rows[-1]["totalUsage"] = ""  # so the 30 days begin before the first one
        self.assertIsNone(usage.period_kwh(30))
        self.assertEqual(usage.yesterday_value("onPeakDemand"), 2)

    def test_end_of_year_and_revision(self):
        rows = [
            {"date": "2028-01-02", "totalUsage": "1.1", "onPeakDemand": "1.2"},
            {"date": "2027-12-31", "totalUsage": "5", "onPeakDemand": "1.2"},
            {"date": "2027-12-31", "totalUsage": "4", "onPeakDemand": "1.2"},
            {"date": "2027-12-08", "totalUsage": "12", "onPeakDemand": "4"},
            {"date": "2028-01-03", "totalUsage": 0},
        ]
        usage = APSUsageData(rows, [], *[""] * 5, today=date(2028, 1, 3))
        usage.cycle_start = date(2027, 12, 9)
        self.assertEqual(usage.current_cycle_kwh, 5.1)
        self.assertEqual(usage.cycle_peak()["cycle_peak_date"], date(2027, 12, 31))
        self.assertIsNone(usage.cycle_peak()["cycle_demand_charge"])
        self.assertEqual(usage.today_kwh, 0)

    def test_daily_charge_and_blank(self):
        row = usage_data()
        row.cycle_start = date(2027, 2, 8)
        row.days[date(2027, 2, 23)]["onPeakDemand"] = 4.1
        self.assertEqual(row.cycle_peak()["cycle_demand_charge"], 12)
        self.assertIsNone(number(" "))
        self.assertTrue(flag("YES"))
        self.assertFalse(flag("No"))

    def test_unreadable_values_are_unknown(self):
        for label in (None, "", "noon", "13:00 PM", "24:00", "10:75"):
            self.assertIsNone(minute_of_day(label), label)
        self.assertEqual(minute_of_day("12:30 AM"), 30)
        for value in (True, None, "nan", "inf", "12 kWh", 10**400):
            self.assertIsNone(number(value), value)
        for value, expected in ((True, None), ({}, None), (12, "12"), ("a", "a")):
            self.assertEqual(text(value), expected)
        for services, latest in ((None, None), ([], []), ({}, "none")):
            data = {"premiseDetailsList": services, "latestBillDetails": latest}
            for response in (services, data):
                self.assertIsNone(
                    billing_details(response, "a", "p", TODAY)["bill_segment_end_date"]
                )


class PlatformTests(unittest.IsolatedAsyncioTestCase):
    async def test_response_to_device(self):
        usage = usage_data()
        api = APSUsageAPI(MagicMock(), "example", "example")
        api._ensure_authenticated = AsyncMock()
        api._web_session = True
        api._sa_id, api._sp_id = "a", "p"
        api.get_daily_usage = AsyncMock(return_value=usage)
        result = {
            "getSASPListByAccountID": account(
                service("2027-02-08"), issued="2027-02-08"
            ),
            "getAccountFinancialDetails": {
                "newCharges": "0.00",
                "lastPayDt": "02/01/2027",
            },
        }
        payload = {
            "Details": {
                "AccountDetails": {
                    "getAccountDetailsResponse": {"getAccountDetailsRes": result}
                },
                "profileData": {"autoPay": "Y"},
            }
        }
        response = api._session.get.return_value.__aenter__.return_value
        response.raise_for_status = MagicMock()
        response.status = 200
        response.text = AsyncMock(return_value=json.dumps(payload))
        coordinator = SimpleNamespace(
            api=api,
            optional=APSOptionalData(api),
            data=None,
            last_update_success=True,
            async_update_listeners=MagicMock(),
            reading=asyncio.Lock(),
        )
        with patch("custom_components.aps_usage.api.datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime(2027, 2, 25)
            coordinator.data = await APSDataCoordinator._async_update_data(coordinator)
            await APSDataCoordinator.async_load_optional(coordinator)
        api.get_daily_usage.assert_awaited_once()
        api._session.get.assert_called_once()
        entry = SimpleNamespace(unique_id="demo", runtime_data=coordinator)
        prefix = account_key("demo") + "_"
        sensors = []

        def add(entities, **kwargs):
            sensors.extend(entities)

        for platform in (sensor, binary_sensor):
            await platform.async_setup_entry(None, entry, add)
        by_id = {entity.unique_id: entity for entity in sensors}
        self.assertEqual(len(by_id), len(sensors))
        for entity in sensors:
            self.assertEqual(device_ids(entity), {(DOMAIN, account_key("demo"))})
            self.assertTrue(defined_name(entity))
            self.assertTrue(entity.available)
            if isinstance(entity, sensor.SensorEntity):
                _ = entity.native_value
                if entity.device_class and entity.state_class:
                    self.assertIn(
                        entity.state_class,
                        DEVICE_CLASS_STATE_CLASSES[entity.device_class],
                    )
            else:
                _ = entity.is_on
        for suffix in (
            "yesterday_kwh",
            "current_cycle_kwh",
            "thirty_day_kwh",
            "on_peak_yesterday",
            "off_peak_yesterday",
            "balance",
            "due_date",
            "last_payment",
        ):
            self.assertIn(prefix + suffix, by_id)
        self.assertEqual(
            by_id[prefix + "bill_segment_end_date"].native_value, date(2027, 2, 8)
        )
        self.assertEqual(by_id[prefix + "billing_days"].native_value, 29)
        self.assertEqual(by_id[prefix + "bill_charges"].native_value, 12.5)
        self.assertEqual(by_id[prefix + "new_charges"].native_value, 0)
        self.assertTrue(by_id[prefix + "auto_pay"].is_on)
        self.assertFalse(by_id[prefix + "bill_past_due"].is_on)
        self.assertFalse(by_id[prefix + "hasEstimatedData"].is_on)
        self.assertTrue(by_id[prefix + "hasMissingData"].is_on)
        self.assertEqual(by_id[prefix + "yesterday_super_off_peak"].native_value, 0)
        self.assertEqual(
            by_id[prefix + "current_cycle_kwh"].extra_state_attributes[
                "bill_cycle_dates"
            ],
            ["2027-01-09", "2027-02-08", "2027-02-23"],
        )
        coordinator.last_update_success = False
        self.assertTrue(all(not e.available for e in sensors))

    async def test_failed_updates(self):
        """Only a rejected password asks the user to sign in again."""
        for error, expected in (
            (APSInvalidCredentials("no"), ConfigEntryAuthFailed),
            (APSAuthError("limited"), UpdateFailed),
            (aiohttp.ClientConnectionError("offline"), UpdateFailed),
            (TimeoutError(), UpdateFailed),
            (KeyError("changed"), UpdateFailed),
        ):
            for failing in ("get_financial_data", "get_daily_usage"):
                api = MagicMock()
                api.get_financial_data = AsyncMock(return_value={})
                api.get_daily_usage = AsyncMock(return_value=usage_data())
                setattr(api, failing, AsyncMock(side_effect=error))
                with (
                    self.subTest(error=error, failing=failing),
                    self.assertRaises(expected),
                ):
                    await APSDataCoordinator._async_update_data(
                        SimpleNamespace(
                            api=api,
                            optional=APSOptionalData(api),
                            reading=asyncio.Lock(),
                        )
                    )

    async def test_no_data_and_unreadable_amounts_are_unknown(self):
        amounts = {"outstanding_balance": "n/a", "last_payment_amount": ""}
        for data in (None, {"usage": None, "financial": amounts}):
            coordinator = SimpleNamespace(data=data, last_update_success=False)
            entry = SimpleNamespace(unique_id="demo", runtime_data=coordinator)
            entities = []
            await sensor.async_setup_entry(None, entry, entities.extend)
            for entity in entities[:8]:
                with self.subTest(entity=entity.unique_id, data=data):
                    self.assertIsNone(entity.native_value)
                    self.assertNotIn("latest_data_date", entity.extra_state_attributes)

    async def test_every_entity_has_a_name_and_flags_have_worded_states(self):
        strings = texts("strings.json")
        self.assertEqual(strings, texts("translations/en.json"))
        coordinator = SimpleNamespace(data=None, last_update_success=False)
        entry = SimpleNamespace(unique_id="demo", runtime_data=coordinator)
        icons = texts("icons.json")["entity"]
        for platform in (sensor, binary_sensor):
            domain = platform.__name__.rsplit(".", 1)[1]
            entities = []
            await platform.async_setup_entry(None, entry, entities.extend)
            keys = {entity.translation_key for entity in entities}
            self.assertEqual(keys, set(strings["entity"][domain]))
            self.assertLessEqual(set(icons[domain]), keys)
            # Without a device class, only icons.json can supply an icon.
            for entity in entities:
                if entity.device_class is None:
                    self.assertIn(entity.translation_key, icons[domain])
        for value in strings["entity"]["binary_sensor"].values():
            self.assertEqual(set(value["state"]), {"on", "off"})

    async def test_two_config_entries_never_share_devices(self):
        ids = set()
        for key in ("one", "two"):
            entities = []
            coordinator = SimpleNamespace(
                data={"usage": usage_data(), "financial": {}}, last_update_success=True
            )
            entry = SimpleNamespace(unique_id=key, runtime_data=coordinator)

            def add(batch, collected=entities, **kwargs):
                collected.extend(batch)

            for platform in (sensor, binary_sensor):
                await platform.async_setup_entry(None, entry, add)
            for e in entities:
                self.assertEqual(device_ids(e), {(DOMAIN, account_key(key))})
                self.assertNotIn(e.unique_id, ids)
                ids.add(e.unique_id)
                if isinstance(e, sensor.SensorEntity):
                    _ = e.native_value
                else:
                    _ = e.is_on
            self.assertEqual(len({defined_name(e) for e in entities}), len(entities))

    async def test_account_switch_and_invalid_refresh(self):
        api = APSUsageAPI(MagicMock(), "example", "example")
        api._account_id = "first"
        api._ensure_authenticated = AsyncMock()
        api._web_session = True
        response = api._session.get.return_value.__aenter__.return_value
        response.raise_for_status = MagicMock()
        for raw in (
            "invalid",
            "{}",
            json.dumps(
                {
                    "Details": {
                        "profileData": {"AccountID": "second"},
                        "AccountDetails": {
                            "getAccountDetailsResponse": {
                                "getAccountDetailsRes": {
                                    "getAccountFinancialDetails": {
                                        "currentBalance": "0"
                                    }
                                }
                            }
                        },
                    }
                }
            ),
        ):
            with self.subTest(raw=raw):
                response.text = AsyncMock(return_value=raw)
                with self.assertRaises(APSApiError):
                    await api.get_financial_data()

    async def test_sign_in_diagnostics_never_log_values(self):
        def reply(payload, cookie):
            response = MagicMock(status=200, history=())
            response.text = AsyncMock(return_value=json.dumps(payload))
            response.cookies = SimpleCookie(cookie)
            context = MagicMock()
            context.__aenter__ = AsyncMock(return_value=response)
            context.__aexit__ = AsyncMock(return_value=None)
            return context

        body = base64.urlsafe_b64encode(b'{"exp": 4102444800}').decode()
        token = f"SECRET.{body}.SECRET"
        session = MagicMock()
        session.post.return_value = reply(
            {"isLoginSuccess": True, "Claims": {"refresh_token": "SECRET"}},
            "auth=SECRET; Max-Age=1200",
        )
        session.get.side_effect = [
            reply({}, "sid=SECRET"),
            reply({"Details": {"profileData": {"B2C_AccessToken": token}}}, ""),
        ]
        api = APSUsageAPI(session, "SECRET", "SECRET")
        with self.assertLogs("custom_components.aps_usage.api", "DEBUG") as logs:
            await api.authenticate()
        output = "\n".join(logs.output)
        for expected in (
            "refresh_token",
            "'auth': '1200'",
            "'sid': 'session'",
            "2100-",
        ):
            self.assertIn(expected, output)
        self.assertNotIn("SECRET", output)
        self.assertNotIn(body, output)

    async def test_setup_unload_and_reload(self):
        from homeassistant.const import Platform

        from custom_components.aps_usage import async_setup_entry, async_unload_entry

        hass = SimpleNamespace(
            config_entries=SimpleNamespace(
                async_forward_entry_setups=AsyncMock(),
                async_unload_platforms=AsyncMock(return_value=True),
            ),
        )
        entry = SimpleNamespace(
            entry_id="demo",
            data={"username": "test", "password": "example"},
            async_on_unload=MagicMock(),
            async_create_background_task=MagicMock(),
        )
        with (
            patch("custom_components.aps_usage.async_create_clientsession"),
            patch("custom_components.aps_usage.APSStatistics", MagicMock()),
            patch("custom_components.aps_usage.APSDataCoordinator") as make,
        ):
            for _ in range(2):
                coordinator = make.return_value = MagicMock()
                coordinator.async_config_entry_first_refresh = AsyncMock()
                self.assertTrue(await async_setup_entry(hass, entry))
                coordinator.async_config_entry_first_refresh.assert_awaited_once()
                self.assertEqual(
                    hass.config_entries.async_forward_entry_setups.await_args.args[1],
                    [Platform.SENSOR, Platform.BINARY_SENSOR],
                )
                self.assertIs(entry.runtime_data, coordinator)
                self.assertTrue(await async_unload_entry(hass, entry))
                self.assertEqual(
                    hass.config_entries.async_unload_platforms.await_args.args[1],
                    [Platform.SENSOR, Platform.BINARY_SENSOR],
                )
