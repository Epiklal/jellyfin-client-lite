"""Kleiner WebSocket-Client (RFC 6455), gerade genug für Jellyfins /socket.

Über diese Verbindung schickt der Server Fernsteuer-Befehle anderer Geräte
(Abspielen, Pause, Lautstärke ...). Eigene Umsetzung statt einer weiteren
Abhängigkeit: es geht nur um kleine Text-Nachrichten (JSON), die über eine
einzige Verbindung kommen - wie bei mpv (ipc.py) und Discord (discord.py).

Nicht unterstützt, weil Jellyfin es nicht braucht: Erweiterungen
(Kompression), Unterprotokolle, Proxys.
"""

from __future__ import annotations

import base64
import hashlib
import os
import socket
import ssl
import struct
from typing import Dict, Optional, Tuple
from urllib.parse import urlsplit

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_MESSAGE = 4 * 1024 * 1024  # größere Nachrichten = Fehler (Jellyfin schickt nur wenige KB)

OP_CONT, OP_TEXT, OP_BINARY, OP_CLOSE, OP_PING, OP_PONG = 0x0, 0x1, 0x2, 0x8, 0x9, 0xA


class WebSocketError(Exception):
    """Verbindung abgelehnt, abgebrochen oder vom Server geschlossen."""


def _accept_key(key: str) -> str:
    return base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()


def encode_frame(opcode: int, payload: bytes, mask: Optional[bytes] = None) -> bytes:
    """Ein einzelnes Frame. Vom Client zum Server muss jedes Frame maskiert sein."""
    mask = os.urandom(4) if mask is None else mask
    head = bytes([0x80 | opcode])
    n = len(payload)
    if n < 126:
        head += bytes([0x80 | n])
    elif n < 1 << 16:
        head += bytes([0x80 | 126]) + struct.pack("!H", n)
    else:
        head += bytes([0x80 | 127]) + struct.pack("!Q", n)
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    return head + mask + masked


def decode_frame(buf: bytes) -> Optional[Tuple[bool, int, bytes, int]]:
    """(FIN, Opcode, Nutzdaten, verbrauchte Bytes) des ersten Frames in `buf`,
    oder None, solange es noch nicht vollständig angekommen ist."""
    if len(buf) < 2:
        return None
    fin = bool(buf[0] & 0x80)
    opcode = buf[0] & 0x0F
    masked = bool(buf[1] & 0x80)
    n = buf[1] & 0x7F
    pos = 2
    if n == 126:
        if len(buf) < 4:
            return None
        n = struct.unpack("!H", buf[2:4])[0]
        pos = 4
    elif n == 127:
        if len(buf) < 10:
            return None
        n = struct.unpack("!Q", buf[2:10])[0]
        pos = 10
    if n > MAX_MESSAGE:
        raise WebSocketError(f"Nachricht zu groß ({n} Bytes)")
    mask = b""
    if masked:  # Server maskieren nicht - schadet aber nicht, es zu können
        if len(buf) < pos + 4:
            return None
        mask = buf[pos : pos + 4]
        pos += 4
    if len(buf) < pos + n:
        return None
    payload = buf[pos : pos + n]
    if mask:
        payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    return fin, opcode, payload, pos + n


