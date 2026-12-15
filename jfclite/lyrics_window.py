"""Eigenes Fenster mit Songtext, Cover, Vorspul-Balken und Knöpfen.

Dasselbe wie das Popup des KDE-Plasma-Widgets (plasmoid/), nur als normale
App zum Starten - z.B. für andere Desktops oder als zweites Fenster neben
dem Terminal. Liest dieselben Dateien, die die App nach
$XDG_RUNTIME_DIR/jellyfin-client-lite/ schreibt (siehe nowplaying.py), und
steuert wie das Widget per MPRIS gezielt den mpv-Prozess der App.

Starten: python3 -m jfclite.lyrics_window (bzw. jellyfin-client-lite-lyrics).
Braucht PySide6 (Debian/Ubuntu: python3-pyside6.qtwidgets).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, List, Optional, Sequence

from . import NAME
from .i18n import t
from .nowplaying import LYRICS_FILENAME, default_path

POLL_MS = 500  # so oft schaut das Fenster nach, was die App meldet
TICK_MS = 200  # Position zwischen zwei Meldungen weiterzählen
MAX_STATE_BYTES = 65536
MAX_LYRICS_BYTES = 1048576
LEAD = 0.15  # Zeile etwas früher wechseln, wie im Widget
FOLLOW_PAUSE = 3.0  # so lange nach eigenem Scrollen nicht zurückspringen


# --- ohne Qt (getestet in tests/test_lyrics_window.py) ---------------------


def pid_alive(pid: Any) -> bool:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if sys.platform == "win32":
        return _pid_alive_windows(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # gibt es, gehört nur jemand anderem
    except OSError:
        return False
    return True


def _pid_alive_windows(pid: int) -> bool:
    # Nicht os.kill(pid, 0): unter Windows ist 0 == signal.CTRL_C_EVENT, das
    # schickt ein echtes Strg+C an die ganze Konsole und beendet uns selbst.
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    ERROR_ACCESS_DENIED = 5
    STILL_ACTIVE = 259

    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        # gibt es, gehört nur jemand anderem
        return ctypes.get_last_error() == ERROR_ACCESS_DENIED
    try:
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return code.value == STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def read_text(path: Path, limit: int) -> Optional[str]:
    try:
        with open(path, "rb") as f:
            return f.read(limit).decode("utf-8", "replace")
    except OSError:
        return None


def parse_state(raw: Optional[str]) -> Optional[dict]:
    """now-playing.json -> dict, None wenn die App nicht (mehr) läuft.
    Wirft ValueError bei halb geschriebener Datei - dann gilt der alte Stand."""
    if not raw or not raw.strip():
        return None
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("kein Objekt")
    if not pid_alive(data.get("pid")):
        return None  # nach einem Absturz keinen alten Titel stehen lassen
    return data


def parse_lyrics(raw: Optional[str], track_id: str) -> Optional[List[list]]:
    """lyrics.json -> [[Start oder None, Text], ...] wenn sie zum Titel passt."""
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("id") != track_id:
        return None
    lines = []
    for entry in data.get("lines") or []:
        if isinstance(entry, (list, tuple)) and len(entry) == 2:
            start, text = entry
            lines.append([float(start) if isinstance(start, (int, float)) else None, str(text or "")])
    return lines


def current_position(np: Optional[dict], now: Optional[float] = None) -> float:
    """Position aus der letzten Meldung, bei laufendem Titel weitergezählt."""
    if not np:
        return 0.0
    pos = float(np.get("position") or 0)
    if not np.get("paused"):
        now = time.time() if now is None else now
        pos += max(0.0, now - float(np.get("updated") or now))
    duration = float(np.get("duration") or 0)
    return min(pos, duration) if duration > 0 else pos


def is_synced(lines: Sequence[Sequence[Any]]) -> bool:
    return bool(lines) and all(line[0] is not None for line in lines)


def lyric_index(lines: Sequence[Sequence[Any]], position: float) -> int:
    """Index der aktuellen Zeile, -1 vor der ersten oder ohne Zeitangaben."""
    if not is_synced(lines):
        return -1
    index = -1
    for i, line in enumerate(lines):
        if line[0] <= position + LEAD:
            index = i
        else:
            break
    return index


def format_time(seconds: float) -> str:
    seconds = max(0, int(seconds or 0))
    return f"{seconds // 60}:{seconds % 60:02d}"


MPRIS_NAME = re.compile(r'"(org\.mpris\.MediaPlayer2\.mpv[^"]*)"')


def mpris_names(list_names_output: str) -> List[str]:
    return MPRIS_NAME.findall(list_names_output)


class Mpris:
    """MPRIS-Befehle an den mpv der App - per PID gesucht, damit nicht ein
    anderer mpv (Video o.ä.) pausiert wird. Läuft im Hintergrund, damit das
    Fenster nicht hängt, falls D-Bus mal trödelt."""

    def __init__(self) -> None:
        self.dbus_send = shutil.which("dbus-send")
        self._names: dict = {}  # mpv-PID -> Busname
        self._lock = threading.Lock()

    @property
    def available(self) -> bool:
        return self.dbus_send is not None

    def _run(self, *args: str) -> str:
        assert self.dbus_send
        result = subprocess.run(
            [self.dbus_send, "--session", *args],
            capture_output=True, text=True, timeout=3, check=False,
        )
        return result.stdout

    def _find(self, pid: int) -> Optional[str]:
        name = self._names.get(pid)
        if name:
            return name
        out = self._run("--print-reply", "--dest=org.freedesktop.DBus", "/",
                        "org.freedesktop.DBus.ListNames")
        for name in mpris_names(out):
            reply = self._run("--print-reply", "--dest=org.freedesktop.DBus", "/",
                              "org.freedesktop.DBus.GetConnectionUnixProcessID",
                              f"string:{name}")
            match = re.search(r"uint32\s+(\d+)", reply)
            if match and int(match.group(1)) == pid:
                self._names = {pid: name}
                return name
        return None

    def call(self, pid: Any, method: str, *args: str) -> None:
        try:
            pid = int(pid)
        except (TypeError, ValueError):
            return
        if not self.available or pid <= 0:
            return

        def work() -> None:
            with self._lock:  # Reihenfolge behalten (Seek nach Seek ...)
                try:
                    name = self._find(pid)
                    if name:
                        self._run("--type=method_call", f"--dest={name}",
                                  "/org/mpris/MediaPlayer2",
                                  f"org.mpris.MediaPlayer2.Player.{method}", *args)
                except (OSError, subprocess.SubprocessError):
                    self._names = {}

        threading.Thread(target=work, daemon=True).start()


def find_desktop_file(name: str = NAME) -> Optional[Path]:
    dirs = [os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local/share")]
    dirs += (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")
    for d in dirs:
        path = Path(d) / "applications" / f"{name}.desktop"
        if d and path.is_file():
            return path
    return None


def launch_player() -> bool:
    """Den Terminal-Player über seinen Startmenü-Eintrag starten."""
    desktop = find_desktop_file()
    commands = []
    if desktop:
        commands += [["kioclient", "exec", str(desktop)], ["gio", "launch", str(desktop)]]
    commands.append(["gtk-launch", NAME])
    for cmd in commands:
        if shutil.which(cmd[0]):
            try:
                subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 start_new_session=True)
                return True
            except OSError:
                continue
    return False


# --- Fenster ---------------------------------------------------------------


def _missing_qt(error: Exception) -> int:
    text = t("Für das Songtext-Fenster wird PySide6 gebraucht "
             "(Debian/Ubuntu: sudo apt install python3-pyside6.qtwidgets).")
    print(f"{text}\n({error})", file=sys.stderr)
    try:  # aus dem Startmenü gestartet sähe man die Meldung sonst nicht
        import tkinter
        from tkinter import messagebox

        root = tkinter.Tk()
        root.withdraw()
        messagebox.showerror("Jellyfin Client Lite", text)
        root.destroy()
    except Exception:  # noqa: BLE001 - nur Zusatz zur Meldung im Terminal
        pass
    return 1


def main(argv: Optional[List[str]] = None) -> int:
    try:
        from PySide6.QtCore import QEasingCurve, QPropertyAnimation, QSettings, Qt, QTimer, Signal
        from PySide6.QtGui import QColor, QIcon, QKeySequence, QPalette, QPixmap, QShortcut
        from PySide6.QtWidgets import (
            QApplication, QFrame, QHBoxLayout, QLabel, QMenu, QPushButton, QScrollArea,
            QSizePolicy, QSlider, QStackedWidget, QStyle, QStyleOptionSlider, QToolButton,
            QVBoxLayout, QWidget,
        )
    except ImportError as error:
        return _missing_qt(error)

    def rgba(color: QColor, alpha: float) -> str:
        return f"rgba({color.red()}, {color.green()}, {color.blue()}, {alpha})"

    def theme_icon(name: str, fallback: QStyle.StandardPixmap) -> QIcon:
        return QIcon.fromTheme(name, QApplication.style().standardIcon(fallback))

    class ClickLabel(QLabel):
        clicked = Signal()

        def mouseReleaseEvent(self, event):  # noqa: N802 - Qt-Name
            if event.button() == Qt.MouseButton.LeftButton:
                self.clicked.emit()
            super().mouseReleaseEvent(event)

    class SeekSlider(QSlider):
        """Klick auf den Balken springt dorthin (nicht nur seitenweise)."""

        def mousePressEvent(self, event):  # noqa: N802
            if event.button() == Qt.MouseButton.LeftButton and self.isEnabled():
                opt = QStyleOptionSlider()
                self.initStyleOption(opt)
                style = self.style()
                handle = style.subControlRect(QStyle.ComplexControl.CC_Slider, opt,
                                              QStyle.SubControl.SC_SliderHandle, self)
                if not handle.contains(event.position().toPoint()):
                    groove = style.subControlRect(QStyle.ComplexControl.CC_Slider, opt,
                                                  QStyle.SubControl.SC_SliderGroove, self)
                    x = int(event.position().x() - groove.x() - handle.width() / 2)
                    span = max(1, groove.width() - handle.width())
                    self.setValue(QStyle.sliderValueFromPosition(
                        self.minimum(), self.maximum(), x, span))
            # Griff liegt jetzt unter der Maus - also gleich weiterziehen
            super().mousePressEvent(event)

    class LyricsView(QScrollArea):
        """Ganzer Songtext, aktuelle Zeile mittig und hervorgehoben."""

        seek = Signal(float)

        def __init__(self) -> None:
            super().__init__()
            self.setWidgetResizable(True)
            self.setFrameShape(QFrame.Shape.NoFrame)
            self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.content = QWidget()
            self.content.setAutoFillBackground(False)
            self.layout_ = QVBoxLayout(self.content)
            self.layout_.setSpacing(6)
            self.setWidget(self.content)
            self.viewport().setAutoFillBackground(False)
            self.labels: List[ClickLabel] = []
            self.lines: List[list] = []
            self.synced = False
            self.can_seek = False
            self.index = -1
            self.user_scrolled = 0.0
            self.anim = QPropertyAnimation(self.verticalScrollBar(), b"value", self)
            self.anim.setDuration(450)
            self.anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        def set_lines(self, lines: List[list]) -> None:
            for label in self.labels:
                label.deleteLater()
            self.labels = []
            self.lines = lines
            self.synced = is_synced(lines)
            self.index = -1
            for i, (start, text) in enumerate(lines):
                label = ClickLabel(text or "♪")
                label.setTextFormat(Qt.TextFormat.PlainText)
                label.setWordWrap(True)
                label.setAlignment(Qt.AlignmentFlag.AlignCenter)
                label.clicked.connect(lambda s=start: self._clicked(s))
                self.layout_.addWidget(label)
                self.labels.append(label)
            self._update_padding()
            self._restyle()
            self.verticalScrollBar().setValue(0)

        def set_can_seek(self, value: bool) -> None:
            self.can_seek = value
            cursor = (Qt.CursorShape.PointingHandCursor if value and self.synced
                      else Qt.CursorShape.ArrowCursor)
            for label in self.labels:
                label.setCursor(cursor)

        def _clicked(self, start: Optional[float]) -> None:
            if self.synced and self.can_seek and start is not None:
                self.user_scrolled = 0.0
                self.seek.emit(start)

        def set_index(self, index: int) -> None:
            if index == self.index:
                return
            old = self.index
            self.index = index
            self._restyle(old, index)
            QTimer.singleShot(0, self.follow)

        def _restyle(self, *only: int) -> None:
            pal = self.palette()
            text = pal.color(QPalette.ColorRole.WindowText)
            highlight = pal.color(QPalette.ColorRole.Highlight)
            targets = [i for i in only if 0 <= i < len(self.labels)] if only else range(len(self.labels))
            for i in targets:
                label = self.labels[i]
                current = i == self.index
                color = highlight if current else text
                alpha = 1 if current or not self.synced else 0.55
                label.setStyleSheet(f"color: {rgba(color, alpha)};"
                                    + (" font-weight: bold;" if current else ""))

        def follow(self, animate: bool = True) -> None:
            if not self.synced or not (0 <= self.index < len(self.labels)):
                return
            if time.monotonic() - self.user_scrolled < FOLLOW_PAUSE:
                return
            label = self.labels[self.index]
            target = label.y() + label.height() // 2 - self.viewport().height() // 2
            bar = self.verticalScrollBar()
            target = max(bar.minimum(), min(bar.maximum(), target))
            self.anim.stop()
            if animate and self.isVisible():
                self.anim.setStartValue(bar.value())
                self.anim.setEndValue(target)
                self.anim.start()
            else:
                bar.setValue(target)

        def _update_padding(self) -> None:
            pad = max(0, self.viewport().height() // 2 - 12) if self.synced else 8
            self.layout_.setContentsMargins(8, pad, 8, pad)

        def resizeEvent(self, event):  # noqa: N802
            super().resizeEvent(event)
            self._update_padding()
            QTimer.singleShot(0, lambda: self.follow(animate=False))

        def wheelEvent(self, event):  # noqa: N802
            self.anim.stop()
            self.user_scrolled = time.monotonic()
            super().wheelEvent(event)

        def changeEvent(self, event):  # noqa: N802
            super().changeEvent(event)
            if event.type() == event.Type.PaletteChange:
                self._restyle()

    class Window(QWidget):
        def __init__(self) -> None:
            super().__init__()
            self.state_path = default_path()
            self.lyrics_path = self.state_path.parent / LYRICS_FILENAME
            self.mpris = Mpris()
            self.np: Optional[dict] = None
            self.last_raw: Optional[str] = None
            self.lyrics_id = ""
            self.lines: List[list] = []
            self.cover_path = ""
            self.position = 0.0
            self.settings = QSettings(NAME, "lyrics-window")

            self.setWindowTitle("Jellyfin Client Lite")
            self.setWindowIcon(QIcon.fromTheme(NAME, QIcon.fromTheme("media-playback-start")))
            self.setMinimumSize(320, 300)

            self.stack = QStackedWidget()
            outer = QVBoxLayout(self)
            outer.setContentsMargins(0, 0, 0, 0)
            outer.addWidget(self.stack)
            self.stack.addWidget(self._build_idle())
            self.stack.addWidget(self._build_player())

            self._shortcut(Qt.Key.Key_Space, self.play_pause)
            self._shortcut(Qt.Key.Key_K, self.play_pause)
            self._shortcut(Qt.Key.Key_Left, lambda: self.seek_to(self.position - 5))
            self._shortcut(Qt.Key.Key_Right, lambda: self.seek_to(self.position + 5))
            self._shortcut(Qt.Key.Key_N, self.next)
            self._shortcut(Qt.Key.Key_P, self.previous)
            QShortcut(QKeySequence(QKeySequence.StandardKey.Quit), self, self.close)
            QShortcut(QKeySequence("Ctrl+W"), self, self.close)

            geometry = self.settings.value("geometry")
            if geometry:
                self.restoreGeometry(geometry)
            else:
                self.resize(430, 560)
            if self.settings.value("onTop", False, type=bool):
                self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)

            self.poll_timer = QTimer(self, interval=POLL_MS, timeout=self.poll)
            self.poll_timer.start()
            self.tick_timer = QTimer(self, interval=TICK_MS, timeout=self.tick)
            self.poll()

        # Aufbau

        def _shortcut(self, key: Qt.Key, slot) -> None:
            QShortcut(QKeySequence(key), self, slot)

        def _build_idle(self) -> QWidget:
            page = QWidget()
            layout = QVBoxLayout(page)
            layout.addStretch(1)
            icon = QLabel()
            icon.setPixmap(self.windowIcon().pixmap(64, 64))
            icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(icon)
            text = QLabel(t("jellyfin-client-lite läuft gerade nicht"))
            text.setAlignment(Qt.AlignmentFlag.AlignCenter)
            text.setWordWrap(True)
            font = text.font()
            font.setPointSizeF(font.pointSizeF() * 1.2)
            text.setFont(font)
            layout.addWidget(text)
            self.start_button = QPushButton(t("Player starten"))
            self.start_button.setIcon(QIcon.fromTheme("media-playback-start"))
            self.start_button.clicked.connect(self._start_player)
            self.start_button.setVisible(find_desktop_file() is not None)
            row = QHBoxLayout()
            row.addStretch(1)
            row.addWidget(self.start_button)
            row.addStretch(1)
            layout.addSpacing(8)
            layout.addLayout(row)
            layout.addStretch(1)
            return page

        def _start_player(self) -> None:
            if launch_player():
                self.start_button.setEnabled(False)
                self.start_button.setText(t("Startet ..."))
                QTimer.singleShot(8000, self._reset_start_button)

        def _reset_start_button(self) -> None:
            self.start_button.setEnabled(True)
            self.start_button.setText(t("Player starten"))

        def _build_player(self) -> QWidget:
            page = QWidget()
            layout = QVBoxLayout(page)
            layout.setContentsMargins(12, 12, 12, 12)
            layout.setSpacing(10)

            self.lyrics_view = LyricsView()
            self.lyrics_view.seek.connect(self.seek_to)
            layout.addWidget(self.lyrics_view, 1)

            self.no_lyrics = QLabel()
            self.no_lyrics.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.no_lyrics.setWordWrap(True)
            self.no_lyrics.setEnabled(False)  # grau wie im Widget
            self.no_lyrics.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
            layout.addWidget(self.no_lyrics, 1)

            line = QFrame()
            line.setFrameShape(QFrame.Shape.HLine)
            line.setFrameShadow(QFrame.Shadow.Sunken)
            layout.addWidget(line)

            info = QHBoxLayout()
            info.setSpacing(12)
            unit = self.fontMetrics().height()
            self.cover_size = unit * 5
            self.cover = QLabel()
            self.cover.setFixedSize(self.cover_size, self.cover_size)
            self.cover.setAlignment(Qt.AlignmentFlag.AlignCenter)
            info.addWidget(self.cover)

            texts = QVBoxLayout()
            texts.setSpacing(2)
            texts.addStretch(1)
            self.title = QLabel()
            font = self.title.font()
            font.setPointSizeF(font.pointSizeF() * 1.3)
            self.title.setFont(font)
            self.artist = QLabel()
            self.album = QLabel()
            self.album.setEnabled(False)
            for label in (self.title, self.artist, self.album):
                label.setTextFormat(Qt.TextFormat.PlainText)
                label.setWordWrap(True)
                label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                texts.addWidget(label)
            texts.addStretch(1)
            info.addLayout(texts, 1)
            layout.addLayout(info)

            seek_row = QHBoxLayout()
            self.time_now = QLabel("0:00")
            self.time_total = QLabel("0:00")
            self.slider = SeekSlider(Qt.Orientation.Horizontal)
            self.slider.setRange(0, 1000)
            self.slider.sliderReleased.connect(
                lambda: self.seek_to(self.slider.value() / 1000))
            self.slider.sliderMoved.connect(
                lambda v: self.time_now.setText(format_time(v / 1000)))
            seek_row.addWidget(self.time_now)
            seek_row.addWidget(self.slider, 1)
            seek_row.addWidget(self.time_total)
            layout.addLayout(seek_row)

            buttons = QHBoxLayout()
            buttons.setSpacing(12)
            buttons.addStretch(1)
            sp = QStyle.StandardPixmap
            self.prev_button = self._button(
                theme_icon("media-skip-backward", sp.SP_MediaSkipBackward),
                t("Zurück"), self.previous, 22)
            self.play_button = self._button(QIcon(), t("Pause"), self.play_pause, 32)
            self.next_button = self._button(
                theme_icon("media-skip-forward", sp.SP_MediaSkipForward),
                t("Weiter"), self.next, 22)
            for b in (self.prev_button, self.play_button, self.next_button):
                buttons.addWidget(b)
            buttons.addStretch(1)
            layout.addLayout(buttons)
            return page

        def _button(self, icon: QIcon, text: str, slot, size: int) -> QToolButton:
            button = QToolButton()
            button.setIcon(icon)
            button.setIconSize(button.iconSize().scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio))
            button.setToolTip(text)
            button.setAutoRaise(True)
            button.clicked.connect(slot)
            return button

        # Daten

        def poll(self) -> None:
            raw = read_text(self.state_path, MAX_STATE_BYTES)
            if raw == self.last_raw and (self.np is None or pid_alive(self.np.get("pid"))):
                return
            try:
                np = parse_state(raw)
            except ValueError:
                return  # gerade halb geschrieben - beim nächsten Mal wieder
            self.last_raw = raw
            self.set_state(np)

        def set_state(self, np: Optional[dict]) -> None:
            self.np = np
            self.stack.setCurrentIndex(1 if np else 0)
            if not np:
                self.tick_timer.stop()
                self.setWindowTitle("Jellyfin Client Lite")
                self.lines, self.lyrics_id = [], ""
                return
            if np.get("lyrics") and np.get("lyrics") != self.lyrics_id:
                lines = parse_lyrics(read_text(self.lyrics_path, MAX_LYRICS_BYTES), np["lyrics"])
                if lines is not None:
                    self.lines, self.lyrics_id = lines, np["lyrics"]
                    self.lyrics_view.set_lines(lines)
            elif not np.get("lyrics") and self.lyrics_id:
                self.lines, self.lyrics_id = [], ""
                self.lyrics_view.set_lines([])

            title = np.get("title") or ""
            artist = np.get("artist") or ""
            self.title.setText(title)
            self.artist.setText(artist)
            self.artist.setVisible(bool(artist))
            self.album.setText(np.get("album") or "")
            self.album.setVisible(bool(np.get("album")))
            self.setWindowTitle(f"{title} – {artist}" if artist else title or "Jellyfin Client Lite")
            self._update_cover(np.get("cover") or "")

            has_lyrics = self.has_lyrics
            self.lyrics_view.setVisible(has_lyrics)
            self.no_lyrics.setVisible(not has_lyrics)
            self.no_lyrics.setText(t("Kein Songtext vorhanden.") if np.get("lyrics") == np.get("id")
                                   else t("Lade Songtext ..."))

            can = self.can_control
            for w in (self.prev_button, self.play_button, self.next_button):
                w.setEnabled(can)
            self.lyrics_view.set_can_seek(can)
            self.slider.setEnabled(can and self.duration > 0)
            paused = bool(np.get("paused"))
            sp = QStyle.StandardPixmap
            self.play_button.setIcon(
                theme_icon("media-playback-start", sp.SP_MediaPlay) if paused
                else theme_icon("media-playback-pause", sp.SP_MediaPause))
            self.play_button.setToolTip(t("Abspielen") if paused else t("Pause"))
            self.time_total.setText(format_time(self.duration))
            self.slider.setMaximum(max(1000, int(self.duration * 1000)))
            if paused:
                self.tick_timer.stop()
            elif not self.tick_timer.isActive():
                self.tick_timer.start()
            self.tick()

        def _update_cover(self, path: str) -> None:
            if path == self.cover_path:
                return
            self.cover_path = path
            pixmap = QPixmap(path) if path else QPixmap()
            if pixmap.isNull():
                icon = QIcon.fromTheme("media-album-cover", self.windowIcon())
                self.cover.setPixmap(icon.pixmap(self.cover_size // 2, self.cover_size // 2))
                return
            ratio = self.devicePixelRatioF()
            side = int(self.cover_size * ratio)
            pixmap = pixmap.scaled(side, side, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                   Qt.TransformationMode.SmoothTransformation)
            x = (pixmap.width() - side) // 2
            y = (pixmap.height() - side) // 2
            pixmap = pixmap.copy(x, y, side, side)
            pixmap.setDevicePixelRatio(ratio)
            self.cover.setPixmap(pixmap)

        @property
        def duration(self) -> float:
            return float(self.np.get("duration") or 0) if self.np else 0.0

        @property
        def has_lyrics(self) -> bool:
            return bool(self.np) and self.lyrics_id == self.np.get("id") and bool(self.lines)

        @property
        def can_control(self) -> bool:
            return bool(self.np) and bool(self.np.get("mpv_pid")) and self.mpris.available

        def tick(self) -> None:
            self.position = current_position(self.np)
            if not self.slider.isSliderDown():
                self.slider.setValue(int(self.position * 1000))
                self.time_now.setText(format_time(self.position))
            if self.has_lyrics:
                self.lyrics_view.set_index(lyric_index(self.lines, self.position))

        # Steuern

        def _remember(self, **changes: Any) -> None:
            """Sofort anzeigen, die App meldet es spätestens in 1 s."""
            if self.np:
                self.np = dict(self.np, position=self.position, updated=time.time(), **changes)
                self.set_state(self.np)

        def play_pause(self) -> None:
            if not self.can_control:
                return
            self.mpris.call(self.np["mpv_pid"], "PlayPause")
            self._remember(paused=not self.np.get("paused"))

        def next(self) -> None:
            if self.can_control:
                self.mpris.call(self.np["mpv_pid"], "Next")

        def previous(self) -> None:
            if self.can_control:
                self.mpris.call(self.np["mpv_pid"], "Previous")

        def seek_to(self, seconds: float) -> None:
            if not self.can_control:
                return
            seconds = max(0.0, min(seconds, max(0.0, self.duration - 1)))
            offset = round((seconds - current_position(self.np)) * 1_000_000)
            self.mpris.call(self.np["mpv_pid"], "Seek", f"int64:{offset}")
            self.position = seconds
            self._remember()
            self.lyrics_view.user_scrolled = 0.0

        # Fenster

        def contextMenuEvent(self, event):  # noqa: N802
            menu = QMenu(self)
            on_top = menu.addAction(t("Immer im Vordergrund"))
            on_top.setCheckable(True)
            on_top.setChecked(bool(self.windowFlags() & Qt.WindowType.WindowStaysOnTopHint))
            on_top.toggled.connect(self._set_on_top)
            menu.addSeparator()
            menu.addAction(QIcon.fromTheme("application-exit"), t("Beenden"), self.close)
            menu.exec(event.globalPos())

        def _set_on_top(self, value: bool) -> None:
            self.settings.setValue("onTop", value)
            self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, value)
            self.show()  # Qt versteckt das Fenster beim Ändern der Flags

        def closeEvent(self, event):  # noqa: N802
            self.settings.setValue("geometry", self.saveGeometry())
            super().closeEvent(event)

    app = QApplication(sys.argv if argv is None else [sys.argv[0], *argv])
    app.setApplicationName(NAME)
    app.setApplicationDisplayName("Jellyfin Client Lite")
    app.setDesktopFileName(f"{NAME}-lyrics")
    window = Window()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
