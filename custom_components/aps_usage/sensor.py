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
from homeassistant.const import UnitOfEnergy, UnitOfPower, UnitOfTemperature, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import APSUsageData
from .billing import parse_date
from .coordinator import APSConfigEntry, APSDataCoordinator
from .entity import APSEntity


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
    def _financial(self) -> dict:
        if self.coordinator.data:
            return self.coordinator.data.get("financial", {})
        return {}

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

    _attr_name = "Yesterday usage"
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_icon = "mdi:lightning-bolt"
    _attr_suggested_display_precision = 2

    def __init__(self, coordinator: APSDataCoordinator, entry: APSConfigEntry) -> None:
        super().__init__(coordinator, entry, "yesterday_kwh")

    @property
    def native_value(self) -> float | None:
        usage = self._usage
        return usage.yesterday_kwh if usage else None


class APSCurrentCycleKwhSensor(_APSBase):
    """Total energy usage since the current billing cycle started."""

    _attr_name = "Current cycle usage"
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_icon = "mdi:home-lightning-bolt"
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

    _attr_name = "Last 30 days usage"
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_icon = "mdi:calendar-month"
    _attr_suggested_display_precision = 2

    def __init__(self, coordinator: APSDataCoordinator, entry: APSConfigEntry) -> None:
        super().__init__(coordinator, entry, "thirty_day_kwh")

    @property
    def native_value(self) -> float | None:
        usage = self._usage
        return usage.period_kwh(30) if usage else None


class APSOnPeakYesterdaySensor(_APSBase):
    """Yesterday's on-peak energy usage."""

    _attr_name = "Yesterday on-peak usage"
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_icon = "mdi:lightning-bolt-circle"
    _attr_suggested_display_precision = 2

    def __init__(self, coordinator: APSDataCoordinator, entry: APSConfigEntry) -> None:
        super().__init__(coordinator, entry, "on_peak_yesterday")

    @property
    def native_value(self) -> float | None:
        usage = self._usage
        return usage.on_peak_kwh_yesterday if usage else None


class APSOffPeakYesterdaySensor(_APSBase):
    """Yesterday's off-peak energy usage."""

    _attr_name = "Yesterday off-peak usage"
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_icon = "mdi:lightning-bolt-outline"
    _attr_suggested_display_precision = 2

    def __init__(self, coordinator: APSDataCoordinator, entry: APSConfigEntry) -> None:
        super().__init__(coordinator, entry, "off_peak_yesterday")

    @property
    def native_value(self) -> float | None:
        usage = self._usage
        return usage.off_peak_kwh_yesterday if usage else None


class APSBalanceSensor(_APSBase):
    """Current outstanding bill balance."""

    _attr_name = "Current balance"
    _attr_native_unit_of_measurement = "USD"
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_icon = "mdi:currency-usd"
    _attr_suggested_display_precision = 2

    def __init__(self, coordinator: APSDataCoordinator, entry: APSConfigEntry) -> None:
        super().__init__(coordinator, entry, "balance")

    @property
    def native_value(self) -> float | None:
        val = self._financial.get("outstanding_balance")
        try:
            return float(val) if val is not None else None
        except (ValueError, TypeError):
            return None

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

    _attr_name = "Bill due date"
    _attr_device_class = SensorDeviceClass.DATE
    _attr_icon = "mdi:calendar-clock"

    def __init__(self, coordinator: APSDataCoordinator, entry: APSConfigEntry) -> None:
        super().__init__(coordinator, entry, "due_date")

    @property
    def native_value(self):  # type: ignore[override]
        """Return due date as a date object."""
        return parse_date(self._financial.get("due_date"))


class APSLastPaymentSensor(_APSBase):
    """Most recent payment amount."""

    _attr_name = "Last payment amount"
    _attr_native_unit_of_measurement = "USD"
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_icon = "mdi:check-circle"
    _attr_suggested_display_precision = 2

    def __init__(self, coordinator: APSDataCoordinator, entry: APSConfigEntry) -> None:
        super().__init__(coordinator, entry, "last_payment")

    @property
    def native_value(self) -> float | None:
        val = self._financial.get("last_payment_amount")
        try:
            return float(val) if val is not None else None
        except (ValueError, TypeError):
            return None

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


def money(key: str, title: str, field: str | None = None) -> APSDescription:
    return APSDescription(
        key=key,
        name=title,
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement="USD",
        suggested_display_precision=2,
        daily_field=field,
        entity_registry_enabled_default=not field or field == "onPeakDemandChargeAmt",
    )


def day(key: str, title: str) -> APSDescription:
    return APSDescription(key=key, name=title, device_class=SensorDeviceClass.DATE)


def kwh(
    key: str, title: str, field: str | None = None, enabled: bool = True
) -> APSDescription:
    return APSDescription(
        key=key,
        name=title,
        daily_field=field,
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        entity_registry_enabled_default=enabled,
        suggested_display_precision=2,
    )


