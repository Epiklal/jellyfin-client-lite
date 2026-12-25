"""Titel als Originaldateien herunterladen: Ordner/Interpret/Album/05 Titel.flac.

Ein einzelner Hintergrund-Thread lädt einen Titel nach dem anderen, damit neben
der Wiedergabe genug Bandbreite bleibt und der Server nicht unter Last gerät.
Die App fragt den Stand ab (status, take_result), der Thread ruft sie nie auf.
"""

from __future__ import annotations

import errno
import os
import re
import shutil
import sys
import threading
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple

import requests

from .client import JellyfinClient, Track

# So viele Titel dürfen hintereinander scheitern, bevor der Rest entfällt
MAX_FAILURES = 5
PART_SUFFIX = ".part"  # halb geladene Datei, wird erst am Ende umbenannt
# Betrifft nur diesen einen Titel (Pfad zu lang - unter Windows 260 Zeichen -,
# Ordner gesperrt ...). Alles andere, z.B. eine volle Platte, trifft auch den Rest.
_ONE_FILE_ERRORS = {
    errno.ENAMETOOLONG, errno.ENOENT, errno.ENOTDIR, errno.EISDIR, errno.EEXIST,
    errno.EINVAL, errno.EACCES, errno.EPERM,
}
_FORBIDDEN = re.compile(r'[\x00-\x1f\x7f<>:"/\\|?*]')  # in Windows-Dateinamen nicht erlaubt
_RESERVED = re.compile(r"(con|prn|aux|nul|com\d|lpt\d)(\..*)?$", re.IGNORECASE)
MAX_NAME_BYTES = 180  # die meisten Dateisysteme erlauben 255, Nummer und Endung kommen dazu


def default_dir() -> Path:
    """Unterordner "Jellyfin" im Musikordner des Benutzers."""
    music = Path.home() / "Music"
    if sys.platform.startswith("linux"):
        config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
        try:
            text = (config / "user-dirs.dirs").read_text(encoding="utf-8")
        except (OSError, ValueError):
            text = ""
        match = re.search(r'^XDG_MUSIC_DIR="(.+)"', text, re.MULTILINE)
        if match:
            path = Path(match.group(1).replace("$HOME", str(Path.home())))
            # Zeigt der Eintrag aufs Home-Verzeichnis selbst, ist er abgeschaltet
            if path.is_absolute() and path != Path.home():
                music = path
    return music / "Jellyfin"


def target_dir(configured: object) -> Path:
    if isinstance(configured, str) and configured.strip():
        return Path(configured.strip()).expanduser().absolute()
    return default_dir()


def safe_name(text: str) -> str:
    """Macht aus einem Tag einen Datei-/Ordnernamen, der überall erlaubt ist und
    nicht aus dem Zielordner herausführt (.. oder /)."""
    name = _FORBIDDEN.sub("_", text).strip(" .")
    name = name.encode("utf-8")[:MAX_NAME_BYTES].decode("utf-8", "ignore").strip(" .")
    if _RESERVED.match(name):
        name = f"_{name}"
    return name or "_"


def multi_disc_albums(tracks: Iterable[Track]) -> Set[Tuple[str, str]]:
    """Alben mit mehreren CDs: dort gehört die CD-Nummer in den Dateinamen."""
    return {(t.album_id, t.album) for t in tracks if t.track_no >= 2000}


def relative_path(track: Track, extension: str, multi_disc: bool = False) -> Path:
    disc, number = divmod(track.track_no, 1000)
    prefix = f"{number:02d} " if number else ""
    if prefix and multi_disc:
        prefix = f"{disc or 1}-{prefix}"
    folder = Path(safe_name(track.artist))
    if track.album:
        folder /= safe_name(track.album)
    return folder / f"{prefix}{safe_name(track.title)}.{extension}"


def find_target(path: Path, size: int) -> Tuple[Path, bool]:
    """(Zielpfad, schon vorhanden). Liegt dort eine andere Datei gleichen
    Namens, wird sie nicht überschrieben, sondern "Titel (2).flac" genommen."""
    candidate, n = path, 1
    while True:
        try:
            existing = candidate.stat().st_size
        except (FileNotFoundError, NotADirectoryError):
            return candidate, False
        if not size or existing == size:
            return candidate, True
        n += 1
        candidate = path.with_name(f"{path.stem} ({n}){path.suffix}")


def free_space(folder: Path) -> int:
    """Freier Platz dort, wo `folder` liegt (oder angelegt würde)."""
    while not folder.exists() and folder != folder.parent:
        folder = folder.parent
    return shutil.disk_usage(folder).free


def fmt_size(size: float) -> str:
    if size >= 1e9:
        return f"{size / 1e9:.1f} GB"
    return f"{size / 1e6:.0f} MB"


@dataclass
class Item:
    track: Track
    path: Path
    size: int  # 0 = unbekannt


@dataclass
class Plan:
    folder: Path
    items: List[Item] = field(default_factory=list)
    present: int = 0  # liegen schon im Ordner
    missing: int = 0  # kennt der Server nicht (mehr)
    free: int = 0

    @property
    def size(self) -> int:
        return sum(item.size for item in self.items)


