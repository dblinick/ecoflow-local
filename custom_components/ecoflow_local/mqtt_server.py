"""Minimal pure-Python asyncio MQTT 3.1.1 / 5.0 TLS server for EcoFlow devices."""

from __future__ import annotations

import asyncio
import datetime
import ipaddress
import logging
import ssl
from pathlib import Path
from typing import Callable

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

_LOGGER = logging.getLogger(__name__)

MAX_PACKET_SIZE = 1024 * 1024  # 1 MiB safety cap
DEFAULT_IDLE_TIMEOUT = 180.0
CONNECT_TIMEOUT = 15.0
DEFAULT_PUBACK_TIMEOUT = 2.0
DEFAULT_PUBLISH_RETRIES = 1

IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network


def parse_allowed_networks(raw: str | None) -> tuple[IPNetwork, ...]:
    """Parse a comma-separated list of IP addresses or CIDRs into network objects."""
    if not raw or not raw.strip():
        return ()
    networks: list[IPNetwork] = []
    for token in raw.split(","):
        item = token.strip()
        if not item:
            continue
        networks.append(ipaddress.ip_network(item, strict=False))
    return tuple(networks)


def _is_peer_allowed(peer: object, allowed_networks: tuple[IPNetwork, ...]) -> bool:
    """Return True when allowed_networks is empty or peer's IP matches an entry."""
    if not allowed_networks:
        return True
    if not isinstance(peer, tuple) or not peer:
        return False
    raw_host = str(peer[0])
    try:
        addr = ipaddress.ip_address(raw_host)
    except ValueError:
        return False
    # Handle IPv4-mapped IPv6 addresses (e.g. ::ffff:192.168.20.227) cleanly.
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return any(addr in net for net in allowed_networks)


def ensure_self_signed_cert(cert_dir: Path) -> tuple[Path, Path]:
    """Generate a self-signed TLS cert for *.ecoflow.com if not already present."""
    cert_dir.mkdir(parents=True, exist_ok=True)
    cert_path = cert_dir / "server.crt"
    key_path = cert_dir / "server.key"
    if cert_path.exists() and key_path.exists():
        return cert_path, key_path

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name(
        [x509.NameAttribute(NameOID.COMMON_NAME, "*.ecoflow.com")]
    )
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=3650))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.DNSName("*.ecoflow.com"), x509.DNSName("ecoflow.com")]
            ),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )

    key_path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    _LOGGER.info(
        "Generated self-signed TLS certificate for *.ecoflow.com in %s", cert_dir
    )
    return cert_path, key_path


def _build_ssl_context(cert_path: Path, key_path: Path) -> ssl.SSLContext:
    ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ssl_ctx.load_cert_chain(str(cert_path), str(key_path))
    return ssl_ctx