def daily_kwh(
    key: str, title: str, field: str, enabled: bool = False
) -> APSDescription:
    return kwh(key, f"Yesterday {title} usage", field, enabled)


def temperature(key: str, title: str, field: str | None = None) -> APSDescription:
    return APSDescription(
        key=key,
        name=title,
        daily_field=field,
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.FAHRENHEIT,
    )


DETAILS = (
    day("bill_segment_end_date", "Last meter read date"),
    day("bill_date", "Last bill date"),
    day("service_start", "Service start date"),
    day("rate_plan_start", "Rate plan start date"),
    day("latest_usage_date", "Usage data through"),
    day("last_payment_day", "Last payment date"),
    day("auto_pay_date", "AutoPay withdrawal date"),
    day("late_payment_charge_date", "Late fee date"),
    day("cycle_peak_date", "Current cycle peak date"),
    APSDescription(
        key="cycle_peak_time",
        name="Current cycle peak time",
        device_class=SensorDeviceClass.TIMESTAMP,
    ),
    APSDescription(
        key="last_outage",
        name="Last power outage",
        device_class=SensorDeviceClass.TIMESTAMP,
    ),
    APSDescription(
        key="last_outage_duration",
        name="Last power outage duration",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
    ),
    APSDescription(
        key="billing_days",
        name="Last bill length",
        native_unit_of_measurement="d",
    ),
    APSDescription(key="read_type", name="Last meter read type"),
    APSDescription(key="rate_plan", name="Rate plan"),
    APSDescription(key="lowest_cost_plan", name="Lowest-cost rate plan"),
    APSDescription(
        key="yesterday_demand",
        name="Yesterday on-peak demand",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        daily_field="onPeakDemand",
    ),
    APSDescription(
        key="cycle_peak_demand",
        name="Current cycle peak demand",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
    ),
    temperature("bill_average_temperature", "Last bill average temperature"),
    temperature(
        "yesterday_average_temperature", "Yesterday average temperature", "avgTemp"
    ),
    money("new_charges", "New charges"),
    money("bill_beginning_balance", "Last bill starting balance"),
    money("bill_payments", "Last bill payments"),
    money("bill_adjustments", "Last bill adjustments"),
    money("bill_corrections", "Last bill corrections"),
    money("bill_charges", "Last bill charges"),
    money("bill_ending_balance", "Last bill ending balance"),
    kwh("last_bill_usage", "Last bill usage"),
    kwh("year_ago_bill_usage", "Year-ago bill usage", enabled=False),
    kwh("bill_usage_change", "Bill usage change from a year ago"),
    replace(
        money("year_ago_bill_charges", "Year-ago bill charges"),
        entity_registry_enabled_default=False,
    ),
    money("bill_charges_change", "Bill charges change from a year ago"),
    money("lowest_cost_plan_savings", "Lowest-cost rate plan savings"),
    money("auto_pay_amount", "AutoPay amount"),
    money("cycle_charges", "Current cycle charges so far"),
    money("cycle_daily_cost", "Current cycle average cost per day"),
    money("cycle_demand_charge", "Current cycle peak demand charge"),
    money(
        "yesterday_demand_charge", "Yesterday demand charge", "onPeakDemandChargeAmt"
    ),
    money("yesterday_energy_charge", "Yesterday energy charge", "energyChargeAmt"),
    money(
        "yesterday_on_peak_charge", "Yesterday on-peak charge", "onPeakEnergyChargeAmt"
    ),
    money(
        "yesterday_off_peak_charge",
        "Yesterday off-peak charge",
        "offPeakEnergyChargeAmt",
    ),
    money(
        "yesterday_super_off_peak_charge",
        "Yesterday super off-peak charge",
        "superOffPeakEnergyChargeAmt",
    ),
    money(
        "yesterday_estimated_charge",
        "Yesterday estimated energy charge",
        "energyChargeAmtEstimated",
    ),
    daily_kwh("yesterday_super_off_peak", "super off-peak", "superOffPeakUsage", True),
    daily_kwh("yesterday_overnight", "overnight", "overnightKWHUsageReading"),
    daily_kwh("estimated_total", "estimated total", "totalUsageEstimated"),
    daily_kwh("estimated_on_peak", "estimated on-peak", "onPeakUsageEstimated"),
    daily_kwh("estimated_off_peak", "estimated off-peak", "offPeakUsageEstimated"),
    daily_kwh(
        "estimated_super_off_peak",
        "estimated super off-peak",
        "superOffPeakUsageEstimated",
    ),
    daily_kwh(
        "estimated_overnight",
        "estimated overnight",
        "overnightKWHUsageReadingEstimated",
    ),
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
        return data["financial"].get(description.key)