def make_plan(
    client: JellyfinClient, tracks: List[Track], library: List[Track], folder: Path
) -> Plan:
    """Fragt Größe und Dateityp ab und sortiert aus, was schon da ist."""
    files: Dict[str, Tuple[int, str]] = client.fetch_files([track.id for track in tracks])
    multi = multi_disc_albums(library)
    plan = Plan(folder, free=free_space(folder))
    for track in tracks:
        if track.id not in files:
            plan.missing += 1
            continue
        size, extension = files[track.id]
        path = folder / relative_path(track, extension, (track.album_id, track.album) in multi)
        if find_target(path, size)[1]:
            plan.present += 1
        else:
            plan.items.append(Item(track, path, size))
    return plan


@dataclass
class Status:
    done: int  # fertige Titel (auch gescheiterte)
    total: int
    percent: int


@dataclass
class Result:
    saved: int = 0
    failed: int = 0
    cancelled: bool = False
    error: Optional[Exception] = None  # letzter Fehler
    aborted: bool = False  # wegen `error` vorzeitig beendet
    folder: Optional[Path] = None


class Downloader:
    def __init__(self, client: JellyfinClient) -> None:
        self._client = client
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._queue: deque = deque()
        self._ids: Set[str] = set()  # eingereiht oder gerade dran
        self._total = self._done = 0
        self._bytes_total = self._bytes_done = 0
        self._result = Result()
        self._finished: Optional[Result] = None

    def add(self, plan: Plan) -> Optional[int]:
        """Reiht die Titel ein und liefert, wie viele neu dazukamen. None, solange
        ein Abbruch noch nicht durch ist."""
        with self._lock:
            if self._thread is not None and self._stop.is_set():
                return None
            new = [item for item in plan.items if item.track.id not in self._ids]
            if not new:
                return 0
            if self._thread is None:
                self._stop = threading.Event()
                self._result = Result()
                self._total = self._done = self._bytes_total = self._bytes_done = 0
                self._thread = threading.Thread(target=self._run, args=(self._stop,), daemon=True)
                start = self._thread
            else:
                start = None
            self._result.folder = plan.folder
            self._queue.extend(new)
            self._ids.update(item.track.id for item in new)
            self._total += len(new)
            self._bytes_total += sum(item.size for item in new)
        if start:
            start.start()
        return len(new)

    def not_queued(self, items: List[Item]) -> List[Item]:
        """Was davon nicht schon eingereiht ist."""
        with self._lock:
            return [item for item in items if item.track.id not in self._ids]

    @property
    def status(self) -> Optional[Status]:
        """Stand des laufenden Downloads, None wenn keiner läuft."""
        with self._lock:
            if self._thread is None:
                return None
            if self._bytes_total:
                percent = min(100, self._bytes_done * 100 // self._bytes_total)
            else:
                percent = self._done * 100 // max(1, self._total)
            return Status(self._done, self._total, percent)

    @property
    def pending_bytes(self) -> int:
        with self._lock:
            return max(0, self._bytes_total - self._bytes_done) if self._thread else 0

    def take_result(self) -> Optional[Result]:
        """Ergebnis eines gerade beendeten Downloads, genau einmal."""
        with self._lock:
            result, self._finished = self._finished, None
            return result

    def cancel(self) -> None:
        with self._lock:
            if self._thread is not None:
                self._result.cancelled = True
                self._stop.set()

    def close(self) -> None:
        """Beim Beenden: abbrechen und kurz warten, bis die halbe Datei weg ist."""
        thread = self._thread
        self.cancel()
        if thread is not None:
            thread.join(timeout=2)

    def _run(self, stop: threading.Event) -> None:
        failures = 0
        while True:
            with self._lock:
                if stop.is_set() or not self._queue:
                    self._queue.clear()
                    self._ids.clear()
                    self._thread = None
                    self._finished = self._result
                    return
                item = self._queue.popleft()
                before = self._bytes_done
            error: Optional[Exception] = None
            fatal = False
            saved = False
            try:
                saved = self._download(item, stop)
                failures = 0
            except requests.RequestException as exc:  # vor OSError: ist davon abgeleitet
                error = exc
                failures += 1
                code = exc.response.status_code if exc.response is not None else None
                fatal = code in (401, 403) or failures >= MAX_FAILURES
            except Exception as exc:  # Platte voll, keine Schreibrechte ...
                error = exc
                fatal = getattr(exc, "errno", None) not in _ONE_FILE_ERRORS
            with self._lock:
                self._ids.discard(item.track.id)
                self._bytes_done = before + item.size
                if stop.is_set():
                    if saved:
                        self._result.saved += 1
                    continue
                self._done += 1
                if error is None:
                    self._result.saved += 1
                    continue
                self._result.failed += 1
                self._result.error = error
                if fatal:
                    self._result.aborted = True
                    stop.set()

    def _download(self, item: Item, stop: threading.Event) -> bool:
        path, present = find_target(item.path, item.size)
        if present:
            return True
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_name(path.name + PART_SUFFIX)
        try:
            with open(part, "wb") as file:
                for chunk in self._client.download(item.track.id):
                    if stop.is_set():
                        return False
                    file.write(chunk)
                    with self._lock:
                        self._bytes_done += len(chunk)
            # Die Datei kann größer oder kleiner sein, als der Server beim letzten
            # Einlesen notiert hat - dann ist sie vielleicht doch schon da
            path, present = find_target(item.path, part.stat().st_size)
            if not present:
                os.replace(part, path)
            return True
        finally:
            part.unlink(missing_ok=True)