def _encode_varint(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value % 128
        value //= 128
        if value > 0:
            byte |= 0x80
        out.append(byte)
        if value == 0:
            break
    return bytes(out)


def _decode_varint_from_buf(buf: bytes, offset: int) -> tuple[int, int]:
    multiplier = 1
    value = 0
    while True:
        if offset >= len(buf):
            raise ValueError("Truncated MQTT variable byte integer")
        byte = buf[offset]
        offset += 1
        value += (byte & 0x7F) * multiplier
        if (byte & 0x80) == 0:
            return value, offset
        multiplier *= 128
        if multiplier > 128 * 128 * 128:
            raise ValueError("Malformed MQTT variable byte integer")


async def _read_varint(reader: asyncio.StreamReader, timeout: float) -> int:
    multiplier = 1
    value = 0
    while True:
        b = await asyncio.wait_for(reader.readexactly(1), timeout=timeout)
        byte = b[0]
        value += (byte & 0x7F) * multiplier
        if (byte & 0x80) == 0:
            return value
        multiplier *= 128
        if multiplier > 128 * 128 * 128:
            raise ValueError("Malformed MQTT variable byte integer")


def _encode_utf8(s: str) -> bytes:
    raw = s.encode("utf-8")
    return len(raw).to_bytes(2, "big") + raw


def _decode_utf8(buf: bytes, offset: int) -> tuple[str, int]:
    if offset + 2 > len(buf):
        raise ValueError("Truncated MQTT UTF-8 length")
    length = int.from_bytes(buf[offset : offset + 2], "big")
    offset += 2
    if offset + length > len(buf):
        raise ValueError("Truncated MQTT UTF-8 string")
    s = buf[offset : offset + length].decode("utf-8", errors="replace")
    return s, offset + length


class _ClientSession:
    def __init__(
        self,
        client_id: str,
        protocol_version: int,
        keepalive: int,
        writer: asyncio.StreamWriter,
    ) -> None:
        self.client_id = client_id
        self.protocol_version = protocol_version
        self.keepalive = keepalive
        self.writer = writer
        self.write_lock = asyncio.Lock()
        self._pkt_id = 1
        self._pending_pubacks: dict[int, asyncio.Future[None]] = {}

    def next_pkt_id(self) -> int:
        pid = self._pkt_id
        self._pkt_id = (self._pkt_id % 65535) + 1
        return pid

    async def write_packet(self, data: bytes) -> None:
        async with self.write_lock:
            self.writer.write(data)
            await self.writer.drain()

    def resolve_puback(self, pkt_id: int) -> None:
        """Mark an outbound QoS 1 publish as acknowledged."""
        fut = self._pending_pubacks.pop(pkt_id, None)
        if fut is not None and not fut.done():
            fut.set_result(None)

    def cancel_pending_pubacks(self) -> None:
        """Cancel all awaiting PUBACK futures when a session closes."""
        for fut in self._pending_pubacks.values():
            if not fut.done():
                fut.cancel()
        self._pending_pubacks.clear()

    async def send_publish(
        self,
        topic: str,
        payload: bytes,
        qos: int = 0,
        pkt_id: int | None = None,
        dup: bool = False,
    ) -> int | None:
        flags = ((qos & 0x03) << 1) | (0x08 if dup else 0x00)
        body = bytearray(_encode_utf8(topic))
        assigned_id: int | None = None
        if qos > 0:
            assigned_id = pkt_id if pkt_id is not None else self.next_pkt_id()
            body.extend(assigned_id.to_bytes(2, "big"))
        if self.protocol_version >= 5:
            body.append(0)  # properties length = 0
        body.extend(payload)
        pkt = bytes([0x30 | flags]) + _encode_varint(len(body)) + bytes(body)
        await self.write_packet(pkt)
        return assigned_id


class EcoFlowMqttServer:
    """Lightweight asyncio MQTT 3.1.1 / 5.0 over TLS server for local EcoFlow units."""

    def __init__(
        self,
        host: str,
        port: int,
        cert_path: Path,
        key_path: Path,
        on_message: Callable[[str, str, bytes], None],
        on_connect: Callable[[str], None] | None = None,
        on_disconnect: Callable[[str], None] | None = None,
        allowed_networks: tuple[IPNetwork, ...] = (),
        puback_timeout: float = DEFAULT_PUBACK_TIMEOUT,
        publish_retries: int = DEFAULT_PUBLISH_RETRIES,
    ) -> None:
        self._host = host
        self._port = port
        self._cert_path = cert_path
        self._key_path = key_path
        self._on_message = on_message
        self._on_connect = on_connect
        self._on_disconnect = on_disconnect
        self._allowed_networks = allowed_networks
        self._puback_timeout = puback_timeout
        self._publish_retries = max(0, publish_retries)
        self._server: asyncio.AbstractServer | None = None
        self._sessions: dict[str, _ClientSession] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self._anon_counter = 0

    @property
    def port(self) -> int:
        if self._server and self._server.sockets:
            return int(self._server.sockets[0].getsockname()[1])
        return self._port

    async def start(self) -> None:
        ssl_ctx = await asyncio.to_thread(
            _build_ssl_context, self._cert_path, self._key_path
        )
        self._server = await asyncio.start_server(
            self._handle_client,
            host=self._host,
            port=self._port,
            ssl=ssl_ctx,
        )
        _LOGGER.info(
            "EcoFlow Local MQTT TLS server listening on %s:%d (allowlist=%s)",
            self._host,
            self.port,
            ", ".join(str(n) for n in self._allowed_networks) or "any",
        )

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
        for session in list(self._sessions.values()):
            session.cancel_pending_pubacks()
            session.writer.close()
        self._sessions.clear()
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        if self._server is not None:
            await self._server.wait_closed()
            self._server = None

    def is_connected(self, client_id: str) -> bool:
        return client_id in self._sessions

    def disconnect(self, client_id: str) -> bool:
        """Close the active socket for a client so the EcoFlow unit reconnects."""
        session = self._sessions.get(client_id)
        if session is None:
            return False
        session.cancel_pending_pubacks()
        session.writer.close()
        return True

    async def publish(
        self,
        client_id: str,
        topic: str,
        payload: bytes,
        qos: int = 1,
        wait_for_puback: bool = False,
    ) -> bool:
        """Publish a message to a connected client.

        When wait_for_puback=True and qos==1, waits for the client's PUBACK and
        retries up to publish_retries times with the DUP flag set.
        """
        session = self._sessions.get(client_id)
        if session is None:
            _LOGGER.warning("Cannot publish to %s: device not connected", client_id)
            return False

        if qos == 0 or not wait_for_puback:
            try:
                await session.send_publish(topic, payload, qos=qos)
                return True
            except (
                ConnectionResetError,
                BrokenPipeError,
                ssl.SSLError,
                OSError,
            ) as err:
                _LOGGER.warning("Failed publishing to %s: %s", client_id, err)
                return False

        pkt_id = session.next_pkt_id()
        loop = asyncio.get_running_loop()
        for attempt in range(self._publish_retries + 1):
            fut: asyncio.Future[None] = loop.create_future()
            session._pending_pubacks[pkt_id] = fut
            try:
                await session.send_publish(
                    topic, payload, qos=1, pkt_id=pkt_id, dup=(attempt > 0)
                )
                await asyncio.wait_for(fut, timeout=self._puback_timeout)
                return True
            except asyncio.TimeoutError:
                session._pending_pubacks.pop(pkt_id, None)
                if attempt < self._publish_retries:
                    _LOGGER.debug(
                        "No PUBACK from %s for pkt_id=%d; retrying (%d/%d)",
                        client_id,
                        pkt_id,
                        attempt + 1,
                        self._publish_retries,
                    )
                    continue
                _LOGGER.warning(
                    "Timed out waiting for PUBACK from %s (pkt_id=%d)",
                    client_id,
                    pkt_id,
                )
                return False
            except (
                ConnectionResetError,
                BrokenPipeError,
                ssl.SSLError,
                OSError,
            ) as err:
                session._pending_pubacks.pop(pkt_id, None)
                _LOGGER.warning("Failed publishing to %s: %s", client_id, err)
                return False
            except asyncio.CancelledError:
                session._pending_pubacks.pop(pkt_id, None)
                return False
        return False

    def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        task = asyncio.create_task(self._client_loop(reader, writer))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _client_loop(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        peer = writer.get_extra_info("peername")
        if not _is_peer_allowed(peer, self._allowed_networks):
            _LOGGER.warning(
                "Rejected EcoFlow MQTT connection from disallowed IP %s", peer
            )
            writer.close()
            return
        session: _ClientSession | None = None
        try:
            while True:
                read_timeout = (
                    max(float(session.keepalive) * 2.0, 30.0)
                    if (session and session.keepalive > 0)
                    else (DEFAULT_IDLE_TIMEOUT if session else CONNECT_TIMEOUT)
                )
                first = await asyncio.wait_for(
                    reader.readexactly(1), timeout=read_timeout
                )
                hdr = first[0]
                pkt_type = hdr >> 4
                flags = hdr & 0x0F
                rem_len = await _read_varint(reader, timeout=CONNECT_TIMEOUT)
                if rem_len > MAX_PACKET_SIZE:
                    _LOGGER.warning(
                        "Dropping oversized MQTT packet (%d bytes) from %s",
                        rem_len,
                        peer,
                    )
                    break
                body = (
                    await asyncio.wait_for(
                        reader.readexactly(rem_len), timeout=CONNECT_TIMEOUT
                    )
                    if rem_len > 0
                    else b""
                )

                if pkt_type == 1:  # CONNECT
                    if session is not None:
                        break  # duplicate CONNECT is a protocol error
                    proto_name, idx = _decode_utf8(body, 0)
                    if idx + 4 > len(body):
                        raise ValueError("Truncated MQTT CONNECT header")
                    proto_ver = body[idx]
                    idx += 1
                    _conn_flags = body[idx]
                    idx += 1
                    keepalive = int.from_bytes(body[idx : idx + 2], "big")
                    idx += 2
                    if proto_ver >= 5:
                        props_len, idx = _decode_varint_from_buf(body, idx)
                        if idx + props_len > len(body):
                            raise ValueError("Truncated MQTT CONNECT properties")
                        idx += props_len
                    client_id, idx = _decode_utf8(body, idx)
                    assigned_cid = False
                    if not client_id:
                        self._anon_counter += 1
                        client_id = f"ecoflow_{self._anon_counter}"
                        assigned_cid = True

                    prev = self._sessions.get(client_id)
                    if prev is not None and prev.writer is not writer:
                        prev.writer.close()

                    session = _ClientSession(client_id, proto_ver, keepalive, writer)
                    self._sessions[client_id] = session
                    _LOGGER.info(
                        "EcoFlow connected: client_id=%s proto=%s v%d keepalive=%ds from %s",
                        client_id,
                        proto_name,
                        proto_ver,
                        keepalive,
                        peer,
                    )
                    if proto_ver >= 5:
                        props = (
                            b"\x12" + _encode_utf8(client_id) if assigned_cid else b""
                        )
                        connack_body = b"\x00\x00" + _encode_varint(len(props)) + props
                        await session.write_packet(
                            b"\x20" + _encode_varint(len(connack_body)) + connack_body
                        )
                    else:
                        await session.write_packet(b"\x20\x02\x00\x00")
                    if self._on_connect:
                        self._on_connect(client_id)
                    continue

                if session is None:
                    _LOGGER.warning(
                        "MQTT packet type %d before CONNECT from %s", pkt_type, peer
                    )
                    break

                if pkt_type == 3:  # PUBLISH
                    qos = (flags >> 1) & 0x03
                    topic, idx = _decode_utf8(body, 0)
                    pkt_id = None
                    if qos > 0:
                        if idx + 2 > len(body):
                            raise ValueError("Truncated MQTT PUBLISH packet ID")
                        pkt_id = int.from_bytes(body[idx : idx + 2], "big")
                        idx += 2
                    if session.protocol_version >= 5:
                        props_len, idx = _decode_varint_from_buf(body, idx)
                        if idx + props_len > len(body):
                            raise ValueError("Truncated MQTT PUBLISH properties")
                        idx += props_len
                    payload = body[idx:]
                    if qos == 1 and pkt_id is not None:
                        await session.write_packet(
                            b"\x40\x02" + pkt_id.to_bytes(2, "big")
                        )
                    self._on_message(session.client_id, topic, payload)

                elif pkt_type == 4:  # PUBACK
                    if len(body) >= 2:
                        ack_id = int.from_bytes(body[0:2], "big")
                        session.resolve_puback(ack_id)

                elif pkt_type == 8:  # SUBSCRIBE
                    if len(body) < 2:
                        raise ValueError("Truncated MQTT SUBSCRIBE")
                    pkt_id = int.from_bytes(body[0:2], "big")
                    idx = 2
                    if session.protocol_version >= 5:
                        props_len, idx = _decode_varint_from_buf(body, idx)
                        if idx + props_len > len(body):
                            raise ValueError("Truncated MQTT SUBSCRIBE properties")
                        idx += props_len
                    reason_codes = bytearray()
                    while idx < len(body):
                        topic_filter, idx = _decode_utf8(body, idx)
                        if idx >= len(body):
                            raise ValueError("Truncated MQTT SUBSCRIBE options")
                        sub_opts = body[idx]
                        idx += 1
                        granted_qos = sub_opts & 0x03
                        reason_codes.append(granted_qos)
                        _LOGGER.debug(
                            "EcoFlow %s subscribed to %s (qos=%d)",
                            session.client_id,
                            topic_filter,
                            granted_qos,
                        )
                    resp_body = bytearray(pkt_id.to_bytes(2, "big"))
                    if session.protocol_version >= 5:
                        resp_body.append(0)  # properties length = 0
                    resp_body.extend(reason_codes)
                    await session.write_packet(
                        b"\x90" + _encode_varint(len(resp_body)) + bytes(resp_body)
                    )

                elif pkt_type == 10:  # UNSUBSCRIBE
                    if len(body) < 2:
                        raise ValueError("Truncated MQTT UNSUBSCRIBE")
                    pkt_id = int.from_bytes(body[0:2], "big")
                    idx = 2
                    if session.protocol_version >= 5:
                        props_len, idx = _decode_varint_from_buf(body, idx)
                        if idx + props_len > len(body):
                            raise ValueError("Truncated MQTT UNSUBSCRIBE properties")
                        idx += props_len
                    count = 0
                    while idx < len(body):
                        _, idx = _decode_utf8(body, idx)
                        count += 1
                    resp_body = bytearray(pkt_id.to_bytes(2, "big"))
                    if session.protocol_version >= 5:
                        resp_body.append(0)
                        resp_body.extend(bytes(count))
                    await session.write_packet(
                        b"\xb0" + _encode_varint(len(resp_body)) + bytes(resp_body)
                    )

                elif pkt_type == 12:  # PINGREQ
                    await session.write_packet(b"\xd0\x00")

                elif pkt_type == 14:  # DISCONNECT
                    break

        except (
            asyncio.IncompleteReadError,
            asyncio.TimeoutError,
            ConnectionResetError,
            BrokenPipeError,
            ssl.SSLError,
            ValueError,
        ):
            pass
        except asyncio.CancelledError:
            raise
        except Exception:
            _LOGGER.exception("Error in EcoFlow MQTT client loop (%s)", peer)
        finally:
            if session is not None:
                session.cancel_pending_pubacks()
            writer.close()
            if session is not None and self._sessions.get(session.client_id) is session:
                del self._sessions[session.client_id]
                _LOGGER.info("EcoFlow disconnected: client_id=%s", session.client_id)
                if self._on_disconnect:
                    self._on_disconnect(session.client_id)
