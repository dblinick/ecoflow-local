"""Tests for the embedded EcoFlow Local MQTT TLS server."""

from __future__ import annotations

import asyncio
import json
import ssl
import sys
from pathlib import Path

import pytest

# Allow importing mqtt_server directly without requiring Home Assistant installed
sys.path.insert(
    0, str(Path(__file__).resolve().parents[1] / "custom_components" / "ecoflow_local")
)

from mqtt_server import (
    EcoFlowMqttServer,
    _encode_utf8,
    _encode_varint,
    ensure_self_signed_cert,
    parse_allowed_networks,
)


def _build_connect_v5(client_id: str) -> bytes:
    body = bytearray()
    body.extend(_encode_utf8("MQTT"))
    body.append(5)  # protocol version 5
    body.append(0x02)  # clean start
    body.extend((90).to_bytes(2, "big"))  # keepalive
    body.append(0)  # properties length = 0
    body.extend(_encode_utf8(client_id))
    return b"\x10" + _encode_varint(len(body)) + bytes(body)


def _build_connect_v4(client_id: str) -> bytes:
    body = bytearray()
    body.extend(_encode_utf8("MQTT"))
    body.append(4)  # protocol version 3.1.1
    body.append(0x02)
    body.extend((60).to_bytes(2, "big"))
    body.extend(_encode_utf8(client_id))
    return b"\x10" + _encode_varint(len(body)) + bytes(body)


def _build_subscribe_v5(pkt_id: int, topic: str, qos: int = 0) -> bytes:
    body = bytearray(pkt_id.to_bytes(2, "big"))
    body.append(0)  # properties length = 0
    body.extend(_encode_utf8(topic))
    body.append(qos)
    return b"\x82" + _encode_varint(len(body)) + bytes(body)


def _build_publish_v5(topic: str, payload: bytes) -> bytes:
    body = bytearray(_encode_utf8(topic))
    body.append(0)  # properties length = 0
    body.extend(payload)
    return b"\x30" + _encode_varint(len(body)) + bytes(body)


def test_cert_generation(tmp_path: Path) -> None:
    cert_path, key_path = ensure_self_signed_cert(tmp_path / "certs")
    assert cert_path.exists()
    assert key_path.exists()
    # Second call reuses existing files
    c2, k2 = ensure_self_signed_cert(tmp_path / "certs")
    assert c2 == cert_path and k2 == key_path


