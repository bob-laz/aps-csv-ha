"""The APS Usage integration."""

from __future__ import annotations

import logging
from datetime import timedelta

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import APSAuthError, APSInvalidCredentials, APSUsageAPI, APSUsageData
from .billing import parse_date
from .const import DAYS_OF_HISTORY, DOMAIN, UPDATE_INTERVAL_SECONDS
from .statistics import APSStatistics

_LOGGER = logging.getLogger(__name__)
PLATFORMS: list[Platform] = [Platform.SENSOR, Platform.BINARY_SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up APS Usage from a config entry."""
    # APS signs in with cookies, so accounts must not share a session.
    session = async_create_clientsession(hass)
    api = APSUsageAPI(session, entry.data[CONF_USERNAME], entry.data[CONF_PASSWORD])

    coordinator = APSDataCoordinator(hass, entry, api)
    await coordinator.async_config_entry_first_refresh()

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    statistics = APSStatistics(hass, api)

    @callback
    def import_statistics() -> None:
        """Run in the background: the first import makes about 30 requests."""
        if coordinator.last_update_success:
            entry.async_create_background_task(
                hass,
                statistics.async_update(coordinator.data["usage"]),
                f"{DOMAIN} hourly statistics",
            )

    entry.async_on_unload(coordinator.async_add_listener(import_statistics))
    import_statistics()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload APS Usage."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        hass.data[DOMAIN].pop(entry.entry_id)
    return unloaded


class APSDataCoordinator(DataUpdateCoordinator):
    """Coordinator fetching both usage and financial data on a schedule."""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, api: APSUsageAPI
    ) -> None:
        self.api = api
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=UPDATE_INTERVAL_SECONDS),
        )

    async def _async_update_data(self) -> dict:
        """Fetch usage + financial data and return combined dict."""
        try:
            usage: APSUsageData = await self.api.get_daily_usage(DAYS_OF_HISTORY)
            financial: dict = await self.api.get_financial_data()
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
            return {"usage": usage, "financial": financial}
        except APSInvalidCredentials as err:
            # Stops polling, so a changed password is not retried until APS locks
            # the account, and asks the user for the new one.
            raise ConfigEntryAuthFailed(str(err)) from err
        except APSAuthError as err:
            raise UpdateFailed(f"APS authentication error: {err}") from err
        except aiohttp.ClientError as err:
            raise UpdateFailed(f"APS connection error: {err}") from err
        except Exception as err:
            raise UpdateFailed(f"APS unexpected error: {err}") from err
