"""Coordinator managing local EcoFlow devices and the embedded MQTT TLS broker."""

from __future__ import annotations

import json
import logging
import random
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .const import (
    DOMAIN,
    OTA_MODULE_BMS,
    OTA_MODULE_BMS_SLAVE,
    OTA_MODULE_INV,
    OTA_MODULE_MPPT,
    OTA_MODULE_PD,
    OTA_MODULE_WIFI,
    SIGNAL_DEVICE_UPDATE,
    SIGNAL_NEW_DEVICE,
    TYPECODE_PREFIX,
)
from .mqtt_server import EcoFlowMqttServer, IPNetwork, ensure_self_signed_cert

_LOGGER = logging.getLogger(__name__)

_RE_POST = re.compile(r"^/sys/([^/]+)/([^/]+)/thing/property/post$")
_RE_REPLY = re.compile(r"^/sys/([^/]+)/([^/]+)/thing/property/(set_reply|get_reply)$")
_RE_OTA = re.compile(r"^/ota/module/inform/([^/]+)/([^/]+)$")

# EcoFlow cloud/local quotaMap key normalization -> ecoflow_local short prefix
_QUOTA_PREFIX_ALIASES: dict[str, str] = {
    "bms_bmsStatus": "bms",
    "bms_emsStatus": "ems",
    "bms_slave": "bms_slave",
    "pd": "pd",
    "mppt": "mppt",
    "inv": "inv",
}

_OTA_ADDR_KEYS: dict[int, str] = {
    OTA_MODULE_PD: "fw.pd",
    OTA_MODULE_BMS: "fw.bms",
    OTA_MODULE_INV: "fw.inv",
    OTA_MODULE_BMS_SLAVE: "fw.bms_slave",
    OTA_MODULE_MPPT: "fw.mppt",
    OTA_MODULE_WIFI: "fw.wifi",
}


@dataclass
class EcoFlowDeviceState:
    """State for a single locally connected EcoFlow device."""

    product_type: str
    sn: str
    client_id: str = ""
    data: dict[str, Any] = field(default_factory=dict)
    sw_version: str = ""
    fw_modules: dict[int, str] = field(default_factory=dict)
    last_seen: float = 0.0
    connected: bool = True
    discovered: bool = False

    @property
    def model(self) -> str:
        if self.product_type == "80" or self.sn.startswith("R331"):
            return "DELTA 2"
        return f"EcoFlow ({self.product_type})"

    def first(self, keys: tuple[str, ...]) -> Any:
        for k in keys:
            if k in self.data and self.data[k] is not None:
                return self.data[k]
        return None


