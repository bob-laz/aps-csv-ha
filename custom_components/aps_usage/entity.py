"""Device shared by all platforms for a configured APS service."""

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import APSDataCoordinator
from .const import DOMAIN


class APSEntity(CoordinatorEntity[APSDataCoordinator]):
    """Use the existing entry-scoped IDs without publishing a meter serial."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: APSDataCoordinator, entry: ConfigEntry, key: str
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name="APS Usage",
            manufacturer="Arizona Public Service",
            entry_type=DeviceEntryType.SERVICE,
        )
