"""Hourly coordinator for APS usage and billing."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import APSAuthError, APSInvalidCredentials, APSUsageAPI
from .billing import parse_date, text
from .const import DAYS_OF_HISTORY, DOMAIN, UPDATE_INTERVAL_SECONDS
from .models import APSData, FinancialData, OptionalValues
from .optional import APSOptionalData
from .statistics import APSStatistics

_LOGGER = logging.getLogger(__name__)

type APSConfigEntry = ConfigEntry[APSDataCoordinator]


def _update_failed(key: str, err: Exception) -> UpdateFailed:
    """Word the error in strings.json. Some exceptions have no text of their own."""
    return UpdateFailed(
        translation_domain=DOMAIN,
        translation_key=key,
        translation_placeholders={"error": str(err) or type(err).__name__},
    )


async def _with_optional(optional: APSOptionalData, data: APSData) -> APSData:
    values = await optional.async_update(data["usage"], data["financial"])
    return {"usage": data["usage"], "financial": {**data["financial"], **values}}


class APSDataCoordinator(DataUpdateCoordinator[APSData]):
    """Coordinator fetching both usage and financial data on a schedule."""

    def __init__(
        self, hass: HomeAssistant, entry: APSConfigEntry, api: APSUsageAPI
    ) -> None:
        self.api = api
        self.optional = APSOptionalData(api)
        self.statistics: APSStatistics | None = None
        # Updates wait for the optional data of the setup, so neither replaces newer data
        self.reading = asyncio.Lock()
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=UPDATE_INTERVAL_SECONDS),
        )

    async def _async_update_data(self) -> APSData:
        """Fetch usage + financial data and return combined dict."""
        try:
            async with self.reading:
                # Billing first: it finds the service agreement that usage is read for.
                account = await self.api.get_financial_data()
                usage = await self.api.get_daily_usage(DAYS_OF_HISTORY)
                usage.cycle_start = account.get("bill_segment_end_date")
                rate_plans = (
                    text(row.get("effRateSchedule")) for row in reversed(usage.series)
                )
                financial: FinancialData = {
                    **OptionalValues(),
                    **account,
                    **usage.cycle_peak(),
                    "latest_usage_date": parse_date(usage.latest_date),
                    "rate_plan": next((plan for plan in rate_plans if plan), None),
                }
                data: APSData = {"usage": usage, "financial": financial}
                if self.data is None:
                    return data  # Setup calls async_load_optional once entities exist.
                return await _with_optional(self.optional, data)
        except APSInvalidCredentials as err:
            # Stops polling, so a changed password is not retried until APS locks
            # the account, and asks the user for the new one.
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            ) from err
        except APSAuthError as err:
            raise _update_failed("cannot_sign_in", err) from err
        except aiohttp.ClientError as err:
            raise _update_failed("cannot_connect", err) from err
        except Exception as err:
            raise _update_failed("unexpected_error", err) from err

    async def async_load_optional(self) -> None:
        """Add the optional data after setup, which should not wait for it."""
        async with self.reading:
            self.data = await _with_optional(self.optional, self.data)
            self.async_update_listeners()
