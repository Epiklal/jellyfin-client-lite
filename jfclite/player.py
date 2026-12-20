"""Steuert eine einzelne mpv-Instanz über den JSON-IPC-Socket.

mpv macht die eigentliche Dekodierung/Wiedergabe (effizient, hardwarebeschleunigt
wo möglich) - wir schicken nur schlanke JSON-Kommandos. Kein zusätzliches
Audio-Backend, keine eigene Dekodierung -> minimaler CPU-/RAM-Verbrauch hier.
"""

from __future__ import annotations

import glob
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from typing import Any, Optional

from . import STATE_DIR, ipc
from .i18n import t


def find_mpv(configured: Optional[str] = None) -> Optional[str]:
    """Pfad zu mpv, oder None. Mit `configured` (mpv_path aus der Config,
    mpv selbst oder sein Ordner) nur dort. Sonst der PATH, unter Windows
    vorher der Programmordner (für ein einfach daneben entpacktes mpv) und
    danach die Registry, unter macOS Homebrew und mpv.app - jeweils Orte,
    die oft nicht im PATH stehen."""
    exe = "mpv.exe" if ipc.WINDOWS else "mpv"
    if configured:
        path = os.path.expandvars(os.path.expanduser(configured))
        if os.path.isdir(path):
            path = os.path.join(path, exe)
        return path if os.path.isfile(path) else None

    candidates = []
    if ipc.WINDOWS:
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        candidates.append(os.path.join(here, exe))
        # Entpackt heißt der Ordner z.B. mpv-x86_64-20250928-git-..., je nach
        # Entpackprogramm noch mit einem Unterordner gleichen Namens
        for pattern in (("mpv*", exe), ("mpv*", "*", exe)):
            candidates += sorted(glob.glob(os.path.join(here, *pattern)), reverse=True)
    candidates.append(shutil.which(exe))
    if ipc.WINDOWS:
        candidates += _registered_mpv()
    elif sys.platform == "darwin":
        candidates += [
            "/opt/homebrew/bin/mpv",
            "/usr/local/bin/mpv",
            "/Applications/mpv.app/Contents/MacOS/mpv",
            os.path.expanduser("~/Applications/mpv.app/Contents/MacOS/mpv"),
        ]
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return None


def _registered_mpv() -> list[str]:
    """Windows: wo Installer mpv in der Registry eintragen, ohne es in den
    PATH zu legen - App Paths (mpv-install.bat aus dem mpv-Download) und
    "Öffnen mit" (u.a. winget install shinchiro.mpv)."""
    import winreg

    keys = [
        r"Software\Microsoft\Windows\CurrentVersion\App Paths\mpv.exe",
        r"Software\Classes\Applications\mpv.exe\shell\open\command",
    ]
    paths = []
    for key in keys:
        for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                value = winreg.QueryValue(root, key)
            except OSError:
                continue
            # z.B. "C:\Program Files\MPV Player\mpv.exe" "%1"
            match = re.match(r'\s*"?([^"]*?mpv\.exe)', os.path.expandvars(value), re.IGNORECASE)
            if match:
                paths.append(match.group(1))
    return paths