def test_mqtt_v5_end_to_end(tmp_path: Path) -> None:
    async def _run() -> None:
        cert_path, key_path = ensure_self_signed_cert(tmp_path / "certs")
        received: list[tuple[str, str, bytes]] = []
        connected: list[str] = []
        disconnected: list[str] = []

        server = EcoFlowMqttServer(
            host="127.0.0.1",
            port=0,
            cert_path=cert_path,
            key_path=key_path,
            on_message=lambda cid, t, p: received.append((cid, t, p)),
            on_connect=lambda cid: connected.append(cid),
            on_disconnect=lambda cid: disconnected.append(cid),
        )
        await server.start()
        try:
            client_ssl = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            client_ssl.check_hostname = False
            client_ssl.verify_mode = ssl.CERT_NONE

            reader, writer = await asyncio.open_connection(
                "127.0.0.1",
                server.port,
                ssl=client_ssl,
                server_hostname="mqtt-e.ecoflow.com",
            )

            # 1. CONNECT v5 -> CONNACK v5
            writer.write(_build_connect_v5("R331TEST0001"))
            await writer.drain()
            connack = await asyncio.wait_for(reader.readexactly(5), timeout=3)
            assert connack == b"\x20\x03\x00\x00\x00"
            assert connected == ["R331TEST0001"]
            assert server.is_connected("R331TEST0001")

            # 2. SUBSCRIBE -> SUBACK
            writer.write(
                _build_subscribe_v5(1, "/sys/80/R331TEST0001/thing/property/set", 0)
            )
            await writer.drain()
            suback = await asyncio.wait_for(reader.readexactly(6), timeout=3)
            assert suback == b"\x90\x04\x00\x01\x00\x00"

            # 3. Client PUBLISH -> server callback
            telemetry = json.dumps(
                {"typeCode": "pdStatus", "params": {"soc": 85}}
            ).encode()
            writer.write(
                _build_publish_v5("/sys/80/R331TEST0001/thing/property/post", telemetry)
            )
            await writer.drain()
            await asyncio.sleep(0.05)
            assert len(received) == 1
            assert received[0][0] == "R331TEST0001"
            assert received[0][1] == "/sys/80/R331TEST0001/thing/property/post"
            assert json.loads(received[0][2])["params"]["soc"] == 85

            # 4. PINGREQ -> PINGRESP
            writer.write(b"\xc0\x00")
            await writer.drain()
            pingresp = await asyncio.wait_for(reader.readexactly(2), timeout=3)
            assert pingresp == b"\xd0\x00"

            # 5. Server -> Client PUBLISH (SET command)
            cmd = json.dumps(
                {"id": 42, "operateType": "lcdCfg", "params": {"delayOff": 60}}
            ).encode()
            ok = await server.publish(
                "R331TEST0001", "/sys/80/R331TEST0001/thing/property/set", cmd, qos=1
            )
            assert ok is True
            hdr = await asyncio.wait_for(reader.readexactly(1), timeout=3)
            assert (hdr[0] >> 4) == 3  # PUBLISH
            # Read remaining length (single byte for this small packet)
            rem_len = (await reader.readexactly(1))[0]
            pkt_body = await reader.readexactly(rem_len)
            assert b"/sys/80/R331TEST0001/thing/property/set" in pkt_body
            assert b'"delayOff": 60' in pkt_body or b'"delayOff":60' in pkt_body

            # 6. DISCONNECT
            writer.write(b"\xe0\x00")
            await writer.drain()
            writer.close()
            await asyncio.sleep(0.05)
            assert disconnected == ["R331TEST0001"]
        finally:
            await server.stop()

    asyncio.run(_run())


def test_mqtt_v4_connect(tmp_path: Path) -> None:
    async def _run() -> None:
        cert_path, key_path = ensure_self_signed_cert(tmp_path / "certs")
        server = EcoFlowMqttServer(
            host="127.0.0.1",
            port=0,
            cert_path=cert_path,
            key_path=key_path,
            on_message=lambda *_: None,
        )
        await server.start()
        try:
            client_ssl = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            client_ssl.check_hostname = False
            client_ssl.verify_mode = ssl.CERT_NONE
            reader, writer = await asyncio.open_connection(
                "127.0.0.1", server.port, ssl=client_ssl
            )
            writer.write(_build_connect_v4("R331V4"))
            await writer.drain()
            connack = await asyncio.wait_for(reader.readexactly(4), timeout=3)
            assert connack == b"\x20\x02\x00\x00"
            writer.close()
        finally:
            await server.stop()

    asyncio.run(_run())


def test_stop_does_not_deadlock_with_active_client(tmp_path: Path) -> None:
    async def _run() -> None:
        cert_path, key_path = ensure_self_signed_cert(tmp_path / "certs")
        server = EcoFlowMqttServer(
            host="127.0.0.1",
            port=0,
            cert_path=cert_path,
            key_path=key_path,
            on_message=lambda *_: None,
        )
        await server.start()
        client_ssl = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        client_ssl.check_hostname = False
        client_ssl.verify_mode = ssl.CERT_NONE
        reader, writer = await asyncio.open_connection(
            "127.0.0.1", server.port, ssl=client_ssl
        )
        # Empty client_id in MQTT v5 should receive Assigned Client Identifier (0x12)
        writer.write(_build_connect_v5(""))
        await writer.drain()
        hdr = await asyncio.wait_for(reader.readexactly(2), timeout=3)
        assert hdr[0] == 0x20
        body = await asyncio.wait_for(reader.readexactly(hdr[1]), timeout=3)
        assert body[0:2] == b"\x00\x00"
        assert b"\x12" in body[2:]

        # Keep client open and verify server.stop() finishes promptly without deadlock
        await asyncio.wait_for(server.stop(), timeout=3)
        writer.close()

    asyncio.run(_run())