class WebSocket:
    """Eine Verbindung. Lesen und Schreiben aus demselben Thread."""

    def __init__(self, sock) -> None:
        self._sock = sock
        self._buf = b""
        self._parts: list = []  # Teile einer gestückelten Nachricht
        self.closed = False

    @classmethod
    def connect(
        cls, url: str, headers: Optional[Dict[str, str]] = None, timeout: float = 10
    ) -> "WebSocket":
        """Baut die Verbindung auf (ws:// oder wss://) und macht den Handshake."""
        parts = urlsplit(url)
        secure = parts.scheme in ("wss", "https")
        host = parts.hostname or ""
        port = parts.port or (443 if secure else 80)
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        try:
            sock = socket.create_connection((host, port), timeout=timeout)
        except OSError as exc:
            raise WebSocketError(str(exc)) from exc
        try:
            if secure:
                sock = ssl.create_default_context().wrap_socket(sock, server_hostname=host)
            key = base64.b64encode(os.urandom(16)).decode()
            host_header = host if parts.port is None else f"{host}:{port}"
            if ":" in host and parts.port is None:
                host_header = f"[{host}]"  # IPv6
            elif ":" in host:
                host_header = f"[{host}]:{port}"
            lines = [
                f"GET {path} HTTP/1.1",
                f"Host: {host_header}",
                "Upgrade: websocket",
                "Connection: Upgrade",
                f"Sec-WebSocket-Key: {key}",
                "Sec-WebSocket-Version: 13",
            ]
            lines += [f"{name}: {value}" for name, value in (headers or {}).items()]
            sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
            ws = cls(sock)
            status, response_headers = ws._read_handshake()
            if status != 101:
                raise WebSocketError(f"HTTP {status}")
            if response_headers.get("sec-websocket-accept") != _accept_key(key):
                raise WebSocketError("Ungültige Antwort auf den Handshake")
            return ws
        except WebSocketError:
            sock.close()
            raise
        except (OSError, ValueError) as exc:
            sock.close()
            raise WebSocketError(str(exc)) from exc

    def _read_handshake(self) -> Tuple[int, Dict[str, str]]:
        while b"\r\n\r\n" not in self._buf:
            chunk = self._sock.recv(4096)
            if not chunk:
                raise WebSocketError("Verbindung beim Handshake geschlossen")
            self._buf += chunk
            if len(self._buf) > 65536:
                raise WebSocketError("Antwort auf den Handshake zu lang")
        head, _, self._buf = self._buf.partition(b"\r\n\r\n")
        lines = head.decode("latin-1").split("\r\n")
        try:
            status = int(lines[0].split()[1])
        except (IndexError, ValueError):
            raise WebSocketError(f"Unerwartete Antwort: {lines[0][:80]!r}") from None
        headers = {}
        for line in lines[1:]:
            name, _, value = line.partition(":")
            headers[name.strip().lower()] = value.strip()
        return status, headers

    def send_text(self, text: str) -> None:
        self._send(OP_TEXT, text.encode("utf-8"))

    def _send(self, opcode: int, payload: bytes) -> None:
        try:
            self._sock.sendall(encode_frame(opcode, payload))
        except OSError as exc:
            self.closed = True
            raise WebSocketError(str(exc)) from exc

    def recv(self, timeout: Optional[float] = None) -> Optional[str]:
        """Nächste Text-Nachricht, oder None, wenn in `timeout` Sekunden keine
        vollständig ankam (halb angekommene bleiben für den nächsten Aufruf im
        Puffer). Ping beantwortet es selbst."""
        self._sock.settimeout(timeout)
        while True:
            frame = decode_frame(self._buf)
            if frame is None:
                if self.closed:
                    raise WebSocketError("Verbindung geschlossen")
                try:
                    chunk = self._sock.recv(65536)
                except socket.timeout:
                    return None
                except OSError as exc:
                    self.closed = True
                    raise WebSocketError(str(exc)) from exc
                if not chunk:
                    self.closed = True
                    raise WebSocketError("Verbindung vom Server getrennt")
                self._buf += chunk
                continue
            fin, opcode, payload, used = frame
            self._buf = self._buf[used:]
            if opcode == OP_PING:
                self._send(OP_PONG, payload)
            elif opcode == OP_CLOSE:
                self.closed = True
                try:
                    self._sock.sendall(encode_frame(OP_CLOSE, payload[:2]))
                except OSError:
                    pass
                raise WebSocketError("Verbindung vom Server geschlossen")
            elif opcode in (OP_TEXT, OP_BINARY, OP_CONT):
                self._parts.append(payload)
                if sum(len(p) for p in self._parts) > MAX_MESSAGE:
                    raise WebSocketError("Nachricht zu groß")
                if fin:
                    data, self._parts = b"".join(self._parts), []
                    return data.decode("utf-8", errors="replace")
            # Pong und Unbekanntes: ignorieren

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            try:
                self._sock.settimeout(1)
                self._sock.sendall(encode_frame(OP_CLOSE, struct.pack("!H", 1000)))
            except OSError:
                pass
        try:
            self._sock.close()
        except OSError:
            pass
