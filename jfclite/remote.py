"""Fernsteuerung über Jellyfin: andere Geräte steuern diesen Player, und
dieser Player steuert andere Geräte.

Damit ein Gerät für andere steuerbar ist, braucht es eine offene WebSocket-
Verbindung zum Server und muss seine Fähigkeiten melden - dann taucht es in
der Geräteliste der anderen auf (Jellyfin Web, Handy-App, andere PCs). Deren
Befehle (Abspielen, Pause, Weiter, Spulen, Lautstärke) kommen über diese
Verbindung an. RemoteReceiver hält sie in einem eigenen Thread offen und baut
sie nach einem Abbruch (Server-Neustart, WLAN weg) von selbst wieder auf.

Gesteuert wird ein anderes Gerät per HTTP-Aufruf an dessen Sitzung; die
Aufrufe laufen nacheinander in CommandQueue, damit die Oberfläche nie auf den
Server wartet und schnell gedrückte Tasten in der richtigen Reihenfolge
ankommen.
"""

from __future__ import annotations

import json
import queue
import threading
import time
from typing import Callable, Optional

from .websocket import WebSocket

# Was dieser Player auf Zuruf kann (Play und Playstate decken Abspielen,
# Pause, Weiter/Zurück, Spulen und Stopp ab)
SUPPORTED_COMMANDS = [
    "Play",
    "PlayState",
    "SetVolume",
    "VolumeUp",
    "VolumeDown",
    "Mute",
    "Unmute",
    "ToggleMute",
    "DisplayMessage",
]
# Nachrichtentypen, die als Befehl an die App gehen; alles andere (z.B.
# "UserDataChanged") betrifft diesen Player nicht
COMMAND_TYPES = ("Play", "Playstate", "GeneralCommand")


class RemoteReceiver:
    """Hält die Verbindung offen, über die andere Geräte diesen Player steuern."""

    RETRY_DELAYS = (5, 10, 20, 30, 60)  # Sekunden bis zum nächsten Versuch
    DEFAULT_KEEPALIVE = 30.0

    def __init__(self, client, connect=WebSocket.connect, clock: Callable[[], float] = time.monotonic):
        self._client = client
        self._connect = connect  # austauschbar für die Tests
        self._clock = clock
        self._handler: Optional[Callable[[str, dict], None]] = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.connected = False  # Verbindung steht und Fähigkeiten sind gemeldet

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, handler: Callable[[str, dict], None]) -> None:
        """handler(Nachrichtentyp, Daten) wird im Thread der Verbindung aufgerufen."""
        self._handler = handler
        if self.running and not self._stop.is_set():
            return
        # Ein gerade beendeter Thread läuft mit seinem eigenen Stopp-Signal aus
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._run, args=(self._stop,), name="jellyfin-remote", daemon=True
        )
        self._thread.start()

    def stop(self, wait: bool = True) -> None:
        """Verbindung schließen: das Gerät verschwindet aus den Listen der anderen.
        Beim Beenden mit wait - das muss vor client.logout() fertig sein."""
        self._stop.set()
        if wait and self._thread is not None:
            self._thread.join(timeout=3)

    def close(self) -> None:
        self.stop(wait=True)

    def _run(self, stop: threading.Event) -> None:
        attempt = 0
        while not stop.is_set():
            try:
                ws = self._connect(
                    self._client.websocket_url(), headers=self._client.websocket_headers(), timeout=10
                )
            except Exception:
                ws = None
            if ws is not None:
                try:
                    self._client.report_capabilities(SUPPORTED_COMMANDS)
                    attempt = 0
                    self.connected = True
                    self._listen(ws, stop)
                except Exception:
                    pass  # Server weg, Token widerrufen ... -> später neu versuchen
                finally:
                    self.connected = False
                    ws.close()
            if stop.is_set():
                return
            stop.wait(self.RETRY_DELAYS[min(attempt, len(self.RETRY_DELAYS) - 1)])
            attempt += 1

    def _listen(self, ws, stop: threading.Event) -> None:
        keepalive = self.DEFAULT_KEEPALIVE
        next_keepalive = self._clock() + keepalive
        while not stop.is_set():
            message = ws.recv(timeout=1.0)
            now = self._clock()
            if now >= next_keepalive:
                # Ohne Lebenszeichen trennt der Server nach ~60 s
                ws.send_text('{"MessageType":"KeepAlive"}')
                next_keepalive = now + keepalive
            if message is None:
                continue
            try:
                data = json.loads(message)
            except ValueError:
                continue
            if not isinstance(data, dict):
                continue
            kind = data.get("MessageType")
            payload = data.get("Data")
            if kind == "ForceKeepAlive" and isinstance(payload, (int, float)) and payload > 0:
                # Der Server nennt seine Frist; die offiziellen Apps melden sich
                # nach der Hälfte
                keepalive = max(5.0, payload / 2)
                next_keepalive = min(next_keepalive, now + keepalive)
            elif kind in COMMAND_TYPES and isinstance(payload, dict) and self._handler:
                try:
                    self._handler(kind, payload)
                except Exception:
                    pass  # ein kaputter Befehl darf die Verbindung nicht beenden


class CommandQueue:
    """Führt Aufrufe an andere Geräte nacheinander in einem Hintergrund-Thread aus."""

    def __init__(self, on_error: Callable[[Exception], None], on_done: Callable[[], None]):
        self._on_error = on_error
        self._on_done = on_done
        self._queue: "queue.Queue[Optional[Callable[[], None]]]" = queue.Queue()
        self._thread = threading.Thread(target=self._run, name="jellyfin-remote-send", daemon=True)
        self._thread.start()

    def put(self, call: Callable[[], None]) -> None:
        self._queue.put(call)

    def close(self) -> None:
        self._queue.put(None)
        self._thread.join(timeout=3)

    def _run(self) -> None:
        while True:
            call = self._queue.get()
            if call is None:
                return
            try:
                call()
            except Exception as exc:
                self._on_error(exc)
            else:
                if self._queue.empty():
                    self._on_done()