def test_parse_allowed_networks() -> None:
    assert parse_allowed_networks("") == ()
    assert parse_allowed_networks("  ") == ()
    nets = parse_allowed_networks("192.168.20.227, 192.168.20.0/24")
    assert len(nets) == 2
    assert str(nets[0]) == "192.168.20.227/32"
    assert str(nets[1]) == "192.168.20.0/24"
    with pytest.raises(ValueError):
        parse_allowed_networks("not-an-ip")


def test_allowed_ips_rejects_disallowed_peer(tmp_path: Path) -> None:
    async def _run() -> None:
        cert_path, key_path = ensure_self_signed_cert(tmp_path / "certs")
        connected: list[str] = []
        server = EcoFlowMqttServer(
            host="127.0.0.1",
            port=0,
            cert_path=cert_path,
            key_path=key_path,
            on_message=lambda *_: None,
            on_connect=lambda cid: connected.append(cid),
            allowed_networks=parse_allowed_networks("10.99.99.99"),
        )
        await server.start()
        try:
            client_ssl = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            client_ssl.check_hostname = False
            client_ssl.verify_mode = ssl.CERT_NONE
            reader, writer = await asyncio.open_connection(
                "127.0.0.1", server.port, ssl=client_ssl
            )
            writer.write(_build_connect_v5("R331BLOCKED"))
            await writer.drain()
            data = await asyncio.wait_for(reader.read(16), timeout=3)
            assert data == b""
            assert connected == []
            writer.close()
        finally:
            await server.stop()

    asyncio.run(_run())


def test_publish_waits_for_puback_and_retries(tmp_path: Path) -> None:
    async def _run() -> None:
        cert_path, key_path = ensure_self_signed_cert(tmp_path / "certs")
        server = EcoFlowMqttServer(
            host="127.0.0.1",
            port=0,
            cert_path=cert_path,
            key_path=key_path,
            on_message=lambda *_: None,
            puback_timeout=0.15,
            publish_retries=1,
        )
        await server.start()
        try:
            client_ssl = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            client_ssl.check_hostname = False
            client_ssl.verify_mode = ssl.CERT_NONE
            reader, writer = await asyncio.open_connection(
                "127.0.0.1", server.port, ssl=client_ssl
            )
            writer.write(_build_connect_v5("R331ACK"))
            await writer.drain()
            await asyncio.wait_for(reader.readexactly(5), timeout=3)

            async def _read_publish() -> tuple[int, int]:
                hdr = (await asyncio.wait_for(reader.readexactly(1), timeout=3))[0]
                rem_len = (await asyncio.wait_for(reader.readexactly(1), timeout=3))[0]
                body = await asyncio.wait_for(reader.readexactly(rem_len), timeout=3)
                tlen = int.from_bytes(body[0:2], "big")
                pkt_id = int.from_bytes(body[2 + tlen : 4 + tlen], "big")
                return hdr, pkt_id

            pub_task = asyncio.create_task(
                server.publish(
                    "R331ACK",
                    "/sys/80/R331ACK/thing/property/set",
                    b'{"id":1}',
                    qos=1,
                    wait_for_puback=True,
                )
            )
            # Drop the first PUBLISH without sending PUBACK to trigger DUP retry.
            hdr1, pkt_id1 = await _read_publish()
            assert (hdr1 & 0x08) == 0  # DUP not set on first attempt

            hdr2, pkt_id2 = await _read_publish()
            assert (hdr2 & 0x08) == 0x08  # DUP set on retry
            assert pkt_id2 == pkt_id1

            # Acknowledge retry and verify publish() succeeds.
            writer.write(b"\x40\x02" + pkt_id2.to_bytes(2, "big"))
            await writer.drain()
            assert await asyncio.wait_for(pub_task, timeout=2) is True

            # Disconnect helper closes the session cleanly.
            assert server.disconnect("R331ACK") is True
            writer.close()
        finally:
            await server.stop()

    asyncio.run(_run())
