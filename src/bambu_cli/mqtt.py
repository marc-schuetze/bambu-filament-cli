"""Read-only access to the printer status the Bambu cloud broker relays over MQTT.

Bambu Studio and the Handy app receive live printer state (progress, layer,
temperatures, AMS trays) through the cloud MQTT broker; the REST API has none of
it. This module implements the few MQTT 3.1.1 packets needed to log in, subscribe
to a printer's report topic and ask for a full status message, using only the
standard library. Nothing is ever sent to the printer except the "pushall" status
request.
"""
import json
import socket
import ssl
import struct
import time

BROKERS = {"global": "us.mqtt.bambulab.com", "china": "cn.mqtt.bambulab.com"}
PORT = 8883


def _str(s: str) -> bytes:
    b = s.encode()
    return struct.pack("!H", len(b)) + b


def _packet(kind: int, body: bytes) -> bytes:
    """Fixed header (type/flags byte + variable-length remaining length) + body."""
    out, n = bytearray([kind]), len(body)
    while True:
        byte, n = n % 128, n // 128
        out.append(byte | (0x80 if n else 0))
        if not n:
            return bytes(out) + body


class Broker:
    """One TLS connection to the cloud broker, authenticated with the account token."""

    def __init__(self, uid: str, token: str, region: str = "global", timeout: float = 15):
        host = BROKERS[region]
        raw = socket.create_connection((host, PORT), timeout=timeout)
        self.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=host)
        client_id = f"bambu-cli-{int(time.time() * 1000) % 10**9}"
        body = (_str("MQTT") + bytes([4, 0xC2]) + struct.pack("!H", 60)  # v3.1.1, user+password+clean session
                + _str(client_id) + _str(f"u_{uid}") + _str(token))
        self.sock.sendall(_packet(0x10, body))
        kind, payload = self._read()
        if kind != 0x20 or payload[1] != 0:
            code = payload[1] if len(payload) > 1 else "?"
            raise ConnectionError(f"broker refused login (CONNACK code {code})")
        self._pid = 0

    def _read_exact(self, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("broker closed the connection")
            buf += chunk
        return buf

    def _read(self) -> tuple[int, bytes]:
        kind = self._read_exact(1)[0]
        length, shift = 0, 0
        while True:
            byte = self._read_exact(1)[0]
            length |= (byte & 0x7F) << shift
            shift += 7
            if not byte & 0x80:
                break
        return kind & 0xF0, self._read_exact(length)

    def subscribe(self, topic: str) -> None:
        self._pid += 1
        self.sock.sendall(_packet(0x82, struct.pack("!H", self._pid) + _str(topic) + b"\x00"))

    def publish(self, topic: str, message: dict) -> None:
        self.sock.sendall(_packet(0x30, _str(topic) + json.dumps(message).encode()))

    def messages(self, until: float):
        """Yield (topic, decoded JSON) for incoming messages until the deadline."""
        while time.time() < until:
            self.sock.settimeout(max(0.1, until - time.time()))
            try:
                kind, body = self._read()
            except (socket.timeout, TimeoutError):
                return
            if kind == 0x30:
                n = struct.unpack("!H", body[:2])[0]
                topic, payload = body[2:2 + n].decode(), body[2 + n:]
                try:
                    yield topic, json.loads(payload)
                except ValueError:
                    continue

    def close(self) -> None:
        try:
            self.sock.sendall(b"\xe0\x00")  # DISCONNECT
        finally:
            self.sock.close()


def merge(state: dict, update: dict) -> dict:
    """Apply a partial report onto the full state, as the printer sends deltas after pushall."""
    for key, value in update.items():
        if isinstance(value, dict) and isinstance(state.get(key), dict):
            merge(state[key], value)
        else:
            state[key] = value
    return state


def printer_state(uid: str, token: str, dev_id: str, region: str = "global", wait: float = 8) -> dict:
    """Full `print` report of one printer: request pushall and merge what arrives within `wait` seconds."""
    broker = Broker(uid, token, region)
    try:
        broker.subscribe(f"device/{dev_id}/report")
        broker.publish(f"device/{dev_id}/request", {"pushing": {"sequence_id": "0", "command": "pushall"}})
        state, deadline = {}, time.time() + wait
        for _, msg in broker.messages(deadline):
            if "print" in msg:
                merge(state, msg["print"])
                if msg["print"].get("command") == "push_status" and "ams" in msg["print"]:
                    deadline = min(deadline, time.time() + 1)  # full report arrived, collect stragglers briefly
        return state
    finally:
        broker.close()
