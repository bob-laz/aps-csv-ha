"""Device shared by all platforms for a configured APS service."""

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import account_key
from .const import DOMAIN
from .coordinator import APSConfigEntry, APSDataCoordinator


class APSEntity(CoordinatorEntity[APSDataCoordinator]):
    """One device per APS account.

    The IDs come from the account, so adding it again restores the same entities.
    Names and icons come from strings.json and icons.json, by translation key.
    """

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: APSDataCoordinator,
        entry: APSConfigEntry,
        key: str,
        translation_key: str | None = None,
    ) -> None:
        super().__init__(coordinator)
        account = account_key(entry.unique_id)
        self._attr_unique_id = f"{account}_{key}"
        self._attr_translation_key = translation_key or key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, account)},
            name="APS Usage",
            manufacturer="Arizona Public Service",
            entry_type=DeviceEntryType.SERVICE,
        )
