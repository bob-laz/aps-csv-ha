"""Device shared by all platforms for a configured APS service."""

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_LABEL, DOMAIN
from .coordinator import APSConfigEntry, APSDataCoordinator


class APSEntity(CoordinatorEntity[APSDataCoordinator]):
    """One device per config entry, without publishing a meter serial."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: APSDataCoordinator, entry: APSConfigEntry, key: str
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=f"APS Usage {entry.data.get(CONF_LABEL, '')}".strip(),
            manufacturer="Arizona Public Service",
            entry_type=DeviceEntryType.SERVICE,
        )
