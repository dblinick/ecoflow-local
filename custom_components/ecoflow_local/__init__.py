"""EcoFlow Local integration for Home Assistant."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady

from .const import (
    CONF_ALLOWED_IPS,
    CONF_ENABLE_EXTRA_BATTERY,
    CONF_PORT,
    DEFAULT_ALLOWED_IPS,
    DEFAULT_ENABLE_EXTRA_BATTERY,
    DEFAULT_PORT,
    DOMAIN,
)
from .coordinator import EcoFlowLocalCoordinator
from .mqtt_server import parse_allowed_networks

PLATFORMS: list[Platform] = [
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.BUTTON,
]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up EcoFlow Local from a config entry."""
    port = int(entry.data.get(CONF_PORT, DEFAULT_PORT))
    raw_allowed_ips = str(
        entry.options.get(
            CONF_ALLOWED_IPS,
            entry.data.get(CONF_ALLOWED_IPS, DEFAULT_ALLOWED_IPS),
        )
    )
    enable_extra_battery = bool(
        entry.options.get(
            CONF_ENABLE_EXTRA_BATTERY,
            entry.data.get(CONF_ENABLE_EXTRA_BATTERY, DEFAULT_ENABLE_EXTRA_BATTERY),
        )
    )
    try:
        allowed_networks = parse_allowed_networks(raw_allowed_ips)
    except ValueError as err:
        raise ConfigEntryNotReady(
            f"Invalid EcoFlow Local allowed_ips configuration '{raw_allowed_ips}': {err}"
        ) from err

    coordinator = EcoFlowLocalCoordinator(
        hass,
        entry.entry_id,
        port,
        allowed_networks=allowed_networks,
        enable_extra_battery=enable_extra_battery,
    )
    try:
        await coordinator.async_start()
    except OSError as err:
        raise ConfigEntryNotReady(
            f"Unable to bind EcoFlow Local MQTT TLS server on port {port}: {err}"
        ) from err

    async def _async_stop_on_shutdown(_event: Event) -> None:
        await coordinator.async_stop()

    async def _async_reload_entry(
        _hass: HomeAssistant, updated_entry: ConfigEntry
    ) -> None:
        await _hass.config_entries.async_reload(updated_entry.entry_id)

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_stop_on_shutdown)
    )
    entry.async_on_unload(entry.add_update_listener(_async_reload_entry))

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    coordinator: EcoFlowLocalCoordinator | None = hass.data.get(DOMAIN, {}).pop(
        entry.entry_id, None
    )
    if coordinator is not None:
        await coordinator.async_stop()
    return unload_ok
