"""Switch platform for EcoFlow Local."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, SIGNAL_NEW_DEVICE
from .coordinator import EcoFlowLocalCoordinator
from .entity import EcoFlowLocalEntity


@dataclass(frozen=True, kw_only=True)
class EcoFlowSwitchDescription(SwitchEntityDescription):
    """Describes an EcoFlow Local switch."""

    data_keys: tuple[str, ...]
    cmd_builder: Callable[[int, dict[str, Any]], dict[str, Any]]
    inverted: bool = False


SWITCHES: tuple[EcoFlowSwitchDescription, ...] = (
    EcoFlowSwitchDescription(
        key="ac_enabled",
        name="AC Output",
        data_keys=("mppt.cfgAcEnabled", "pd.acEnabled"),
        icon="mdi:power-socket-eu",
        cmd_builder=lambda v, st: {
            "moduleType": 5,
            "operateType": "acOutCfg",
            "params": {"enabled": v, "out_voltage": -1, "out_freq": 255, "xboost": 255},
        },
    ),
    EcoFlowSwitchDescription(
        key="xboost_enabled",
        name="X-Boost",
        data_keys=("mppt.cfgAcXboost",),
        icon="mdi:flash",
        entity_category=EntityCategory.CONFIG,
        cmd_builder=lambda v, st: {
            "moduleType": 5,
            "operateType": "acOutCfg",
            "params": {"enabled": 255, "out_voltage": -1, "out_freq": 255, "xboost": v},
        },
    ),
    EcoFlowSwitchDescription(
        key="usb_enabled",
        name="USB Output",
        data_keys=("pd.dcOutState",),
        icon="mdi:usb-port",
        cmd_builder=lambda v, st: {
            "moduleType": 1,
            "operateType": "dcOutCfg",
            "params": {"enabled": v},
        },
    ),
    EcoFlowSwitchDescription(
        key="dc_enabled",
        name="DC 12V Output",
        data_keys=("pd.carState", "mppt.carState"),
        icon="mdi:car-battery",
        cmd_builder=lambda v, st: {
            "moduleType": 5,
            "operateType": "mpptCar",
            "params": {"enabled": v},
        },
    ),
    EcoFlowSwitchDescription(
        key="beeper",
        name="Beeper",
        data_keys=("mppt.beepState", "pd.beepMode"),
        icon="mdi:volume-high",
        entity_category=EntityCategory.CONFIG,
        inverted=True,
        cmd_builder=lambda v, st: {
            "moduleType": 5,
            "operateType": "quietMode",
            "params": {"enabled": 0 if v else 1},
        },
    ),
    EcoFlowSwitchDescription(
        key="ac_always_on",
        name="AC Always On",
        data_keys=("pd.acAutoOutConfig",),
        icon="mdi:power-cycle",
        entity_category=EntityCategory.CONFIG,
        cmd_builder=lambda v, st: {
            "moduleType": 1,
            "operateType": "acAutoOutConfig",
            "params": {
                "acAutoOutConfig": v,
                "minAcOutSoc": int(st.get("ems.minDsgSoc", 5)) + 5,
            },
        },
    ),
    EcoFlowSwitchDescription(
        key="pv_prio",
        name="Solar Priority",
        data_keys=("pd.pvChgPrioSet",),
        icon="mdi:solar-power",
        entity_category=EntityCategory.CONFIG,
        cmd_builder=lambda v, st: {
            "moduleType": 1,
            "operateType": "pvChangePrio",
            "params": {"pvChangeSet": v},
        },
    ),
    EcoFlowSwitchDescription(
        key="backup_reserve_enabled",
        name="Backup Reserve",
        data_keys=("pd.watchIsConfig",),
        icon="mdi:battery-lock",
        entity_category=EntityCategory.CONFIG,
        cmd_builder=lambda v, st: {
            "moduleType": 1,
            "operateType": "watthConfig",
            "params": {
                "isConfig": v,
                "bpPowerSoc": int(st.get("pd.bpPowerSoc", 50)),
                "minChgSoc": 0,
                "minDsgSoc": 0,
            },
        },
    ),
    EcoFlowSwitchDescription(
        key="ac_chg_pause",
        name="AC Charging Pause",
        data_keys=("mppt.chgPauseFlag",),
        icon="mdi:pause-circle-outline",
        entity_category=EntityCategory.CONFIG,
        cmd_builder=lambda v, st: {
            "moduleType": 5,
            "operateType": "acChgCfg",
            "params": {
                "chgWatts": int(st.get("mppt.cfgChgWatts", 500)),
                "chgPauseFlag": 1 if v else 0,
            },
        },
    ),
)


class EcoFlowLocalSwitch(EcoFlowLocalEntity, SwitchEntity):
    """Switch entity for an EcoFlow Local device."""

    entity_description: EcoFlowSwitchDescription

    def __init__(
        self,
        coordinator: EcoFlowLocalCoordinator,
        sn: str,
        description: EcoFlowSwitchDescription,
    ) -> None:
        super().__init__(coordinator, sn, description.key)
        self.entity_description = description

    @property
    def is_on(self) -> bool | None:
        dev = self._dev
        if dev is None:
            return None
        val = dev.first(self.entity_description.data_keys)
        if val is None:
            return None
        return (int(val) == 0) if self.entity_description.inverted else (int(val) != 0)

    async def async_turn_on(self, **kwargs: Any) -> None:
        dev = self._dev
        state = dict(dev.data) if dev else {}
        await self._coordinator.async_send_command(
            self._sn, self.entity_description.cmd_builder(1, state)
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        dev = self._dev
        state = dict(dev.data) if dev else {}
        await self._coordinator.async_send_command(
            self._sn, self.entity_description.cmd_builder(0, state)
        )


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
        async_add_entities(
            [EcoFlowLocalSwitch(coordinator, sn, desc) for desc in SWITCHES]
        )

    for sn in list(coordinator.devices):
        _add_device(sn)

    entry.async_on_unload(
        async_dispatcher_connect(
            hass, f"{SIGNAL_NEW_DEVICE}_{entry.entry_id}", _add_device
        )
    )
