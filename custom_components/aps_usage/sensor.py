"""Sensor platform for APS Usage — kWh and billing sensors."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    EntityCategory,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import APSUsageData
from .billing import number, parse_date
from .coordinator import APSConfigEntry, APSDataCoordinator
from .entity import APSEntity

# The coordinator does the fetching, so entities need no limit of their own.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: APSConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up APS Usage sensors."""
    coordinator = entry.runtime_data
    async_add_entities(
        [
            APSYesterdayKwhSensor(coordinator, entry),
            APSCurrentCycleKwhSensor(coordinator, entry),
            APSThirtyDayKwhSensor(coordinator, entry),
            APSOnPeakYesterdaySensor(coordinator, entry),
            APSOffPeakYesterdaySensor(coordinator, entry),
            APSBalanceSensor(coordinator, entry),
            APSDueDateSensor(coordinator, entry),
            APSLastPaymentSensor(coordinator, entry),
            *(APSDetailSensor(coordinator, entry, desc) for desc in DETAILS),
        ],
    )


class _APSBase(APSEntity, SensorEntity):
    """Base class for APS sensors."""

    @property
    def _usage(self) -> APSUsageData | None:
        if self.coordinator.data:
            return self.coordinator.data.get("usage")
        return None

    @property
    def _financial(self) -> dict[str, Any]:
        data = self.coordinator.data or {}
        financial: dict[str, Any] = data.get("financial", {})
        return financial

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        fin = self._financial
        usage = self._usage
        attrs: dict[str, Any] = {
            "account_id": fin.get("account_id", ""),
            "premise_address": fin.get("premise_address", ""),
        }
        if usage:
            attrs["latest_data_date"] = usage.latest_date
            attrs["bill_cycle_start"] = usage.current_bill_cycle_start
        return attrs


class APSYesterdayKwhSensor(_APSBase):
    """Yesterday's total energy usage in kWh."""

    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_suggested_display_precision = 2

    def __init__(self, coordinator: APSDataCoordinator, entry: APSConfigEntry) -> None:
        super().__init__(coordinator, entry, "yesterday_kwh")

    @property
    def native_value(self) -> float | None:
        usage = self._usage
        return usage.yesterday_kwh if usage else None


class APSCurrentCycleKwhSensor(_APSBase):
    """Total energy usage since the current billing cycle started."""

    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_suggested_display_precision = 2

    def __init__(self, coordinator: APSDataCoordinator, entry: APSConfigEntry) -> None:
        super().__init__(coordinator, entry, "current_cycle_kwh")

    @property
    def native_value(self) -> float | None:
        usage = self._usage
        return usage.current_cycle_kwh if usage else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        attrs = super().extra_state_attributes
        attrs["rate_plan"] = self._financial.get("rate_plan")
        if usage := self._usage:
            attrs["bill_cycle_dates"] = [
                day.isoformat()
                for row in usage.bill_cycle_dates
                if isinstance(row, dict)
                and (day := parse_date(row.get("billCycleDate")))
            ]
        return attrs


class APSThirtyDayKwhSensor(_APSBase):
    """Total energy usage over the last 30 days."""

    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_suggested_display_precision = 2

    def __init__(self, coordinator: APSDataCoordinator, entry: APSConfigEntry) -> None:
        super().__init__(coordinator, entry, "thirty_day_kwh")

    @property
    def native_value(self) -> float | None:
        usage = self._usage
        return usage.period_kwh(30) if usage else None


class APSOnPeakYesterdaySensor(_APSBase):
    """Yesterday's on-peak energy usage."""

    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_suggested_display_precision = 2

    def __init__(self, coordinator: APSDataCoordinator, entry: APSConfigEntry) -> None:
        super().__init__(coordinator, entry, "on_peak_yesterday")

    @property
    def native_value(self) -> float | None:
        usage = self._usage
        return usage.on_peak_kwh_yesterday if usage else None


class APSOffPeakYesterdaySensor(_APSBase):
    """Yesterday's off-peak energy usage."""

    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_suggested_display_precision = 2

    def __init__(self, coordinator: APSDataCoordinator, entry: APSConfigEntry) -> None:
        super().__init__(coordinator, entry, "off_peak_yesterday")

    @property
    def native_value(self) -> float | None:
        usage = self._usage
        return usage.off_peak_kwh_yesterday if usage else None


