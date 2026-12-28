"""APS billing and usage flags."""

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .billing import flag
from .coordinator import APSConfigEntry, APSDataCoordinator
from .entity import APSEntity

# The coordinator does the fetching, so entities need no limit of their own.
PARALLEL_UPDATES = 0

# Names and states are worded in strings.json. Automations still see on and off.
FLAGS = (
    BinarySensorEntityDescription(key="auto_pay"),
    BinarySensorEntityDescription(key="budget_billing"),
    BinarySensorEntityDescription(key="bill_ready"),
    BinarySensorEntityDescription(
        key="bill_past_due", device_class=BinarySensorDeviceClass.PROBLEM
    ),
    BinarySensorEntityDescription(
        key="power_outage", device_class=BinarySensorDeviceClass.PROBLEM
    ),
    BinarySensorEntityDescription(
        key="hasEstimatedData",
        translation_key="estimated_data",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    BinarySensorEntityDescription(
        key="hasMissingData",
        translation_key="missing_data",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: APSConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Register status entities alongside the usage sensors."""
    coordinator = entry.runtime_data
    async_add_entities(
        APSFlag(coordinator, entry, description) for description in FLAGS
    )


class APSFlag(APSEntity, BinarySensorEntity):
    """Expose absent flags as unknown."""

    def __init__(
        self,
        coordinator: APSDataCoordinator,
        entry: APSConfigEntry,
        description: BinarySensorEntityDescription,
    ) -> None:
        super().__init__(
            coordinator, entry, description.key, description.translation_key
        )
        self.entity_description = description

    @property
    def is_on(self) -> bool | None:
        key = self.entity_description.key
        data = self.coordinator.data
        if key in ("hasEstimatedData", "hasMissingData"):
            return flag(data["usage"].yesterday.get(key))
        state = data["financial"].get(key)
        return state if isinstance(state, bool) else None
