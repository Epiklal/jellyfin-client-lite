"""Laufenden Titel für Panel-Widgets bereitstellen.

Schreibt in $XDG_RUNTIME_DIR/jellyfin-client-lite/ (das KDE-Plasma-Widget
aus plasmoid/ liest von dort):

- now-playing.json: Titel, Interpret, Album, aktuelle Songtextzeile,
  Position/Dauer, Pause, PID der App und von mpv. Ändert sich während der
  Wiedergabe einmal pro Sekunde (wegen der Position); "updated" sagt, wann -
  so kann das Widget die Position bis zur nächsten Meldung weiterzählen.
- lyrics.json: der ganze Songtext des Titels (einmal pro Titel).
- cover-<id>.jpg: das Cover (einmal pro Album).

Die App-PID steht drin, damit das Widget nach einem Absturz erkennt, dass
die Dateien veraltet sind. Geschrieben wird atomar (erst .tmp, dann
umbenennen), damit das Widget nie eine halbe Datei liest.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path
from typing import List, Optional, Tuple

from . import CACHE_DIR, NAME

FILENAME = "now-playing.json"
LYRICS_FILENAME = "lyrics.json"
COVER_SIZE = 256  # Pixel - fürs Popup des Widgets, nicht für die Leiste


def default_path() -> Path:
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    base = Path(runtime) / NAME if runtime else CACHE_DIR
    return base / FILENAME


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


class NowPlayingFile:
    def __init__(self, path: Optional[Path] = None):
        self.path = Path(path) if path else default_path()
        self.dir = self.path.parent
        self.lyrics_path = self.dir / LYRICS_FILENAME
        self._last: Optional[tuple] = None
        self.lyrics_for = ""  # Titel-ID, deren Songtext in lyrics.json steht
        self.cover_for = ""  # Cover-ID, deren Bild gerade daliegt
        self.cover_path: Optional[Path] = None

    def update(
        self,
        title: str,
        artist: str,
        line: Optional[str],
        paused: bool,
        *,
        track_id: str = "",
        album: str = "",
        index: int = -1,
        position: float = 0.0,
        duration: float = 0.0,
        mpv_pid: Optional[int] = None,
    ) -> None:
        """line: aktuelle Songtextzeile, "" zwischen zwei Zeilen bzw. vor der
        ersten, None wenn es keinen zeitgenauen Songtext gibt."""
        cover = str(self.cover_path) if self.cover_path else ""
        lyrics = self.lyrics_for if self.lyrics_for == track_id else ""
        # Position auf die Sekunde: sonst würde bei jeder Abfrage geschrieben
        state = (title, artist, line, paused, track_id, album, index,
                 int(position), round(duration), mpv_pid, cover, lyrics)
        if state == self._last:
            return
        data = {
            "pid": os.getpid(),
            "mpv_pid": mpv_pid,
            "id": track_id,
            "title": title,
            "artist": artist,
            "album": album,
            "line": line,
            "index": index,
            "synced": line is not None,
            "paused": paused,
            "position": round(position, 2),
            "duration": round(duration, 2),
            "cover": cover,
            "lyrics": lyrics,
            "updated": round(time.time(), 3),
        }
        try:
            _write_atomic(self.path, json.dumps(data, ensure_ascii=False).encode("utf-8"))
        except OSError:
            return  # Panel-Anzeige ist nur Beiwerk - nie die Wiedergabe stören
        self._last = state

    def set_lyrics(self, track_id: str, lines: List[Tuple[Optional[float], str]]) -> None:
        data = {"id": track_id, "lines": [[start, text] for start, text in lines]}
        try:
            _write_atomic(self.lyrics_path, json.dumps(data, ensure_ascii=False).encode("utf-8"))
        except OSError:
            return
        self.lyrics_for = track_id

    def set_cover(self, cover_id: str, data: Optional[bytes]) -> None:
        """data None = Titel hat kein Cover."""
        self.cover_for = cover_id
        self._remove_covers()
        if not data:
            return
        # Eigener Name je Cover: Qt hält Bilder unter demselben Namen im Cache
        safe = re.sub(r"[^A-Za-z0-9_-]", "", cover_id)[:64] or "x"
        path = self.dir / f"cover-{safe}.jpg"
        try:
            _write_atomic(path, data)
        except OSError:
            return
        self.cover_path = path

    def _remove_covers(self) -> None:
        self.cover_path = None
        try:
            for old in self.dir.glob("cover-*.jpg"):
                old.unlink()
        except OSError:
            pass

    def clear(self) -> None:
        self._last = None
        self.lyrics_for = ""
        self.cover_for = ""
        self._remove_covers()
        for path in (self.path, self.lyrics_path):
            try:
                path.unlink()
            except OSError:
                pass


def supported() -> bool:
    """Nur unter Linux gibt es (bisher) ein Widget, das die Datei liest."""
    return sys.platform.startswith("linux")
