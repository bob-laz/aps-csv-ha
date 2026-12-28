"""Hourly coordinator for APS usage and billing."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import APSAuthError, APSInvalidCredentials, APSUsageAPI, APSUsageData
from .billing import parse_date
from .const import DAYS_OF_HISTORY, DOMAIN, UPDATE_INTERVAL_SECONDS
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


class APSDataCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Coordinator fetching both usage and financial data on a schedule."""

    def __init__(
        self, hass: HomeAssistant, entry: APSConfigEntry, api: APSUsageAPI
    ) -> None:
        self.api = api
        self.optional = APSOptionalData(api)
        self.statistics: APSStatistics | None = None
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=UPDATE_INTERVAL_SECONDS),
        )

    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch usage + financial data and return combined dict."""
        try:
            # Billing first: it finds the service agreement that usage is read for.
            financial: dict[str, Any] = await self.api.get_financial_data()
            usage: APSUsageData = await self.api.get_daily_usage(DAYS_OF_HISTORY)
            usage.cycle_start = financial.get("bill_segment_end_date")
            financial.update(usage.cycle_peak())
            financial["latest_usage_date"] = parse_date(usage.latest_date)
            # Attach rate plan from usage data
            financial["rate_plan"] = next(
                (
                    row["effRateSchedule"]
                    for row in reversed(usage.series)
                    if row.get("effRateSchedule")
                ),
                None,
            )
            financial.update(await self.optional.async_update(usage, financial))
            return {"usage": usage, "financial": financial}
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
