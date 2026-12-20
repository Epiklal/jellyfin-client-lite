"""Die Verbindung, über die andere Geräte diesen Player steuern, und die
Warteschlange für Befehle an andere Geräte - ohne Netzwerk."""

import json
import threading
import time

import pytest

from jfclite.remote import SUPPORTED_COMMANDS, CommandQueue, RemoteReceiver
from jfclite.websocket import WebSocketError


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


class FakeSocket:
    """Liefert die Nachrichten aus `script` (None = Zeitlimit ohne Nachricht);
    danach bricht die Verbindung ab, außer hold=True."""

    def __init__(self, script, clock=None, hold=False):
        self.script = list(script)
        self.clock = clock
        self.hold = hold
        self.sent = []
        self.sent_at = []
        self.closed = False

    def recv(self, timeout=None):
        if self.clock is not None:
            self.clock.now += 1
        if self.script:
            item = self.script.pop(0)
            if isinstance(item, Exception):
                raise item
            return item if item is None else json.dumps(item)
        if self.hold:
            time.sleep(0.01)
            return None
        raise WebSocketError("weg")

    def send_text(self, text):
        self.sent.append(json.loads(text))
        self.sent_at.append(self.clock.now if self.clock else None)

    def close(self):
        self.closed = True


class FakeClient:
    def __init__(self, fail_capabilities=False):
        self.capabilities = []
        self.fail_capabilities = fail_capabilities

    def websocket_url(self):
        return "ws://jelly.test/socket?deviceId=d"

    def websocket_headers(self):
        return {"Authorization": "x"}

    def report_capabilities(self, commands):
        if self.fail_capabilities:
            raise OSError("401")
        self.capabilities.append(commands)


@pytest.fixture(autouse=True)
def fast_retries(monkeypatch):
    monkeypatch.setattr(RemoteReceiver, "RETRY_DELAYS", (0.01,))


def wait_until(condition, timeout=3.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return False


def test_commands_reach_the_app_and_the_rest_is_ignored():
    sockets = [
        FakeSocket(
            [
                {"MessageType": "ForceKeepAlive", "Data": 60},
                {"MessageType": "UserDataChanged", "Data": {"UserId": "u"}},
                {"MessageType": "Play", "Data": {"ItemIds": ["a"], "PlayCommand": "PlayNow"}},
                {"MessageType": "Playstate", "Data": {"Command": "Pause"}},
                {"MessageType": "GeneralCommand", "Data": {"Name": "SetVolume", "Arguments": {"Volume": "5"}}},
                {"MessageType": "Playstate", "Data": "kaputt"},
                "kein Objekt",
            ],
            hold=True,
        )
    ]
    client = FakeClient()
    received = []
    receiver = RemoteReceiver(client, connect=lambda url, headers, timeout: sockets[0])
    receiver.start(lambda kind, data: received.append((kind, data)))
    assert wait_until(lambda: len(received) == 3)
    assert wait_until(lambda: receiver.connected)
    receiver.close()
    assert [kind for kind, _ in received] == ["Play", "Playstate", "GeneralCommand"]
    assert received[2][1]["Arguments"] == {"Volume": "5"}
    assert client.capabilities == [SUPPORTED_COMMANDS]
    assert sockets[0].closed and not receiver.running and not receiver.connected


def test_keepalive_follows_the_servers_deadline():
    clock = Clock()
    ws = FakeSocket([{"MessageType": "ForceKeepAlive", "Data": 10}] + [None] * 12, clock=clock, hold=True)
    receiver = RemoteReceiver(FakeClient(), connect=lambda *a, **k: ws, clock=clock)
    receiver.start(lambda kind, data: None)
    assert wait_until(lambda: len(ws.sent) >= 3)
    receiver.close()
    # Frist 10 s -> alle 5 s ein Lebenszeichen (jeder recv-Aufruf = 1 s), das
    # erste 5 s nach der Ansage
    assert ws.sent[0] == {"MessageType": "KeepAlive"}
    assert ws.sent_at[:3] == [106.0, 111.0, 116.0]


def test_a_failing_handler_keeps_the_connection():
    ws = FakeSocket(
        [
            {"MessageType": "Playstate", "Data": {"Command": "Pause"}},
            {"MessageType": "Playstate", "Data": {"Command": "Unpause"}},
        ],
        hold=True,
    )
    seen = []

    def handler(kind, data):
        seen.append(data["Command"])
        raise RuntimeError("kaputt")

    receiver = RemoteReceiver(FakeClient(), connect=lambda *a, **k: ws)
    receiver.start(handler)
    assert wait_until(lambda: len(seen) == 2)
    receiver.close()


def test_reconnects_after_the_connection_drops():
    attempts = []

    def connect(url, headers, timeout):
        attempts.append(url)
        if len(attempts) == 1:
            raise WebSocketError("Server startet gerade neu")
        if len(attempts) == 2:
            return FakeSocket([{"MessageType": "Playstate", "Data": {"Command": "Pause"}}])
        return FakeSocket([{"MessageType": "Playstate", "Data": {"Command": "Unpause"}}], hold=True)

    client = FakeClient()
    received = []
    receiver = RemoteReceiver(client, connect=connect)
    receiver.start(lambda kind, data: received.append(data["Command"]))
    assert wait_until(lambda: received == ["Pause", "Unpause"])
    receiver.close()
    # Fähigkeiten nach jeder neuen Verbindung neu melden - sonst ist das
    # Gerät nach einem Server-Neustart nicht mehr steuerbar
    assert len(client.capabilities) == 2


def test_rejected_capabilities_retry_later():
    sockets = []

    def connect(*args, **kwargs):
        sockets.append(FakeSocket([], hold=True))
        return sockets[-1]

    receiver = RemoteReceiver(FakeClient(fail_capabilities=True), connect=connect)
    receiver.start(lambda kind, data: None)
    assert wait_until(lambda: len(sockets) >= 2)
    receiver.close()
    assert all(ws.closed for ws in sockets)


def test_stop_without_waiting_and_start_again():
    ws_list = []

    def connect(*args, **kwargs):
        ws_list.append(FakeSocket([], hold=True))
        return ws_list[-1]

    receiver = RemoteReceiver(FakeClient(), connect=connect)
    receiver.start(lambda kind, data: None)
    assert wait_until(lambda: receiver.connected)
    receiver.stop(wait=False)  # Einstellung ausgeschaltet
    receiver.start(lambda kind, data: None)  # ... und gleich wieder an
    assert wait_until(lambda: len(ws_list) == 2 and ws_list[0].closed)
    assert receiver.running
    receiver.close()
    assert all(ws.closed for ws in ws_list)


def test_command_queue_keeps_the_order_and_reports_errors():
    done = threading.Event()
    errors = []
    calls = []
    queue = CommandQueue(errors.append, done.set)

    def slow(n):
        def call():
            time.sleep(0.01 * (3 - n))
            calls.append(n)
        return call

    def fail():
        raise OSError("Gerät weg")

    for n in range(3):
        queue.put(slow(n))
    queue.put(fail)
    queue.put(slow(2))
    assert done.wait(2)
    queue.close()
    assert calls == [0, 1, 2, 2]
    assert [str(e) for e in errors] == ["Gerät weg"]