class APSBalanceSensor(_APSBase):
    """Current outstanding bill balance."""

    _attr_native_unit_of_measurement = "USD"
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_suggested_display_precision = 2

    def __init__(self, coordinator: APSDataCoordinator, entry: APSConfigEntry) -> None:
        super().__init__(coordinator, entry, "balance")

    @property
    def native_value(self) -> float | None:
        return number(self._financial.get("outstanding_balance"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        fin = self._financial
        return {
            "account_id": fin.get("account_id", ""),
            "due_date": fin.get("due_date", ""),
            "new_charges": fin.get("new_charges"),
            "auto_pay": fin.get("auto_pay"),
            "budget_billing": fin.get("budget_billing"),
            "last_payment_amount": fin.get("last_payment_amount"),
            "last_payment_date": fin.get("last_payment_date"),
        }


class APSDueDateSensor(_APSBase):
    """Bill due date."""

    _attr_device_class = SensorDeviceClass.DATE

    def __init__(self, coordinator: APSDataCoordinator, entry: APSConfigEntry) -> None:
        super().__init__(coordinator, entry, "due_date")

    @property
    def native_value(self) -> date | None:
        """Return due date as a date object."""
        return parse_date(self._financial.get("due_date"))


class APSLastPaymentSensor(_APSBase):
    """Most recent payment amount."""

    _attr_native_unit_of_measurement = "USD"
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_suggested_display_precision = 2

    def __init__(self, coordinator: APSDataCoordinator, entry: APSConfigEntry) -> None:
        super().__init__(coordinator, entry, "last_payment")

    @property
    def native_value(self) -> float | None:
        return number(self._financial.get("last_payment_amount"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "last_payment_date": self._financial.get("last_payment_date"),
            "account_id": self._financial.get("account_id", ""),
        }


@dataclass(frozen=True, kw_only=True)
class APSDescription(SensorEntityDescription):
    """Unless daily_field is set, read a parsed coordinator value."""

    daily_field: str | None = None


def money(key: str, field: str | None = None) -> APSDescription:
    return APSDescription(
        key=key,
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement="USD",
        suggested_display_precision=2,
        daily_field=field,
        entity_registry_enabled_default=not field or field == "onPeakDemandChargeAmt",
    )


def day(key: str) -> APSDescription:
    return APSDescription(key=key, device_class=SensorDeviceClass.DATE)


def kwh(key: str, field: str | None = None, enabled: bool = True) -> APSDescription:
    return APSDescription(
        key=key,
        daily_field=field,
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        entity_registry_enabled_default=enabled,
        suggested_display_precision=2,
    )


def temperature(key: str, field: str | None = None) -> APSDescription:
    return APSDescription(
        key=key,
        daily_field=field,
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.FAHRENHEIT,
    )


DETAILS = (
    day("bill_segment_end_date"),
    day("bill_date"),
    day("service_start"),
    day("rate_plan_start"),
    replace(day("latest_usage_date"), entity_category=EntityCategory.DIAGNOSTIC),
    day("last_payment_day"),
    day("auto_pay_date"),
    day("late_payment_charge_date"),
    day("cycle_peak_date"),
    APSDescription(key="cycle_peak_time", device_class=SensorDeviceClass.TIMESTAMP),
    APSDescription(key="last_outage", device_class=SensorDeviceClass.TIMESTAMP),
    APSDescription(
        key="last_outage_duration",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
    ),
    APSDescription(
        key="billing_days",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.DAYS,
    ),
    APSDescription(key="read_type", entity_category=EntityCategory.DIAGNOSTIC),
    APSDescription(key="rate_plan"),
    APSDescription(key="lowest_cost_plan"),
    APSDescription(
        key="yesterday_demand",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        daily_field="onPeakDemand",
    ),
    APSDescription(
        key="cycle_peak_demand",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
    ),
    temperature("bill_average_temperature"),
    temperature("yesterday_average_temperature", "avgTemp"),
    money("new_charges"),
    money("bill_beginning_balance"),
    money("bill_payments"),
    money("bill_adjustments"),
    money("bill_corrections"),
    money("bill_charges"),
    money("bill_ending_balance"),
    kwh("last_bill_usage"),
    kwh("year_ago_bill_usage", enabled=False),
    kwh("bill_usage_change"),
    replace(money("year_ago_bill_charges"), entity_registry_enabled_default=False),
    money("bill_charges_change"),
    money("lowest_cost_plan_savings"),
    money("auto_pay_amount"),
    money("cycle_charges"),
    money("cycle_daily_cost"),
    money("cycle_demand_charge"),
    money("yesterday_demand_charge", "onPeakDemandChargeAmt"),
    money("yesterday_energy_charge", "energyChargeAmt"),
    money("yesterday_on_peak_charge", "onPeakEnergyChargeAmt"),
    money("yesterday_off_peak_charge", "offPeakEnergyChargeAmt"),
    money("yesterday_super_off_peak_charge", "superOffPeakEnergyChargeAmt"),
    money("yesterday_estimated_charge", "energyChargeAmtEstimated"),
    kwh("yesterday_super_off_peak", "superOffPeakUsage"),
    kwh("yesterday_overnight", "overnightKWHUsageReading", enabled=False),
    kwh("estimated_total", "totalUsageEstimated", enabled=False),
    kwh("estimated_on_peak", "onPeakUsageEstimated", enabled=False),
    kwh("estimated_off_peak", "offPeakUsageEstimated", enabled=False),
    kwh("estimated_super_off_peak", "superOffPeakUsageEstimated", enabled=False),
    kwh("estimated_overnight", "overnightKWHUsageReadingEstimated", enabled=False),
)


class APSDetailSensor(APSEntity, SensorEntity):
    """A single billing or daily metric without unrelated account attributes."""

    entity_description: APSDescription

    def __init__(
        self,
        coordinator: APSDataCoordinator,
        entry: APSConfigEntry,
        description: APSDescription,
    ) -> None:
        super().__init__(coordinator, entry, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> str | date | datetime | float | None:
        data = self.coordinator.data
        description = self.entity_description
        if description.daily_field:
            value = data["usage"].yesterday_value(description.daily_field)
            # APS sends 0 degrees until it has a temperature.
            return (value or None) if description.daily_field == "avgTemp" else value
        stored: str | date | datetime | float | None = data["financial"].get(
            description.key
        )
        return stored