class EcoFlowLocalCoordinator:
    """Coordinates the local MQTT TLS server and device states."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry_id: str,
        port: int,
        allowed_networks: tuple[IPNetwork, ...] = (),
        enable_extra_battery: bool = True,
    ) -> None:
        self.hass = hass
        self.entry_id = entry_id
        self.port = port
        self.allowed_networks = allowed_networks
        self.enable_extra_battery = enable_extra_battery
        self.devices: dict[str, EcoFlowDeviceState] = {}
        self._client_to_sns: dict[str, set[str]] = {}
        self._msg_id = random.randint(100000, 900000)
        self._server: EcoFlowMqttServer | None = None

    async def async_start(self) -> None:
        cert_dir = Path(self.hass.config.path(".storage", DOMAIN, "certs"))
        cert_path, key_path = await self.hass.async_add_executor_job(
            ensure_self_signed_cert, cert_dir
        )
        self._server = EcoFlowMqttServer(
            host="0.0.0.0",
            port=self.port,
            cert_path=cert_path,
            key_path=key_path,
            on_message=self._handle_message,
            on_connect=self._handle_connect,
            on_disconnect=self._handle_disconnect,
            allowed_networks=self.allowed_networks,
        )
        await self._server.start()

    async def async_stop(self) -> None:
        if self._server is not None:
            await self._server.stop()
            self._server = None

    def disconnect_device(self, sn: str) -> bool:
        """Drop the active MQTT session for a device so it reconnects."""
        dev = self.devices.get(sn)
        if dev is None or self._server is None:
            return False
        target_cid = dev.client_id or dev.sn
        return self._server.disconnect(target_cid)

    def _handle_connect(self, client_id: str) -> None:
        sns = set(self._client_to_sns.get(client_id, ()))
        if client_id in self.devices:
            sns.add(client_id)
        for sn in sns:
            dev = self.devices.get(sn)
            if dev is not None:
                dev.connected = True
                dev.last_seen = time.time()
                async_dispatcher_send(self.hass, f"{SIGNAL_DEVICE_UPDATE}_{sn}")

    def _handle_disconnect(self, client_id: str) -> None:
        sns = set(self._client_to_sns.get(client_id, ()))
        if client_id in self.devices:
            sns.add(client_id)
        for sn in sns:
            dev = self.devices.get(sn)
            if dev is not None:
                dev.connected = False
                async_dispatcher_send(self.hass, f"{SIGNAL_DEVICE_UPDATE}_{sn}")

    def _bind_client(self, dev: EcoFlowDeviceState, client_id: str) -> None:
        if not client_id:
            return
        if dev.client_id and dev.client_id != client_id:
            old_set = self._client_to_sns.get(dev.client_id)
            if old_set is not None:
                old_set.discard(dev.sn)
        dev.client_id = client_id
        self._client_to_sns.setdefault(client_id, set()).add(dev.sn)

    def _handle_message(self, client_id: str, topic: str, payload_bytes: bytes) -> None:
        try:
            payload = json.loads(payload_bytes.decode("utf-8", errors="replace"))
        except Exception:
            return

        if not isinstance(payload, dict):
            return

        m_ota = _RE_OTA.match(topic)
        if m_ota:
            ptype, sn = m_ota.groups()
            dev = self._ensure_device(ptype, sn)
            self._bind_client(dev, client_id)
            dev.connected = True
            dev.last_seen = time.time()
            mods = payload.get("params")
            _LOGGER.debug("EcoFlow OTA inform for %s: %s", sn, mods)
            if isinstance(mods, list):
                for mod in mods:
                    if not isinstance(mod, dict):
                        continue
                    addr = mod.get("moduleAddr")
                    ver = mod.get("moduleVersion")
                    if isinstance(addr, int) and ver:
                        ver_str = str(ver)
                        dev.fw_modules[addr] = ver_str
                        key = _OTA_ADDR_KEYS.get(addr)
                        if key:
                            dev.data[key] = ver_str
                        if addr == OTA_MODULE_BMS:
                            dev.sw_version = ver_str
            if dev.discovered:
                async_dispatcher_send(self.hass, f"{SIGNAL_DEVICE_UPDATE}_{sn}")
            return

        m_reply = _RE_REPLY.match(topic)
        if m_reply:
            ptype, sn, reply_kind = m_reply.groups()
            _LOGGER.debug("EcoFlow %s for %s: %s", reply_kind, sn, payload)
            if reply_kind == "get_reply":
                dev = self._ensure_device(ptype, sn)
                self._bind_client(dev, client_id)
                dev.connected = True
                dev.last_seen = time.time()
                updated = self._ingest_get_reply(dev, payload)
                if updated:
                    if not dev.discovered:
                        dev.discovered = True
                        async_dispatcher_send(
                            self.hass, f"{SIGNAL_NEW_DEVICE}_{self.entry_id}", sn
                        )
                    async_dispatcher_send(self.hass, f"{SIGNAL_DEVICE_UPDATE}_{sn}")
            return

        m_post = _RE_POST.match(topic)
        if not m_post:
            return
        ptype, sn = m_post.groups()
        params = payload.get("params")
        if not isinstance(params, dict):
            return

        dev = self._ensure_device(ptype, sn)
        self._bind_client(dev, client_id)
        dev.connected = True
        dev.last_seen = time.time()
        tc = payload.get("typeCode")
        type_code = str(tc) if tc is not None else ""
        prefix = TYPECODE_PREFIX.get(type_code, type_code)
        for k, v in params.items():
            dev.data[f"{prefix}.{k}"] = v

        if not dev.discovered:
            dev.discovered = True
            async_dispatcher_send(self.hass, f"{SIGNAL_NEW_DEVICE}_{self.entry_id}", sn)
            # Request full snapshot so sparse/static fields (cycles, SOH, temps, extra battery)
            # populate immediately instead of waiting for a change delta.
            self.hass.async_create_task(self.async_request_latest_quotas(sn))
        async_dispatcher_send(self.hass, f"{SIGNAL_DEVICE_UPDATE}_{sn}")

    def _ingest_get_reply(
        self, dev: EcoFlowDeviceState, payload: dict[str, Any]
    ) -> bool:
        """Ingest a get_reply quotaMap (or params) snapshot into dev.data."""
        data = payload.get("data")
        quota_map = data.get("quotaMap") if isinstance(data, dict) else None
        if isinstance(quota_map, dict):
            for raw_key, val in quota_map.items():
                if "." in raw_key:
                    raw_prefix, field_name = raw_key.split(".", 1)
                    norm_prefix = _QUOTA_PREFIX_ALIASES.get(raw_prefix, raw_prefix)
                    dev.data[f"{norm_prefix}.{field_name}"] = val
                else:
                    dev.data[raw_key] = val
            return True
        params = payload.get("params")
        if isinstance(params, dict):
            tc = payload.get("typeCode")
            type_code = str(tc) if tc is not None else ""
            prefix = TYPECODE_PREFIX.get(type_code, type_code)
            for k, v in params.items():
                dev.data[f"{prefix}.{k}"] = v
            return True
        return False

    async def async_request_latest_quotas(self, sn: str) -> bool:
        """Send a latestQuotas get request to populate static and Extra Battery fields."""
        dev = self.devices.get(sn)
        if dev is None or self._server is None:
            return False
        self._msg_id += 1
        req = {
            "id": self._msg_id,
            "version": "1.1",
            "moduleType": 0,
            "operateType": "latestQuotas",
            "params": {},
        }
        topic = f"/sys/{dev.product_type}/{dev.sn}/thing/property/get"
        raw = json.dumps(req, separators=(",", ":")).encode("utf-8")
        target_cid = dev.client_id or dev.sn
        _LOGGER.debug(
            "Requesting latestQuotas from %s (client_id=%s)", topic, target_cid
        )
        return await self._server.publish(
            target_cid, topic, raw, qos=1, wait_for_puback=False
        )

    def _ensure_device(self, product_type: str, sn: str) -> EcoFlowDeviceState:
        dev = self.devices.get(sn)
        if dev is None:
            dev = EcoFlowDeviceState(
                product_type=product_type,
                sn=sn,
                connected=True,
                last_seen=time.time(),
            )
            self.devices[sn] = dev
        return dev

    async def async_send_command(self, sn: str, command: dict[str, Any]) -> bool:
        dev = self.devices.get(sn)
        if dev is None or self._server is None:
            return False
        self._msg_id += 1
        full_cmd = {
            "id": self._msg_id,
            "version": "1.0",
            "from": "Android",
            **command,
        }
        topic = f"/sys/{dev.product_type}/{dev.sn}/thing/property/set"
        raw = json.dumps(full_cmd, separators=(",", ":")).encode("utf-8")
        target_cid = dev.client_id or dev.sn
        _LOGGER.debug(
            "Sending SET to %s (client_id=%s): %s",
            topic,
            target_cid,
            raw.decode("utf-8"),
        )
        return await self._server.publish(
            target_cid, topic, raw, qos=1, wait_for_puback=True
        )
