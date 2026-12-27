"""APS billing and usage flags."""

from homeassistant.components.binary_sensor import (
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import APSDataCoordinator
from .billing import flag
from .const import DOMAIN
from .entity import APSEntity

FLAGS = (
    BinarySensorEntityDescription(key="auto_pay", name="APS AutoPay enrolled"),
    BinarySensorEntityDescription(key="budget_billing", name="APS Budget billing"),
    BinarySensorEntityDescription(key="bill_ready", name="APS Bill ready"),
    BinarySensorEntityDescription(key="bill_past_due", name="APS Bill past due"),
    BinarySensorEntityDescription(
        key="hasEstimatedData", name="APS Yesterday estimated data"
    ),
    BinarySensorEntityDescription(
        key="hasMissingData", name="APS Yesterday missing data"
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Register status entities alongside the usage sensors."""
    coordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        APSFlag(coordinator, entry, description) for description in FLAGS
    )


class APSFlag(APSEntity, BinarySensorEntity):
    """Expose absent flags as unknown."""

    def __init__(
        self,
        coordinator: APSDataCoordinator,
        entry: ConfigEntry,
        description: BinarySensorEntityDescription,
    ) -> None:
        super().__init__(coordinator, entry, description.key)
        self.entity_description = description

    @property
    def is_on(self) -> bool | None:
        key = self.entity_description.key
        data = self.coordinator.data
        if key in ("hasEstimatedData", "hasMissingData"):
            return flag(data["usage"].yesterday.get(key))
        return data["financial"].get(key)