def _find_mpris_plugin() -> Optional[str]:
    """Sucht nach dem mpv-mpris-Plugin (macht mpv über D-Bus/MPRIS steuerbar,
    z.B. per Medientasten oder dem Media-Widget von GNOME/KDE - inklusive
    Vorspulen, auch wenn das Terminal nicht fokussiert ist).

    Fragt zuerst dpkg direkt (zuverlässig, unabhängig vom genauen Pfad, den
    die jeweilige Distro verwendet), fällt sonst auf bekannte Pfade zurück.
    Nur Linux - unter Windows/macOS bringt mpv seine Mediensteuerung selbst mit.
    """
    if not sys.platform.startswith("linux"):
        return None
    try:
        result = subprocess.run(
            ["dpkg", "-L", "mpv-mpris"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        if result.returncode == 0:
            for line in result.stdout.splitlines():
                if line.endswith(".so") and os.path.isfile(line):
                    return line
    except (OSError, subprocess.SubprocessError):
        pass

    candidates = [
        os.path.expanduser("~/.config/mpv/scripts/mpris.so"),
        "/etc/mpv/scripts/mpris.so",
        *glob.glob("/usr/lib/*/mpv-mpris/mpris.so"),
        *glob.glob("/usr/lib/mpv-mpris/mpris.so"),
        *glob.glob("/usr/lib/*/mpris.so"),
    ]
    for path in candidates:
        if os.path.isfile(path):
            return path
    return None


# Spart RAM/Threads: mpvs eingebaute Lua-Skripte (Bildschirm-Bedienelemente,
# Konsole, Statistik, youtube-dl, ...) werden ohne Fenster nie gebraucht, und
# der Cache hält nur ein Stück des Titels statt der ganzen Datei (~45 s
# CD-FLAC voraus, 10 s Zurückspulen bleibt im Cache). Bricht die Verbindung
# ab (z.B. nach langer Pause), setzt mpv selbst an der richtigen Stelle fort.
LEAN_OPTIONS = [
    "--osc=no",
    "--ytdl=no",
    "--load-stats-overlay=no",
    "--load-console=no",
    "--load-auto-profiles=no",
    "--load-select=no",
    "--load-positioning=no",
    "--load-commands=no",
    "--demuxer-max-bytes=8MiB",
    "--demuxer-max-back-bytes=4MiB",
    # Öffnet den nächsten Titel schon vor dem Ende des aktuellen - kürzt die
    # Lücke beim Übergang, die sonst der Verbindungsaufbau kostet
    "--prefetch-playlist=yes",
]


def replaygain_args(mode: object) -> list[str]:
    """mpv-Option zur Config-Einstellung "replaygain" ("track" oder "album").
    Alles andere heißt aus. Die Werte stehen in den Tags der Datei."""
    return [f"--replaygain={mode}"] if mode in ("track", "album") else []


def _known_options(mpv: str) -> set[str]:
    """Optionen, die die installierte mpv-Version kennt (leer, wenn sich mpv
    nicht fragen lässt). Unbekannte Optionen ließen mpv gar nicht erst
    starten, z.B. ältere mpv unter Ubuntu."""
    try:
        out = subprocess.run(
            [mpv, "--list-options"],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            # großzügig: beim allerersten Start prüft unter Windows oft noch
            # der Virenscanner die mpv.exe
            timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return set()
    return {line.split()[0] for line in out.splitlines() if line.lstrip().startswith("--")}


class MPVPlayer:
    EXECUTABLE = "mpv"  # run.py setzt hier den Pfad aus find_mpv() ein
    LOG_DIR = str(STATE_DIR)
    LOG_PATH = os.path.join(LOG_DIR, "mpv.log")
    LOG_MAX_BYTES = 1_000_000  # darüber wird beim Start neu angefangen (alte -> .1)

    def __init__(self, extra_args: Optional[list[str]] = None):
        known = _known_options(self.EXECUTABLE)
        self._sock = None  # socket.socket oder ipc._WindowsPipe
        self._socket_path: Optional[str] = None
        child = None
        if not ipc.WINDOWS and "--input-ipc-client" in known:
            # mpv bekommt ein Ende eines Socket-Paars vererbt, statt selbst einen
            # Socket anzulegen. Geht unser Ende zu - auch wenn Python per Signal
            # oder kill -9 stirbt, ohne aufzuräumen -, beendet sich mpv von
            # selbst, statt verwaist weiterzuspielen (samt MPRIS-Eintrag), und
            # es bleibt keine Socket-Datei liegen.
            self._sock, child = socket.socketpair()
            self._sock.settimeout(2)
            ipc_arg = f"--input-ipc-client=fd://{child.fileno()}"
        else:
            # Windows und ältere mpv: Über den Socket lässt sich mpv komplett
            # steuern (bis hin zum Starten von Programmen) - daher im privaten
            # Laufzeitordner statt in /tmp. Kurzer Name: macOS erlaubt nur 104
            # Zeichen, und dessen $TMPDIR ist lang.
            name = f"jfclite-mpv-{uuid.uuid4().hex[:16]}"
            if ipc.WINDOWS:
                self._socket_path = rf"\\.\pipe\{name}"
            else:
                self._socket_path = os.path.join(
                    os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir(),
                    f"{name}.sock",
                )
            ipc_arg = f"--input-ipc-server={self._socket_path}"
        args = [
            self.EXECUTABLE,
            "--no-video",
            "--idle=yes",
            "--force-window=no",
            "--msg-level=all=warn,mpris=info",
            ipc_arg,
            *[opt for opt in LEAN_OPTIONS if opt.split("=")[0] in known],
        ]
        if extra_args:
            args.extend(extra_args)
        # mpv-mpris automatisch laden, falls installiert, aber noch nicht
        # in einem der von mpv automatisch gescannten Script-Ordner liegt.
        # Das gibt System-Mediensteuerung (Medientasten, GNOME/KDE-Widget).
        # realpath: Debian legt /etc/mpv/scripts/mpris.so als Symlink auf
        # /usr/lib/mpv-mpris/mpris.so an - ohne Auflösen würde das Plugin
        # doppelt geladen (zwei MPRIS-Player, kaputte D-Bus-Registrierung).
        auto_scanned = {
            os.path.realpath(os.path.expanduser("~/.config/mpv/scripts/mpris.so")),
            os.path.realpath("/etc/mpv/scripts/mpris.so"),
        }
        plugin = _find_mpris_plugin()
        if plugin and os.path.realpath(plugin) not in auto_scanned:
            args.append(f"--script={plugin}")

        os.makedirs(self.LOG_DIR, exist_ok=True)
        try:
            if os.path.getsize(self.LOG_PATH) > self.LOG_MAX_BYTES:
                os.replace(self.LOG_PATH, self.LOG_PATH + ".1")
        except OSError:
            pass
        with open(self.LOG_PATH, "a", encoding="utf-8") as log:
            log.write(
                f"\n--- Start {time.strftime('%Y-%m-%d %H:%M:%S')} ---\n"
                f"MPRIS-Plugin gefunden: {plugin or 'NEIN - mpv-mpris installiert?'}\n"
                f"mpv-Kommando: {' '.join(args)}\n"
            )
        log_file = open(self.LOG_PATH, "a", encoding="utf-8")
        self._log_file = log_file
        # stdin=DEVNULL: sonst liest mpv Tastendrücke aus demselben Terminal
        # mit und schnappt sie der TUI weg.
        self._proc = subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=log_file,
            # Windows: kein eigenes Konsolenfenster für mpv aufpoppen lassen
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            pass_fds=(child.fileno(),) if child else (),
        )
        if child:
            child.close()  # gehört jetzt mpv - sonst merken wir sein Ende nicht
        self._recv_buf = b""
        self._request_id = 0
        self._current_pos = 0  # Playlist-Index des laufenden Titels, siehe set_neighbors()
        # Titel hintereinander, die sich nicht laden ließen (Server weg, 503 ...)
        self.failures = 0
        # Großzügiges Zeitlimit wegen des Virenscanners beim ersten Start
        # unter Windows - beendet sich mpv vorher, geht es sofort weiter.
        try:
            self._connect(timeout=15)
        except Exception:
            self.shutdown()
            raise

    def _connect(self, timeout: float = 5) -> None:
        deadline = time.time() + timeout
        while time.time() < deadline and self._proc.poll() is None:
            if self._socket_path is None:
                # Socket-Paar: steht schon, warten, bis mpv antwortet
                if self._command("get_property", "mpv-version"):
                    return
            # (Windows-Pipes nicht per exists() prüfen - das verbraucht eine
            # Verbindung von mpv)
            elif ipc.WINDOWS or os.path.exists(self._socket_path):
                try:
                    self._sock = ipc.connect(self._socket_path, timeout=2)
                    return
                except OSError:
                    pass
            time.sleep(0.05)
        raise RuntimeError(t("Keine Verbindung zu mpv, Details stehen in {path}", path=self.LOG_PATH))

    @property
    def pid(self) -> int:
        """Prozess-ID von mpv - darüber findet das Panel-Widget dessen
        MPRIS-Eintrag (Vorspulen, Weiter/Zurück)."""
        return self._proc.pid

    @property
    def alive(self) -> bool:
        """False, sobald mpv beendet ist - abgestürzt oder von außen gekillt."""
        return self._proc.poll() is None

    @property
    def exit_code(self) -> Optional[int]:
        """Exit-Code von mpv (negativ: Nummer des Signals), solange es läuft None."""
        return self._proc.returncode

    def _read_line(self) -> Optional[dict]:
        """Liest genau eine JSON-Zeile vom Socket (aus Puffer oder neu empfangen)."""
        while b"\n" not in self._recv_buf:
            try:
                chunk = self._sock.recv(4096)
            except OSError:  # Zeitlimit, oder mpv ist weg (abgestürzt/beendet)
                return None
            if not chunk:
                return None
            self._recv_buf += chunk
        line, _, self._recv_buf = self._recv_buf.partition(b"\n")
        try:
            return json.loads(line.decode("utf-8"))
        except Exception:
            return None

    def _command(self, *args: Any) -> Any:
        """Schickt ein Kommando und wartet gezielt auf DIE Antwort mit passender
        request_id - mpv schickt über denselben Socket auch unaufgeforderte
        Events (z.B. beim Trackwechsel), die hier übersprungen werden müssen."""
        if self._sock is None:
            return None
        self._request_id += 1
        req_id = self._request_id
        payload = json.dumps({"command": list(args), "request_id": req_id}) + "\n"
        try:
            self._sock.sendall(payload.encode("utf-8"))
        except OSError:  # mpv ist weg - die TUI soll dabei nicht mit abstürzen
            return None
        for _ in range(50):  # Obergrenze gegen Endlosschleife bei Event-Flut
            msg = self._read_line()
            if msg is None:
                return None
            if msg.get("request_id") == req_id:
                return msg
            # sonst: unaufgefordertes Event -> mitzählen, weiterlesen
            self._on_event(msg)
        return None

    def _on_event(self, msg: dict) -> None:
        event = msg.get("event")
        if event == "end-file" and msg.get("reason") == "error":
            self.failures += 1
        elif event == "file-loaded":
            self.failures = 0

    def load(self, url: str) -> None:
        if not self.is_idle:
            self._command("loadfile", url, "replace")
            return
        # mpv-mpris 0.7 (Debian) meldet den Wechsel Leerlauf -> Wiedergabe
        # nicht und bleibt auf "Stopped" - KDE/GNOME halten den Player dann
        # für gestoppt. Ein echter Pause-Wechsel setzt den Status korrekt.
        self.play_pause(True)
        self._command("loadfile", url, "replace")
        self.play_pause(False)

    def set_http_headers(self, headers: list[str]) -> None:
        """Per IPC statt als Startargument: Argumente sieht jeder Benutzer
        des PCs (z.B. mit ps)."""
        self._command("set_property", "http-header-fields", headers)

    def set_neighbors(self, prev_url: Optional[str], next_url: Optional[str]) -> None:
        """Legt Vorgänger/Nachfolger um den laufenden Titel in mpvs Playlist:
        so funktionieren Weiter/Zurück über MPRIS (Medientasten, KDE/GNOME-
        Widget), und mpv spielt am Titelende direkt weiter."""
        self._command("playlist-clear")  # entfernt alles außer dem laufenden Titel
        if next_url:
            self._command("loadfile", next_url, "append")
        if prev_url:
            self._command("loadfile", prev_url, "append")
            self._command("playlist-move", 2 if next_url else 1, 0)
        self._current_pos = 1 if prev_url else 0

    def playlist_step(self) -> int:
        """+1/-1, wenn mpv seit set_neighbors() selbst zum Nachfolger/Vorgänger
        gewechselt ist (Titelende oder MPRIS), sonst 0."""
        pos = self.get_property("playlist-pos")
        if pos is None or pos < 0:
            return 0
        step = pos - self._current_pos
        return step if step in (-1, 1) else 0

    def stop(self) -> None:
        """Hält an und leert die Playlist (mpv springt sonst selbst weiter)."""
        self.play_pause(True)  # Pause-Knopf und MPRIS zeigen dann "angehalten"
        self._command("stop")

    def play_pause(self, pause: Optional[bool] = None) -> None:
        if pause is None:
            self._command("cycle", "pause")
        else:
            self._command("set_property", "pause", pause)

    def change_volume(self, delta: int) -> None:
        # "add" statt eigenem Zähler: bleibt synchron, wenn die Lautstärke
        # über MPRIS (KDE/GNOME-Widget) geändert wurde; mpv begrenzt selbst.
        self._command("add", "volume", delta)

    def set_volume(self, percent: int) -> None:
        self._command("set_property", "volume", max(0, percent))

    @property
    def volume(self) -> float:
        return self.get_property("volume") or 0.0

    def set_mute(self, mute: Optional[bool] = None) -> None:
        """Stumm schalten (True), wieder an (False) oder umschalten (None)."""
        if mute is None:
            self._command("cycle", "mute")
        else:
            self._command("set_property", "mute", mute)

    @property
    def muted(self) -> bool:
        return bool(self.get_property("mute"))

    def get_property(self, name: str) -> Any:
        resp = self._command("get_property", name)
        if resp and "data" in resp:
            return resp["data"]
        return None

    @property
    def position(self) -> float:
        return self.get_property("time-pos") or 0.0

    @property
    def duration(self) -> float:
        return self.get_property("duration") or 0.0

    @property
    def is_paused(self) -> bool:
        return bool(self.get_property("pause"))

    @property
    def is_idle(self) -> bool:
        """True, wenn der aktuelle Titel zu Ende ist (mpv fällt in --idle)."""
        return bool(self.get_property("idle-active"))

    def seek(self, seconds: float, relative: bool = True) -> None:
        self._command("seek", seconds, "relative" if relative else "absolute")

    def shutdown(self) -> None:
        try:
            self._command("quit")
        except Exception:
            pass
        try:
            if self._sock:
                self._sock.close()
        except Exception:
            pass
        try:
            self._proc.terminate()
        except Exception:
            pass
        if self._socket_path and not ipc.WINDOWS:
            try:
                os.remove(self._socket_path)
            except OSError:
                pass
        try:
            self._log_file.close()
        except Exception:
            pass
