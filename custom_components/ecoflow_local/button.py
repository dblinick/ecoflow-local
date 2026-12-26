"""Button platform for EcoFlow Local."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, SIGNAL_NEW_DEVICE
from .coordinator import EcoFlowLocalCoordinator
from .entity import EcoFlowLocalEntity


class EcoFlowReconnectButton(EcoFlowLocalEntity, ButtonEntity):
    """Button that drops the active MQTT socket so the device reconnects."""

    _attr_name = "Reconnect"
    _attr_icon = "mdi:connection"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: EcoFlowLocalCoordinator, sn: str) -> None:
        super().__init__(coordinator, sn, "reconnect")

    async def async_press(self) -> None:
        self._coordinator.disconnect_device(self._sn)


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
        async_add_entities([EcoFlowReconnectButton(coordinator, sn)])

    for sn in list(coordinator.devices):
        _add_device(sn)

    entry.async_on_unload(
        async_dispatcher_connect(
            hass, f"{SIGNAL_NEW_DEVICE}_{entry.entry_id}", _add_device
        )
    )
