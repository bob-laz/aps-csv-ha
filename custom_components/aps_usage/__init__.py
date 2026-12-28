"""The APS Usage integration."""

from __future__ import annotations

from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_create_clientsession

from .api import APSUsageAPI
from .const import DOMAIN
from .coordinator import APSConfigEntry, APSDataCoordinator
from .statistics import APSStatistics

PLATFORMS: list[Platform] = [Platform.SENSOR, Platform.BINARY_SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: APSConfigEntry) -> bool:
    """Set up APS Usage from a config entry."""
    # APS signs in with cookies, so accounts must not share a session.
    session = async_create_clientsession(hass)
    api = APSUsageAPI(session, entry.data[CONF_USERNAME], entry.data[CONF_PASSWORD])

    coordinator = APSDataCoordinator(hass, entry, api)
    entry.runtime_data = coordinator  # first, so diagnostics can explain a failure
    await coordinator.async_config_entry_first_refresh()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    statistics = APSStatistics(hass, api, entry.data[CONF_USERNAME])
    coordinator.statistics = statistics

    @callback
    def import_statistics() -> None:
        """Run in the background: the first import makes about 31 requests."""
        if coordinator.last_update_success:
            entry.async_create_background_task(
                hass,
                statistics.async_update(
                    coordinator.data["usage"],
                    coordinator.data["financial"].get("service_start"),
                ),
                f"{DOMAIN} hourly statistics",
            )

    entry.async_on_unload(coordinator.async_add_listener(import_statistics))
    # This updates the listeners when it is done, which starts the first import.
    entry.async_create_background_task(
        hass, coordinator.async_load_optional(), f"{DOMAIN} optional data"
    )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: APSConfigEntry) -> bool:
    """Unload APS Usage."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
