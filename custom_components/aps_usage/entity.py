"""Device shared by all platforms for a configured APS service."""

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import account_key
from .const import CONF_LABEL, DOMAIN
from .coordinator import APSConfigEntry, APSDataCoordinator


class APSEntity(CoordinatorEntity[APSDataCoordinator]):
    """One device per APS account.

    The IDs come from the account, so adding it again restores the same entities.
    """

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: APSDataCoordinator, entry: APSConfigEntry, key: str
    ) -> None:
        super().__init__(coordinator)
        account = account_key(entry.unique_id)
        self._attr_unique_id = f"{account}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, account)},
            name=f"APS Usage {entry.data.get(CONF_LABEL, '')}".strip(),
            manufacturer="Arizona Public Service",
            entry_type=DeviceEntryType.SERVICE,
        )
