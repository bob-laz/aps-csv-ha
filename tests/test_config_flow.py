"""Setup and password prompts in a real Home Assistant. All accounts are synthetic."""

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
from homeassistant import bootstrap, config_entries, core, loader, setup
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.recorder import async_initialize_recorder
from homeassistant.util import slugify

from custom_components.aps_usage.api import (
    APSAuthError,
    APSInvalidCredentials,
    APSUsageAPI,
)
from custom_components.aps_usage.const import DOMAIN
from custom_components.aps_usage.statistics import APSStatistics
from tests.test_billing import usage_data

LOGIN = {"username": "example", "password": "old"}
FAILURES = (
    (APSInvalidCredentials("rejected"), "invalid_auth"),
    (APSAuthError("HTTP 403"), "cannot_connect"),
    (aiohttp.ClientError(), "cannot_connect"),
    (TimeoutError(), "cannot_connect"),
    (ValueError("surprise"), "unknown"),
)


class LoginResponseTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_an_explicit_rejection_blames_the_password(self):
        for status, body, rejected in (
            (200, {"isLoginSuccess": False, "error": "SECRET"}, True),
            (200, {"isLoginSuccess": None}, False),
            (200, {}, False),
            (403, {"isLoginSuccess": False}, True),
            (429, {"isLoginSuccess": False}, False),
            (500, {"isLoginSuccess": False}, False),
            (403, {"isLoginSuccess": True}, False),
            (200, [], False),
            (503, "<html>", False),
        ):
            with self.subTest(status=status, body=body):
                session = MagicMock()
                response = session.post.return_value.__aenter__.return_value
                response.status = status
                response.cookies = {}
                raw = body if isinstance(body, str) else json.dumps(body)
                response.text = AsyncMock(return_value=raw)
                with self.assertRaises(APSAuthError) as caught:
                    await APSUsageAPI(session, "example", "old").authenticate()
                self.assertEqual(
                    isinstance(caught.exception, APSInvalidCredentials), rejected
                )
                self.assertNotIn("SECRET", str(caught.exception))


class FlowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name).resolve()
        (path / "custom_components").symlink_to(Path("custom_components").resolve())
        self.hass = hass = core.HomeAssistant(str(path))
        self.addAsyncCleanup(hass.async_stop, force=True)
        hass.config.skip_pip = True
        loader.async_setup(hass)
        hass.config_entries = config_entries.ConfigEntries(hass, {})
        await loader.async_get_custom_components(hass)
        await bootstrap.async_load_base_functionality(hass)
        async_initialize_recorder(hass)
        self.assertTrue(await setup.async_setup_component(hass, DOMAIN, {}))
        await hass.config_entries.async_initialize()

        self.account = "account-1"
        self.sign_in = AsyncMock()
        self.usage = AsyncMock(side_effect=lambda *_: usage_data())
        for target, name, value in (
            (APSUsageAPI, "authenticate", self.sign_in),
            (APSUsageAPI, "get_account_id", AsyncMock(side_effect=self.get_account)),
            (APSUsageAPI, "get_daily_usage", self.usage),
            (APSUsageAPI, "get_financial_data", AsyncMock(side_effect=dict)),
            (APSStatistics, "async_update", AsyncMock()),
        ):
            patcher = patch.object(target, name, new=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for module in ("", ".config_flow"):
            patcher = patch(
                f"custom_components.{DOMAIN}{module}.async_create_clientsession"
            )
            patcher.start()
            self.addCleanup(patcher.stop)

    async def get_account(self):
        return self.account

    async def submit(self, **changes):
        flow = await self.hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "user"}
        )
        self.assertEqual((flow["type"], flow["step_id"]), ("form", "user"))
        return await self.answer(flow, {**LOGIN, **changes})

    async def answer(self, flow, data):
        result = await self.hass.config_entries.flow.async_configure(
            flow["flow_id"], data
        )
        await self.hass.async_block_till_done()
        return result

    def entries(self):
        return self.hass.config_entries.async_entries(DOMAIN)

    def prompts(self):
        return self.hass.config_entries.flow.async_progress_by_handler(DOMAIN)

    async def test_setup_recovers_from_every_error(self):
        self.sign_in.side_effect = FAILURES[0][0]
        result = await self.submit()
        for failure, error in FAILURES:
            with self.subTest(error=error, failure=failure):
                self.sign_in.side_effect = failure
                result = await self.answer(result, LOGIN)
                self.assertEqual(result["errors"], {"base": error})
        self.sign_in.side_effect = None
        self.account = None
        result = await self.answer(result, LOGIN)
        self.assertEqual(result["errors"], {"base": "unknown"})
        self.account = 12345
        result = await self.answer(result, LOGIN)
        self.assertEqual(result["type"], "create_entry")
        self.assertEqual(result["title"], "example")
        self.assertEqual(result["data"], LOGIN)
        [entry] = self.entries()
        self.assertEqual(entry.unique_id, "12345")
        self.assertIs(entry.state, ConfigEntryState.LOADED)

    async def test_same_account_is_added_once(self):
        await self.submit()
        for changes in ({}, {"username": "second login"}):
            with self.subTest(changes=changes):
                result = await self.submit(**changes)
                self.assertEqual(result["type"], "abort")
                self.assertEqual(result["reason"], "already_configured")
        self.assertEqual(len(self.entries()), 1)

    async def test_rejected_password_stops_polling_and_asks(self):
        await self.submit()
        [entry] = self.entries()
        coordinator = entry.runtime_data
        self.assertIsNotNone(coordinator._unsub_refresh)

        # An outage keeps polling and asks nothing.
        self.usage.side_effect = APSAuthError("HTTP 403")
        await coordinator.async_refresh()
        await self.hass.async_block_till_done()
        self.assertEqual(self.prompts(), [])
        self.assertIsNotNone(coordinator._unsub_refresh)

        self.usage.side_effect = APSInvalidCredentials("rejected")
        await coordinator.async_refresh()
        await self.hass.async_block_till_done()
        [prompt] = self.prompts()
        self.assertEqual(prompt["step_id"], "reauth_confirm")
        self.assertIsNone(coordinator._unsub_refresh)

        result = prompt
        for failure, error in FAILURES:
            with self.subTest(error=error, failure=failure):
                self.sign_in.side_effect = failure
                result = await self.answer(result, {"password": "typo"})
                self.assertEqual(result["errors"], {"base": error})
                self.assertEqual(entry.data, LOGIN)
        self.sign_in.side_effect = None
        self.usage.side_effect = lambda *_: usage_data()
        result = await self.answer(result, {"password": "new"})
        self.assertEqual(result["reason"], "reauth_successful")
        self.assertEqual(entry.data, {**LOGIN, "password": "new"})
        self.assertEqual(self.entries(), [entry])
        self.assertIs(entry.state, ConfigEntryState.LOADED)
        self.assertEqual(self.prompts(), [])

    async def test_rejected_password_at_startup_asks_instead_of_retrying(self):
        self.usage.side_effect = APSInvalidCredentials("rejected")
        await self.submit()
        [entry] = self.entries()
        self.assertIs(entry.state, ConfigEntryState.SETUP_ERROR)
        self.assertEqual(len(self.prompts()), 1)

    async def test_password_for_another_account_is_not_saved(self):
        await self.submit()
        [entry] = self.entries()
        self.usage.side_effect = APSInvalidCredentials("rejected")
        await entry.runtime_data.async_refresh()
        await self.hass.async_block_till_done()
        [prompt] = self.prompts()
        self.account = "account-2"
        result = await self.answer(prompt, {"password": "new"})
        self.assertEqual(result["reason"], "wrong_account")
        self.assertEqual(entry.data, LOGIN)
        self.assertEqual(entry.unique_id, "account-1")

    async def test_second_account_gets_its_own_names(self):
        accounts = (
            ("example", "APS Usage", None),
            ("other@one.example", "APS Usage other", "other"),
            ("other@two.example", "APS Usage other@two.example", "other@two.example"),
        )
        with patch(
            f"custom_components.{DOMAIN}.APSStatistics", wraps=APSStatistics
        ) as statistics:
            for number, (username, _, _) in enumerate(accounts):
                self.account = f"account-{number}"
                await self.submit(username=username)
        self.assertEqual(
            [call.args[2] for call in statistics.call_args_list],
            [label for _, _, label in accounts],
        )
        devices = dr.async_get(self.hass)
        entities = er.async_get(self.hass)
        for entry, (_, name, _) in zip(self.entries(), accounts, strict=True):
            self.assertIs(entry.state, ConfigEntryState.LOADED)
            [device] = dr.async_entries_for_config_entry(devices, entry.entry_id)
            self.assertEqual(device.name, name)
            for entity in er.async_entries_for_config_entry(entities, entry.entry_id):
                self.assertEqual(entity.device_id, device.id)
                expected = slugify(f"{name} {entity.original_name}")
                self.assertEqual(entity.entity_id, f"{entity.domain}.{expected}")

    async def test_second_account_gets_its_own_statistic_names(self):
        for label, expected in (
            (None, "APS hourly usage"),
            ("other", "APS hourly usage (other)"),
        ):
            stats = APSStatistics(self.hass, MagicMock(), label)
            stats._sum_before = AsyncMock(return_value=(0.0, True))
            with patch(
                f"custom_components.{DOMAIN}.statistics.async_add_external_statistics"
            ) as add:
                await stats._write("account", {date(2027, 2, 1): {}})
            self.assertEqual(add.call_args_list[0].args[1]["name"], expected)

    async def test_adding_an_account_again_restores_its_entities(self):
        self.account = "1234567890"
        await self.submit()
        registry = er.async_get(self.hass)
        renamed = "sensor.my_usage"
        registry.async_update_entity(
            "sensor.aps_usage_yesterday_usage", new_entity_id=renamed
        )
        [entry] = self.entries()
        before = {e.entity_id: e.unique_id for e in registry.entities.values()}
        self.assertIn(renamed, before)
        self.assertNotIn("1234567890", "".join(before.values()))

        await self.hass.config_entries.async_remove(entry.entry_id)
        await self.hass.async_block_till_done()
        self.assertEqual(len(registry.entities), 0)
        await self.submit()
        self.assertNotEqual(self.entries()[0].entry_id, entry.entry_id)
        after = {e.entity_id: e.unique_id for e in registry.entities.values()}
        self.assertEqual(after, before)
