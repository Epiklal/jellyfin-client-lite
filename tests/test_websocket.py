"""Der kleine WebSocket-Client: Frames, Handshake und Verbindung - gegen einen
Server im selben Prozess, ohne Netzwerk nach draußen."""

import base64
import hashlib
import socket
import struct
import threading

import pytest

from jfclite.websocket import (
    GUID,
    OP_CLOSE,
    OP_CONT,
    OP_PING,
    OP_PONG,
    OP_TEXT,
    WebSocket,
    WebSocketError,
    decode_frame,
    encode_frame,
)


@pytest.mark.parametrize("size", [0, 5, 125, 126, 200, 65535, 70000])
def test_frames_survive_the_round_trip(size):
    payload = bytes(i % 251 for i in range(size))
    frame = encode_frame(OP_TEXT, payload)
    fin, opcode, data, used = decode_frame(frame)
    assert (fin, opcode, data, used) == (True, OP_TEXT, payload, len(frame))


def test_client_frames_are_masked():
    frame = encode_frame(OP_TEXT, b"KeepAlive", mask=b"\x01\x02\x03\x04")
    assert frame[1] & 0x80  # Maskenbit
    assert b"KeepAlive" not in frame


def test_incomplete_frames_wait_for_more_data():
    frame = encode_frame(OP_TEXT, b"x" * 300)
    for cut in (0, 1, 3, 7, len(frame) - 1):
        assert decode_frame(frame[:cut]) is None


def test_unmasked_server_frame():
    frame = bytes([0x81, 5]) + b"Hallo"
    assert decode_frame(frame + b"rest") == (True, OP_TEXT, b"Hallo", 7)


def test_oversized_frame_is_refused():
    head = bytes([0x81, 127]) + struct.pack("!Q", 1 << 40)
    with pytest.raises(WebSocketError):
        decode_frame(head)


def server_frame(opcode, payload, fin=True):
    head = bytes([(0x80 if fin else 0) | opcode])
    if len(payload) < 126:
        return head + bytes([len(payload)]) + payload
    return head + bytes([126]) + struct.pack("!H", len(payload)) + payload


class FakeServer:
    """Nimmt eine Verbindung an, beantwortet den Handshake (oder nicht) und
    spielt dann `frames` ab. Was der Client schickt, landet in `received`."""

    def __init__(self, frames=(), status=101, accept=None):
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.port = self.listener.getsockname()[1]
        self.frames = list(frames)
        self.status = status
        self.accept = accept
        self.request = ""
        self.received = []
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        conn, _ = self.listener.accept()
        with conn:
            data = b""
            while b"\r\n\r\n" not in data:
                data += conn.recv(4096)
            self.request = data.decode("latin-1")
            key = next(
                line.split(":", 1)[1].strip()
                for line in self.request.split("\r\n")
                if line.lower().startswith("sec-websocket-key:")
            )
            accept = self.accept or base64.b64encode(
                hashlib.sha1((key + GUID).encode()).digest()
            ).decode()
            conn.sendall(
                (
                    f"HTTP/1.1 {self.status} Switching Protocols\r\nUpgrade: websocket\r\n"
                    f"Connection: Upgrade\r\nSec-WebSocket-Accept: {accept}\r\n\r\n"
                ).encode()
            )
            if self.status != 101:
                return
            for frame in self.frames:
                conn.sendall(frame)
            conn.settimeout(2)
            buf = b""
            try:
                while True:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
                    while (frame := decode_frame(buf)) is not None:
                        self.received.append(frame[:3])
                        buf = buf[frame[3] :]
                        if frame[1] == OP_CLOSE:
                            return
            except OSError:
                pass

    def url(self, path="/socket?deviceId=abc"):
        return f"ws://127.0.0.1:{self.port}{path}"


def test_handshake_sends_path_and_headers():
    server = FakeServer()
    ws = WebSocket.connect(server.url(), headers={"Authorization": "MediaBrowser Token=x"})
    ws.close()
    server.thread.join(2)
    first, *lines = server.request.split("\r\n")
    assert first == "GET /socket?deviceId=abc HTTP/1.1"
    assert f"Host: 127.0.0.1:{server.port}" in lines
    assert "Authorization: MediaBrowser Token=x" in lines
    assert "Sec-WebSocket-Version: 13" in lines


def test_messages_pings_and_fragments():
    server = FakeServer(
        [
            server_frame(OP_TEXT, b'{"MessageType":"ForceKeepAlive","Data":60}'),
            server_frame(OP_PING, b"p1"),
            server_frame(OP_TEXT, b"Teil 1, ", fin=False),
            server_frame(OP_CONT, b"Teil 2", fin=True),
            server_frame(OP_TEXT, "Grüße".encode() * 40),
        ]
    )
    ws = WebSocket.connect(server.url())
    assert ws.recv(timeout=2) == '{"MessageType":"ForceKeepAlive","Data":60}'
    assert ws.recv(timeout=2) == "Teil 1, Teil 2"  # Ping dazwischen beantwortet es selbst
    assert ws.recv(timeout=2) == "Grüße" * 40
    assert ws.recv(timeout=0.1) is None  # nichts weiter da
    ws.send_text('{"MessageType":"KeepAlive"}')
    ws.close()
    server.thread.join(2)
    assert server.received == [
        (True, OP_PONG, b"p1"),
        (True, OP_TEXT, b'{"MessageType":"KeepAlive"}'),
        (True, OP_CLOSE, struct.pack("!H", 1000)),
    ]


def test_server_closing_ends_the_connection():
    server = FakeServer([server_frame(OP_CLOSE, struct.pack("!H", 1001))])
    ws = WebSocket.connect(server.url())
    with pytest.raises(WebSocketError):
        ws.recv(timeout=2)
    assert ws.closed
    with pytest.raises(WebSocketError):
        ws.recv(timeout=0.1)


def test_refused_handshake():
    server = FakeServer(status=401)
    with pytest.raises(WebSocketError, match="401"):
        WebSocket.connect(server.url())


def test_wrong_accept_key_is_refused():
    server = FakeServer(accept="falsch")
    with pytest.raises(WebSocketError):
        WebSocket.connect(server.url())


def test_unreachable_server():
    listener = socket.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    listener.close()
    with pytest.raises(WebSocketError):
        WebSocket.connect(f"ws://127.0.0.1:{port}/socket", timeout=2)
