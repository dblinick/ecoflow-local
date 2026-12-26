"""Sensor platform for EcoFlow Local."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, SIGNAL_NEW_DEVICE
from .coordinator import EcoFlowLocalCoordinator
from .entity import EcoFlowLocalEntity
from .helpers import (
    compute_charging_state,
    compute_power_difference,
    integrate_trapezoidal_kwh,
)


def _scale(factor: float, digits: int = 2) -> Callable[[Any], Any]:
    return lambda v: round(float(v) * factor, digits)


def _remain_minutes(v: Any) -> int:
    iv = int(v)
    return 0 if iv < 0 or iv >= 5999 else iv


@dataclass(frozen=True, kw_only=True)
class EcoFlowSensorDescription(SensorEntityDescription):
    """Describes an EcoFlow Local sensor."""

    data_keys: tuple[str, ...]
    transform: Callable[[Any], Any] | None = None
    is_extra_battery: bool = False


@dataclass(frozen=True, kw_only=True)
class EcoFlowEnergySensorDescription(SensorEntityDescription):
    """Describes a trapezoidal-integrated kWh energy sensor."""

    power_keys: tuple[str, ...]


SENSORS: tuple[EcoFlowSensorDescription, ...] = (
    EcoFlowSensorDescription(
        key="soc",
        name="Battery Level",
        data_keys=("ems.lcdShowSoc", "pd.soc", "bms.soc"),
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    EcoFlowSensorDescription(
        key="main_soc",
        name="Main Battery Level",
        data_keys=("bms.soc",),
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    EcoFlowSensorDescription(
        key="soh",
        name="Battery Health",
        data_keys=("bms.soh",),
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    EcoFlowSensorDescription(
        key="cycles",
        name="Battery Cycles",
        data_keys=("bms.cycles",),
        state_class=SensorStateClass.TOTAL_INCREASING,
        icon="mdi:battery-sync",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    EcoFlowSensorDescription(
        key="watts_in",
        name="Total In Power",
        data_keys=("pd.wattsInSum",),
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    EcoFlowSensorDescription(
        key="watts_out",
        name="Total Out Power",
        data_keys=("pd.wattsOutSum",),
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    EcoFlowSensorDescription(
        key="ac_in_watts",
        name="AC In Power",
        data_keys=("inv.inputWatts", "pd.inputWatts"),
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    EcoFlowSensorDescription(
        key="ac_out_watts",
        name="AC Out Power",
        data_keys=("inv.outputWatts", "pd.outputWatts"),
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    EcoFlowSensorDescription(
        key="ac_in_vol",
        name="AC In Voltage",
        data_keys=("inv.acInVol",),
        device_class=SensorDeviceClass.VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        transform=_scale(0.001, 1),
    ),
    EcoFlowSensorDescription(
        key="ac_out_vol",
        name="AC Out Voltage",
        data_keys=("inv.invOutVol",),
        device_class=SensorDeviceClass.VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        transform=_scale(0.001, 1),
    ),
    EcoFlowSensorDescription(
        key="solar_in_watts",
        name="Solar In Power",
        data_keys=("mppt.inWatts",),
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    EcoFlowSensorDescription(
        key="solar_in_vol",
        name="Solar In Voltage",
        data_keys=("mppt.inVol",),
        device_class=SensorDeviceClass.VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        transform=_scale(0.001, 2),
    ),
    EcoFlowSensorDescription(
        key="solar_in_amp",
        name="Solar In Current",
        data_keys=("mppt.inAmp",),
        device_class=SensorDeviceClass.CURRENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        state_class=SensorStateClass.MEASUREMENT,
        transform=_scale(0.001, 2),
    ),
    EcoFlowSensorDescription(
        key="dc_out_watts",
        name="DC 12V Out Power",
        data_keys=("mppt.outWatts", "pd.carWatts"),
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    EcoFlowSensorDescription(
        key="typec1_watts",
        name="Type-C 1 Out Power",
        data_keys=("pd.typec1Watts",),
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    EcoFlowSensorDescription(
        key="typec2_watts",
        name="Type-C 2 Out Power",
        data_keys=("pd.typec2Watts",),
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    EcoFlowSensorDescription(
        key="usb1_watts",
        name="USB 1 Out Power",
        data_keys=("pd.usb1Watts",),
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    EcoFlowSensorDescription(
        key="usb2_watts",
        name="USB 2 Out Power",
        data_keys=("pd.usb2Watts",),
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    EcoFlowSensorDescription(
        key="qc_usb1_watts",
        name="USB QC 1 Out Power",
        data_keys=("pd.qcUsb1Watts",),
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    EcoFlowSensorDescription(
        key="qc_usb2_watts",
        name="USB QC 2 Out Power",
        data_keys=("pd.qcUsb2Watts",),
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    EcoFlowSensorDescription(
        key="chg_remain_time",
        name="Charge Remaining Time",
        data_keys=("ems.chgRemainTime",),
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        state_class=SensorStateClass.MEASUREMENT,
        transform=_remain_minutes,
    ),
    EcoFlowSensorDescription(
        key="dsg_remain_time",
        name="Discharge Remaining Time",
        data_keys=("ems.dsgRemainTime",),
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        state_class=SensorStateClass.MEASUREMENT,
        transform=_remain_minutes,
    ),
    EcoFlowSensorDescription(
        key="battery_temp",
        name="Battery Temperature",
        data_keys=("bms.temp", "bms.minCellTemp"),
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    EcoFlowSensorDescription(
        key="inv_out_temp",
        name="Inverter Temperature",
        data_keys=("inv.outTemp",),
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    EcoFlowSensorDescription(
        key="battery_vol",
        name="Battery Voltage",
        data_keys=("bms.vol",),
        device_class=SensorDeviceClass.VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        transform=_scale(0.001, 2),
    ),
    EcoFlowSensorDescription(
        key="min_cell_vol",
        name="Min Cell Voltage",
        data_keys=("bms.minCellVol",),
        device_class=SensorDeviceClass.VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        transform=_scale(0.001, 3),
    ),
    EcoFlowSensorDescription(
        key="max_cell_vol",
        name="Max Cell Voltage",
        data_keys=("bms.maxCellVol",),
        device_class=SensorDeviceClass.VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        transform=_scale(0.001, 3),
    ),
    EcoFlowSensorDescription(
        key="remain_cap",
        name="Remaining Capacity",
        data_keys=("bms.remainCap",),
        native_unit_of_measurement="mAh",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    EcoFlowSensorDescription(
        key="full_cap",
        name="Full Capacity",
        data_keys=("bms.fullCap",),
        native_unit_of_measurement="mAh",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    # Firmware diagnostic sensors populated from /ota/module/inform
    EcoFlowSensorDescription(
        key="wifi_fw_version",
        name="Wi-Fi Firmware Version",
        data_keys=("fw.wifi",),
        icon="mdi:chip",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    EcoFlowSensorDescription(
        key="pd_fw_version",
        name="PD Firmware Version",
        data_keys=("fw.pd",),
        icon="mdi:chip",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    # Extra Battery (Slave BMS) — enabled/disabled via integration options
    EcoFlowSensorDescription(
        key="slave_soc",
        name="Extra Battery Level",
        data_keys=("bms_slave.soc",),
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        is_extra_battery=True,
    ),
    EcoFlowSensorDescription(
        key="slave_soh",
        name="Extra Battery Health",
        data_keys=("bms_slave.soh",),
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        is_extra_battery=True,
    ),
    EcoFlowSensorDescription(
        key="slave_in_watts",
        name="Extra Battery In Power",
        data_keys=("bms_slave.inputWatts",),
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
        is_extra_battery=True,
    ),
    EcoFlowSensorDescription(
        key="slave_out_watts",
        name="Extra Battery Out Power",
        data_keys=("bms_slave.outputWatts",),
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
        is_extra_battery=True,
    ),
    EcoFlowSensorDescription(
        key="slave_temp",
        name="Extra Battery Temperature",
        data_keys=("bms_slave.temp",),
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        is_extra_battery=True,
    ),
    EcoFlowSensorDescription(
        key="slave_cycles",
        name="Extra Battery Cycles",
        data_keys=("bms_slave.cycles",),
        state_class=SensorStateClass.TOTAL_INCREASING,
        icon="mdi:battery-sync",
        entity_category=EntityCategory.DIAGNOSTIC,
        is_extra_battery=True,
    ),
    EcoFlowSensorDescription(
        key="slave_vol",
        name="Extra Battery Voltage",
        data_keys=("bms_slave.vol",),
        device_class=SensorDeviceClass.VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        transform=_scale(0.001, 2),
        is_extra_battery=True,
    ),
    EcoFlowSensorDescription(
        key="slave_remain_cap",
        name="Extra Battery Remaining Capacity",
        data_keys=("bms_slave.remainCap",),
        native_unit_of_measurement="mAh",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        is_extra_battery=True,
    ),
    EcoFlowSensorDescription(
        key="slave_full_cap",
        name="Extra Battery Full Capacity",
        data_keys=("bms_slave.fullCap",),
        native_unit_of_measurement="mAh",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        is_extra_battery=True,
    ),
)

ENERGY_SENSORS: tuple[EcoFlowEnergySensorDescription, ...] = (
    EcoFlowEnergySensorDescription(
        key="ac_in_energy",
        name="AC In Energy",
        power_keys=("inv.inputWatts", "pd.inputWatts"),
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=2,
    ),
    EcoFlowEnergySensorDescription(
        key="ac_out_energy",
        name="AC Out Energy",
        power_keys=("inv.outputWatts", "pd.outputWatts"),
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=2,
    ),
    EcoFlowEnergySensorDescription(
        key="solar_in_energy",
        name="Solar In Energy",
        power_keys=("mppt.inWatts",),
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=2,
    ),
    EcoFlowEnergySensorDescription(
        key="total_in_energy",
        name="Total In Energy",
        power_keys=("pd.wattsInSum",),
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=2,
    ),
    EcoFlowEnergySensorDescription(
        key="total_out_energy",
        name="Total Out Energy",
        power_keys=("pd.wattsOutSum",),
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=2,
    ),
)


class EcoFlowLocalSensor(EcoFlowLocalEntity, SensorEntity):
    """Sensor entity for an EcoFlow Local device."""

    entity_description: EcoFlowSensorDescription

    def __init__(
        self,
        coordinator: EcoFlowLocalCoordinator,
        sn: str,
        description: EcoFlowSensorDescription,
    ) -> None:
        super().__init__(coordinator, sn, description.key)
        self.entity_description = description
        if description.is_extra_battery:
            self._attr_entity_registry_enabled_default = (
                coordinator.enable_extra_battery
            )

    @property
    def native_value(self) -> Any:
        dev = self._dev
        if dev is None:
            return None
        val = dev.first(self.entity_description.data_keys)
        if val is None:
            return None
        if self.entity_description.transform is not None:
            return self.entity_description.transform(val)
        return val


class EcoFlowStatusSensor(EcoFlowLocalEntity, SensorEntity):
    """Connection status sensor matching ecoflow_cloud (online/offline)."""

    _attr_name = "Status"
    _attr_icon = "mdi:lan-connect"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: EcoFlowLocalCoordinator, sn: str) -> None:
        super().__init__(coordinator, sn, "status")

    @property
    def available(self) -> bool:
        return self._dev is not None

    @property
    def native_value(self) -> str:
        dev = self._dev
        return "online" if (dev and dev.connected) else "offline"


class EcoFlowChargingStateSensor(EcoFlowLocalEntity, SensorEntity):
    """Derived battery charging state (charging/discharging/unused)."""

    _attr_name = "Battery Charging State"
    _attr_icon = "mdi:battery-charging"

    def __init__(self, coordinator: EcoFlowLocalCoordinator, sn: str) -> None:
        super().__init__(coordinator, sn, "battery_charging_state")

    @property
    def native_value(self) -> str | None:
        dev = self._dev
        if dev is None:
            return None
        return compute_charging_state(
            dev.first(("pd.wattsInSum",)),
            dev.first(("pd.wattsOutSum",)),
        )


class EcoFlowPowerDifferenceSensor(EcoFlowLocalEntity, SensorEntity):
    """Derived net power difference in watts (total in minus total out)."""

    _attr_name = "Power Difference"
    _attr_device_class = SensorDeviceClass.POWER
    _attr_native_unit_of_measurement = UnitOfPower.WATT
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: EcoFlowLocalCoordinator, sn: str) -> None:
        super().__init__(coordinator, sn, "power_difference")

    @property
    def native_value(self) -> float | None:
        dev = self._dev
        if dev is None:
            return None
        return compute_power_difference(
            dev.first(("pd.wattsInSum",)),
            dev.first(("pd.wattsOutSum",)),
        )


class EcoFlowEnergySensor(EcoFlowLocalEntity, RestoreSensor):
    """HA 2026.12-safe trapezoidal energy integrator (avoids IntegrationSensor API breaks)."""

    entity_description: EcoFlowEnergySensorDescription

    def __init__(
        self,
        coordinator: EcoFlowLocalCoordinator,
        sn: str,
        description: EcoFlowEnergySensorDescription,
    ) -> None:
        super().__init__(coordinator, sn, description.key)
        self.entity_description = description
        self._energy_kwh: float = 0.0
        self._last_watts: float | None = None
        self._last_ts: float | None = None

    async def async_added_to_hass(self) -> None:
        last_sensor_data = await self.async_get_last_sensor_data()
        if last_sensor_data is not None and isinstance(
            last_sensor_data.native_value, (int, float)
        ):
            self._energy_kwh = float(last_sensor_data.native_value)
        await super().async_added_to_hass()

    @property
    def native_value(self) -> float:
        return round(self._energy_kwh, 4)

    @callback
    def _handle_update(self) -> None:
        dev = self._dev
        if dev is not None and dev.connected:
            raw = dev.first(self.entity_description.power_keys)
            now = time.monotonic()
            if raw is not None:
                try:
                    watts = float(raw)
                except (TypeError, ValueError):
                    watts = None
                if watts is not None:
                    self._energy_kwh += integrate_trapezoidal_kwh(
                        self._last_watts, self._last_ts, watts, now
                    )
                    self._last_watts = watts
                    self._last_ts = now
        self.async_write_ha_state()


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: EcoFlowLocalCoordinator = hass.data[DOMAIN][entry.entry_id]
    known: set[str] = set()

    @callback
    def _add_device(sn: str) -> None:
        if sn in known:
            return
        known.add(sn)
        entities: list[SensorEntity] = [
            EcoFlowLocalSensor(coordinator, sn, desc) for desc in SENSORS
        ]
        entities.extend(
            [
                EcoFlowStatusSensor(coordinator, sn),
                EcoFlowChargingStateSensor(coordinator, sn),
                EcoFlowPowerDifferenceSensor(coordinator, sn),
            ]
        )
        entities.extend(
            EcoFlowEnergySensor(coordinator, sn, desc) for desc in ENERGY_SENSORS
        )
        async_add_entities(entities)

    for sn in list(coordinator.devices):
        _add_device(sn)

    entry.async_on_unload(
        async_dispatcher_connect(
            hass, f"{SIGNAL_NEW_DEVICE}_{entry.entry_id}", _add_device
        )
    )
