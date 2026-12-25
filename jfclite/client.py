"""Sehr schlanker Jellyfin-Client: nur das Nötigste, um alle Audio-Titel
zu laden und Stream-URLs zu bauen. Keine unnötigen Requests, kein Polling."""

from __future__ import annotations

import json
import os
import random
import re
import socket
import time
import uuid
from dataclasses import astuple, dataclass
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple

import requests

from . import CACHE_DIR, NAME, __version__
from .i18n import t

# Pro Prozessstart eine eigene, zufällige Geräte-ID: verhindert, dass ein
# zweiter (versehentlich parallel laufender) Start dem ersten die Jellyfin-
# Sitzung/den Token wegnimmt (Jellyfin invalidiert sonst bei gleicher
# Geräte-ID die vorherige Sitzung - das führte zu sporadischen 401ern).
DEVICE_ID = f"{NAME}-{uuid.uuid4().hex[:12]}"


def _device_name() -> str:
    """Rechnername als Gerätename: so lassen sich zwei PCs in der Geräteliste
    (Fernsteuerung, Jellyfin-Dashboard) auseinanderhalten. Nur druckbares ASCII
    ohne Anführungszeichen und Komma, sonst zerbricht der Authorization-Header."""
    try:
        name = socket.gethostname().split(".")[0]
    except OSError:
        name = ""
    name = re.sub(r'[^\x20-\x7e]|[",=]', "", name).strip()
    return name[:40] or NAME


DEVICE_NAME = _device_name()
CLIENT_NAME = NAME
CLIENT_VERSION = __version__
# So viele zufällige Titel aus dem Cache prüft library_changed() darauf, ob es
# sie auf dem Server noch gibt.
ID_SAMPLE_SIZE = 5


def _auth_header(token: Optional[str] = None) -> str:
    """Wert für den "Authorization"-Header. Neuere Jellyfin-Server lehnen die
    alten X-Emby-Authorization/X-Emby-Token-Header ab (Anmeldung schlug mit
    HTTP 400 fehl), daher Client-Infos und Token zusammen in diesem Header."""
    value = (
        f'MediaBrowser Client="{CLIENT_NAME}", Device="{DEVICE_NAME}", '
        f'DeviceId="{DEVICE_ID}", Version="{CLIENT_VERSION}"'
    )
    if token:
        value += f', Token="{token}"'
    return value


# Titel-Liste vom letzten Start: der Server braucht ~3 ms pro Titel, um die
# Bibliothek auszuliefern (3000 Titel = ~10 s) - aus dem Cache startet die
# Wiedergabe sofort, neu geladen wird nur, wenn sich etwas geändert hat.
CACHE_PATH = CACHE_DIR / "library.json"
# erhöhen, wenn sich die Felder von Track ändern - oder wie sie befüllt werden
# (3: Interpret kam bei Titeln ohne "Artists" fälschlich als "Unbekannt",
# 4: neues Feld track_no)
CACHE_VERSION = 5

# Steuerzeichen in Tags (z.B. ESC) gingen sonst ungefiltert ans Terminal: eine
# präparierte Datei könnte Fenstertitel oder Zwischenablage (OSC 52)
# manipulieren. Dazu Bidi-Steuerzeichen, die Text optisch umdrehen.
_UNSAFE_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]+")


def _item_cover_id(item: dict) -> str:
    """Das eigene Bild des Titels geht vor: das Album-Bild passt nicht immer."""
    if (item.get("ImageTags") or {}).get("Primary"):
        return item["Id"]
    if item.get("AlbumPrimaryImageTag"):
        return item.get("AlbumId", "")
    return ""


def _drop_foreign_album_covers(tracks: List["Track"]) -> None:
    """Lose abgelegte Titel teilen sich die AlbumId ihres Ordners, auch bei
    verschiedenen Album-Namen (siehe album_tracks). Das Bild dieses Eintrags
    gehört dann zu einem fremden Album - lieber gar kein Cover als ein falsches."""
    names: dict = {}
    for track in tracks:
        names.setdefault(track.album_id, set()).add(track.album)
    for track in tracks:
        if track.cover_id == track.album_id and len(names[track.album_id]) > 1:
            track.cover_id = ""


def _file_info(item: dict) -> Tuple[int, str]:
    """(Größe in Bytes oder 0, Dateiendung) der Originaldatei eines Titels."""
    source = (item.get("MediaSources") or [{}])[0]
    suffix = re.search(r"\.(\w{1,5})$", source.get("Path") or "")
    # Ohne Pfad bleibt das Format, bei MP4 eine Liste: "mov,mp4,m4a,3gp,3g2,mj2"
    formats = (source.get("Container") or item.get("Container") or "").lower().split(",")
    extension = suffix.group(1).lower() if suffix else "m4a" if "m4a" in formats else formats[0]
    size = source.get("Size")
    return (
        size if isinstance(size, int) and size > 0 else 0,
        extension if re.fullmatch(r"\w{1,5}", extension) else "audio",
    )


def track_from_item(item: dict) -> "Track":
    """Track aus einem Eintrag, wie ihn Jellyfin für Audio liefert (Bibliothek,
    aber auch NowPlayingItem einer fremden Sitzung)."""
    return Track(
        id=item["Id"],
        title=item.get("Name") or t("Unbekannt"),
        artist=item.get("AlbumArtist") or (item.get("Artists") or [t("Unbekannt")])[0],
        album=item.get("Album") or "",
        duration_ticks=item.get("RunTimeTicks", 0) or 0,
        album_id=item.get("AlbumId") or "",
        track_no=(item.get("ParentIndexNumber") or 0) * 1000 + (item.get("IndexNumber") or 0),
        cover_id=_item_cover_id(item),
    )


@dataclass
class Track:
    id: str
    title: str
    artist: str
    album: str
    duration_ticks: int  # Jellyfin ticks (1 tick = 100ns)
    album_id: str = ""
    track_no: int = 0  # Position im Album: CD * 1000 + Titelnummer
    cover_id: str = ""  # Eintrag mit dem passenden Bild, leer wenn es keins gibt

    def __post_init__(self) -> None:
        self.title = _UNSAFE_CHARS.sub(" ", self.title).strip()
        self.artist = _UNSAFE_CHARS.sub(" ", self.artist).strip()
        self.album = _UNSAFE_CHARS.sub(" ", self.album).strip()

    @property
    def duration_seconds(self) -> float:
        return self.duration_ticks / 10_000_000

    @property
    def duration_str(self) -> str:
        secs = int(self.duration_seconds)
        return f"{secs // 60}:{secs % 60:02d}"


@dataclass
class RemoteSession:
    """Ein anderes Gerät, das sich fernsteuern lässt, und was dort gerade läuft."""

    id: str  # Sitzungs-ID: Ziel der Befehle
    device_id: str
    device_name: str
    client: str  # App, z.B. "Jellyfin Web" oder "jellyfin-client-lite"
    user_name: str = ""
    track: Optional[Track] = None  # None = dort läuft nichts
    position: float = 0.0  # Sekunden, vom Server schon bis zur Abfrage hochgerechnet
    paused: bool = False
    volume: Optional[int] = None  # 0-100, None = meldet das Gerät nicht
    muted: bool = False

    @property
    def label(self) -> str:
        return self.device_name or self.client or "?"

    @classmethod
    def from_json(cls, data: dict) -> "RemoteSession":
        state = data.get("PlayState") or {}
        item = data.get("NowPlayingItem") or None
        volume = state.get("VolumeLevel")
        return cls(
            id=data["Id"],
            device_id=data.get("DeviceId") or "",
            device_name=_UNSAFE_CHARS.sub(" ", data.get("DeviceName") or "").strip(),
            client=_UNSAFE_CHARS.sub(" ", data.get("Client") or "").strip(),
            user_name=_UNSAFE_CHARS.sub(" ", data.get("UserName") or "").strip(),
            track=track_from_item(item) if item and item.get("Id") else None,
            position=(state.get("PositionTicks") or 0) / 10_000_000,
            paused=bool(state.get("IsPaused")),
            volume=int(volume) if isinstance(volume, (int, float)) else None,
            muted=bool(state.get("IsMuted")),
        )


class JellyfinClient:
    def __init__(self, server_url: str):
        self.server_url = server_url.rstrip("/")
        self.api_key: Optional[str] = None  # wird nach login() gesetzt (Access Token)
        self.user_id: Optional[str] = None
        # Quick-Connect-Token liegen in der Config und müssen das Programmende
        # überleben - nur Token aus Benutzername + Passwort werden abgemeldet.
        self.keep_token = False
        self._session = requests.Session()
        self._session.headers["Authorization"] = _auth_header()

    def login(self, username: str, password: str) -> None:
        """Meldet sich mit Benutzername + Passwort an und holt sich damit
        einen Access Token, der danach wie ein API-Key benutzt wird."""
        resp = self._session.post(
            f"{self.server_url}/Users/AuthenticateByName",
            json={"Username": username, "Pw": password},
            timeout=10,
        )
        if resp.status_code == 401:
            raise RuntimeError(t("Anmeldung fehlgeschlagen: Benutzername oder Passwort falsch."))
        resp.raise_for_status()
        self._set_token(resp.json())

    def _set_token(self, data: dict) -> None:
        self.api_key = data["AccessToken"]
        self.user_id = data["User"]["Id"]
        self._session.headers["Authorization"] = _auth_header(self.api_key)

    def server_info(self) -> dict:
        """Name und Version des Servers (ohne Anmeldung) - zugleich ein Test,
        ob die Adresse stimmt."""
        resp = self._session.get(f"{self.server_url}/System/Info/Public", timeout=10)
        resp.raise_for_status()
        return resp.json()

    def login_with_token(self, token: str) -> None:
        """Übernimmt einen gespeicherten Token (Quick Connect) und prüft ihn."""
        self._session.headers["Authorization"] = _auth_header(token)
        resp = self._session.get(f"{self.server_url}/Users/Me", timeout=10)
        if resp.status_code == 401:
            self._session.headers["Authorization"] = _auth_header()
            raise RuntimeError(
                t("Die gespeicherte Anmeldung ist abgelaufen oder wurde widerrufen.")
            )
        resp.raise_for_status()
        self.api_key = token
        self.user_id = resp.json()["Id"]
        self.keep_token = True

    def quick_connect_start(self) -> Tuple[str, str]:
        """Startet Quick Connect: (Code zum Eingeben in Jellyfin, Geheimnis)."""
        resp = self._session.post(f"{self.server_url}/QuickConnect/Initiate", timeout=10)
        if resp.status_code in (400, 401, 403):
            raise RuntimeError(t("Quick Connect ist auf diesem Server nicht aktiviert."))
        resp.raise_for_status()
        data = resp.json()
        return data["Code"], data["Secret"]

    def quick_connect_authorized(self, secret: str) -> bool:
        resp = self._session.get(
            f"{self.server_url}/QuickConnect/Connect",
            params={"secret": secret},
            timeout=10,
        )
        resp.raise_for_status()
        return bool(resp.json().get("Authenticated"))

    def quick_connect_login(self, secret: str) -> None:
        resp = self._session.post(
            f"{self.server_url}/Users/AuthenticateWithQuickConnect",
            json={"Secret": secret},
            timeout=10,
        )
        resp.raise_for_status()
        self._set_token(resp.json())
        self.keep_token = True

    def resolve_user_id(self) -> str:
        if not self.user_id:
            raise RuntimeError(t("Nicht angemeldet - login() wurde nicht aufgerufen."))
        return self.user_id

    def fetch_all_tracks(self) -> List[Track]:
        """Holt ALLE Audio-Titel der Bibliothek in Seiten (schonend für den Server).

        (connect, read)-Timeout: das erste Laden einer großen Bibliothek oder
        ein Zugriff über einen Tunnel/VPN (z.B. Tailscale) kann eine Weile
        dauern, daher hier bewusst großzügig statt schnell abzubrechen."""
        # 10 min Puffer gegen leicht verstellte Uhren zwischen PC und Server
        fetched_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 600))
        user_id = self.resolve_user_id()
        tracks: List[Track] = []
        start = 0
        page_size = 500
        while True:
            resp = self._session.get(
                f"{self.server_url}/Users/{user_id}/Items",
                params={
                    "IncludeItemTypes": "Audio",
                    "Recursive": "true",
                    "Fields": "RunTimeTicks",
                    # Von den Bildern nur die Kennung des Hauptbilds (für
                    # cover_id). Wiedergabe-Status (UserData) wird nicht
                    # gebraucht - spart dem Server Datenbankabfragen und
                    # verkleinert die Antwort (schnellerer Start über VPN).
                    "EnableImages": "true",
                    "EnableImageTypes": "Primary",
                    "ImageTypeLimit": 1,
                    "EnableUserData": "false",
                    "StartIndex": start,
                    "Limit": page_size,
                },
                timeout=(15, 180),
            )
            resp.raise_for_status()
            data = resp.json()
            items = data.get("Items", [])
            tracks.extend(track_from_item(item) for item in items)
            start += page_size
            if start >= data.get("TotalRecordCount", 0) or not items:
                break
        _drop_foreign_album_covers(tracks)
        self._save_cache(tracks, fetched_at)
        return tracks

    def fetch_tracks(self, ids: List[str]) -> Dict[str, Track]:
        """Einzelne Titel nach ID (z.B. per Fernsteuerung geschickte, die nicht
        in der eigenen Liste stehen). Was kein Audio ist, fehlt im Ergebnis."""
        found: Dict[str, Track] = {}
        for start in range(0, len(ids), 100):
            resp = self._session.get(
                f"{self.server_url}/Users/{self.resolve_user_id()}/Items",
                params={
                    "Ids": ",".join(ids[start : start + 100]),
                    "IncludeItemTypes": "Audio",
                    "Fields": "RunTimeTicks",
                    "EnableImages": "true",
                    "EnableImageTypes": "Primary",
                    "ImageTypeLimit": 1,
                    "EnableUserData": "false",
                },
                timeout=(15, 60),
            )
            resp.raise_for_status()
            for item in resp.json().get("Items", []):
                found[item["Id"]] = track_from_item(item)
        return found

    def fetch_files(self, ids: List[str]) -> Dict[str, Tuple[int, str]]:
        """Größe und Dateiendung der Originaldateien (für den Download). Titel,
        die es auf dem Server nicht mehr gibt, fehlen im Ergebnis."""
        found: Dict[str, Tuple[int, str]] = {}
        for start in range(0, len(ids), 100):
            resp = self._session.get(
                f"{self.server_url}/Users/{self.resolve_user_id()}/Items",
                params={
                    "Ids": ",".join(ids[start : start + 100]),
                    "IncludeItemTypes": "Audio",
                    "Fields": "MediaSources",
                    "EnableImages": "false",
                    "EnableUserData": "false",
                },
                timeout=(15, 60),
            )
            resp.raise_for_status()
            for item in resp.json().get("Items", []):
                found[item["Id"]] = _file_info(item)
        return found

    def download(self, track_id: str) -> Iterator[bytes]:
        """Originaldatei stückweise. Über /Download statt über den Stream: so
        gilt, ob der Benutzer laut Server überhaupt herunterladen darf (403)."""
        with self._session.get(
            f"{self.server_url}/Items/{track_id}/Download",
            headers={"Accept-Encoding": "identity"},
            stream=True,
            timeout=(15, 60),
        ) as resp:
            resp.raise_for_status()
            if resp.headers.get("Content-Type", "").startswith("text/html"):
                # Anmeldeseite eines WLANs oder Proxys statt der Musik
                raise requests.ConnectionError("text/html")
            expected = resp.headers.get("Content-Length", "")
            received = 0
            for chunk in resp.iter_content(256 * 1024):
                received += len(chunk)
                yield chunk
            # requests meldet eine zu früh beendete Übertragung nicht immer selbst
            if expected.isdigit() and received != int(expected):
                raise requests.ConnectionError(f"{received} / {expected} Bytes")

    def load_cache(self) -> Optional[Tuple[List[Track], str]]:
        """Titel-Liste vom letzten Laden (gleicher Server/Benutzer) und wann sie
        geladen wurde, oder None."""
        try:
            data = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
            if (
                data.get("version") != CACHE_VERSION
                or data["server_url"] != self.server_url
                or data["user_id"] != self.user_id
            ):
                return None
            return [Track(*t) for t in data["tracks"]], data["fetched_at"]
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None

    def _save_cache(self, tracks: List[Track], fetched_at: str) -> None:
        data = {
            "version": CACHE_VERSION,
            "server_url": self.server_url,
            "user_id": self.user_id,
            "fetched_at": fetched_at,
            "tracks": [astuple(t) for t in tracks],
        }
        try:
            CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp = CACHE_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, CACHE_PATH)
        except OSError:
            pass  # ohne Cache geht es auch, dann eben beim nächsten Start langsamer

    def library_changed(self, cached: List[Track], since: str) -> bool:
        """Drei billige Zähl-Abfragen (je ~20-40 ms) statt die ganze Bibliothek
        neu zu laden: andere Anzahl = Titel gelöscht/hinzugefügt, Titel mit
        neuerem Speicherdatum = hinzugefügt oder Metadaten geändert, gecachte
        IDs fehlen = Bibliothek neu eingelesen. Das Letzte passiert z.B., wenn
        der Server umzieht und die Pfade sich ändern: Jellyfin vergibt dann
        allen Titeln neue IDs, Anzahl und Speicherdatum bleiben aber gleich -
        und jeder Titel aus dem Cache liefert 404."""
        if self._count_tracks() != len(cached) or self._count_tracks(MinDateLastSaved=since) > 0:
            return True
        sample = random.sample(cached, min(ID_SAMPLE_SIZE, len(cached)))
        return bool(sample) and self._count_tracks(Ids=",".join(t.id for t in sample)) < len(sample)

    def _count_tracks(self, **filters: str) -> int:
        resp = self._session.get(
            f"{self.server_url}/Users/{self.resolve_user_id()}/Items",
            params={
                "IncludeItemTypes": "Audio",
                "Recursive": "true",
                "Limit": 0,
                "EnableImages": "false",
                "EnableUserData": "false",
                **filters,
            },
            timeout=(15, 60),
        )
        resp.raise_for_status()
        return resp.json().get("TotalRecordCount", 0)

    def fetch_cover(self, item_id: str, size: int = 96) -> Optional[bytes]:
        """Kleines Cover (Album oder Titel), None wenn es keins gibt. Der Token
        geht als Header mit, nicht in der Adresse."""
        resp = self._session.get(
            f"{self.server_url}/Items/{item_id}/Images/Primary",
            params={"maxWidth": size, "maxHeight": size, "quality": 80},
            timeout=10,
        )
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        return resp.content

    def fetch_lyrics(self, track_id: str) -> List[Tuple[Optional[float], str]]:
        """Songtext, den der Server zum Titel hinterlegt hat (Zeilen mit Startzeit
        in Sekunden, falls synchronisiert). Leer, wenn es keinen gibt."""
        resp = self._session.get(f"{self.server_url}/Audio/{track_id}/Lyrics", timeout=10)
        if resp.status_code in (404, 400):
            return []
        resp.raise_for_status()
        lines = []
        for line in resp.json().get("Lyrics", [])[:1000]:
            start = line.get("Start")
            lines.append(
                (
                    start / 10_000_000 if start is not None else None,
                    _UNSAFE_CHARS.sub(" ", line.get("Text") or "").strip(),
                )
            )
        return lines

    def stream_url(self, track_id: str) -> str:
        """Direkter, nicht transcodierter Stream = minimale Serverlast/CPU.

        Bewusst OHNE Token in der Adresse: mpv veröffentlicht sie über MPRIS
        (xesam:url) und zeigt sie als Titel, wenn eine Datei keine Tags hat.
        Der Token geht stattdessen als HTTP-Header mit, s. stream_headers()."""
        return f"{self.server_url}/Audio/{track_id}/stream?static=true"

    def stream_headers(self) -> List[str]:
        return [f"Authorization: {_auth_header(self.api_key)}"]

    # Wiedergabe melden: ohne diese drei Aufrufe weiß Jellyfin nicht, was
    # läuft - keine Anzeige im Dashboard, keine Wiedergabezahl, kein "zuletzt
    # gespielt", nichts in der Statistik (Playback Reporting). Aufgerufen nur
    # aus dem Hintergrund-Thread in reporting.py; kurzes Zeitlimit, damit ein
    # nicht erreichbarer Server das Beenden nicht lange aufhält.

    def report_playing(
        self, track_id: str, position: float, paused: bool, session_id: str, **volume
    ) -> None:
        self._report("", track_id, position, session_id, IsPaused=paused, CanSeek=True, **_volume(**volume))

    def report_progress(
        self, track_id: str, position: float, paused: bool, session_id: str, event: str = "timeupdate",
        **volume,
    ) -> None:
        """event: "timeupdate" (regelmäßig/Spulen), "pause", "unpause" oder
        "volumechange". volume/muted: Lautstärke für die Fernsteuerung anderer Geräte."""
        self._report(
            "/Progress", track_id, position, session_id, IsPaused=paused, CanSeek=True,
            EventName=event, **_volume(**volume),
        )

    def report_stopped(self, track_id: str, position: float, session_id: str) -> None:
        self._report("/Stopped", track_id, position, session_id)

    def _report(self, path: str, track_id: str, position: float, session_id: str, **extra) -> None:
        resp = self._session.post(
            f"{self.server_url}/Sessions/Playing{path}",
            json={
                "ItemId": track_id,
                "MediaSourceId": track_id,
                "PositionTicks": int(max(0.0, position) * 10_000_000),
                "PlayMethod": "DirectPlay",  # stream_url() streamt die Datei unverändert
                "PlaySessionId": session_id,
                **extra,
            },
            timeout=3,
        )
        resp.raise_for_status()

    # Fernsteuerung: Über eine WebSocket-Verbindung (remote.py) schickt der
    # Server die Befehle anderer Geräte; damit er diese Sitzung als steuerbar
    # führt, muss sie außerdem ihre Fähigkeiten melden. Andersherum werden
    # Befehle per HTTP an die Sitzung eines anderen Geräts geschickt.

    def websocket_url(self) -> str:
        scheme, rest = self.server_url.split("://", 1)
        return f"{'wss' if scheme == 'https' else 'ws'}://{rest}/socket?deviceId={DEVICE_ID}"

    def websocket_headers(self) -> Dict[str, str]:
        return {"Authorization": _auth_header(self.api_key)}

    def report_capabilities(self, commands: List[str]) -> None:
        resp = self._session.post(
            f"{self.server_url}/Sessions/Capabilities/Full",
            json={
                "PlayableMediaTypes": ["Audio"],
                "SupportedCommands": commands,
                "SupportsMediaControl": True,
                "SupportsPersistentIdentifier": False,
            },
            timeout=10,
        )
        resp.raise_for_status()

    def remote_sessions(self) -> List[RemoteSession]:
        """Andere Geräte dieses Benutzers, die sich gerade fernsteuern lassen
        (die eigene Sitzung fehlt in der Liste)."""
        resp = self._session.get(
            f"{self.server_url}/Sessions",
            params={"ControllableByUserId": self.resolve_user_id()},
            timeout=10,
        )
        resp.raise_for_status()
        sessions = []
        for data in resp.json():
            if not isinstance(data, dict) or not data.get("Id") or data.get("DeviceId") == DEVICE_ID:
                continue
            types = data.get("PlayableMediaTypes") or []
            if isinstance(types, list) and types and "Audio" not in types:
                continue  # z. B. ein Fernseher, der nur Videos abspielt
            try:
                sessions.append(RemoteSession.from_json(data))
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
        return sessions

    def send_play(
        self, session_id: str, item_ids: List[str], start_index: int = 0, position: float = 0.0,
        command: str = "PlayNow",
    ) -> None:
        """Lässt das Gerät `item_ids` abspielen, ab `start_index` und `position` (s)."""
        params = {"playCommand": command, "itemIds": ",".join(item_ids), "startIndex": start_index}
        if position > 0:
            params["startPositionTicks"] = int(position * 10_000_000)
        self._post_command(f"/Sessions/{session_id}/Playing", params=params)

    def send_playstate(self, session_id: str, command: str, position: Optional[float] = None) -> None:
        """command: PlayPause, Pause, Unpause, NextTrack, PreviousTrack, Stop oder Seek."""
        params = {}
        if position is not None:
            params["seekPositionTicks"] = int(max(0.0, position) * 10_000_000)
        self._post_command(f"/Sessions/{session_id}/Playing/{command}", params=params)

    def send_volume(self, session_id: str, volume: int) -> None:
        self._post_command(
            f"/Sessions/{session_id}/Command",
            json={"Name": "SetVolume", "Arguments": {"Volume": str(max(0, min(100, volume)))}},
        )

    def _post_command(self, path: str, **kwargs) -> None:
        resp = self._session.post(f"{self.server_url}{path}", timeout=10, **kwargs)
        resp.raise_for_status()

    def logout(self) -> None:
        """Meldet den Token beim Server ab - sonst bliebe nach jedem Start ein
        weiterer, unbegrenzt gültiger Token auf dem Server zurück."""
        if not self.api_key or self.keep_token:
            return
        try:
            self._session.post(f"{self.server_url}/Sessions/Logout", timeout=3)
        except requests.RequestException:
            pass
        self.api_key = None


def _volume(volume: Optional[float] = None, muted: bool = False) -> dict:
    """Lautstärke für die Wiedergabe-Meldung - so sehen andere Geräte sie beim
    Fernsteuern. mpv erlaubt bis 130 %, Jellyfin kennt nur 0-100."""
    if volume is None:
        return {}
    return {"VolumeLevel": max(0, min(100, round(volume))), "IsMuted": bool(muted)}


def _separate_artists(tracks: List[Track]) -> None:
    """Tauscht Titel, die auf denselben Interpreten folgen, gegen den nächsten
    späteren Titel eines anderen."""
    for i in range(1, len(tracks)):
        artist = tracks[i - 1].artist.casefold()
        if tracks[i].artist.casefold() != artist:
            continue
        for j in range(i + 1, len(tracks)):
            if tracks[j].artist.casefold() != artist:
                tracks[i], tracks[j] = tracks[j], tracks[i]
                break
        else:
            return  # ab hier nur noch dieser Interpret


def shuffled(tracks: List[Track]) -> List[Track]:
    """Zufällige Reihenfolge, in der sich die Titel eines Interpreten über die
    ganze Liste verteilen, statt wie bei reinem Zufall oft nah beieinander zu
    landen: Jeder Interpret bekommt gleichmäßige Abstände (mit etwas Streuung)
    ab einem zufälligen Startpunkt. Zwei Titel desselben Interpreten folgen nur
    aufeinander, wenn am Ende nichts anderes mehr übrig ist."""
    by_artist: Dict[str, List[Track]] = {}
    for track in tracks:
        by_artist.setdefault(track.artist.casefold(), []).append(track)
    placed = []
    for group in by_artist.values():
        random.shuffle(group)
        start = random.random()
        placed += [
            ((start + i + random.uniform(-0.2, 0.2)) / len(group), track)
            for i, track in enumerate(group)
        ]
    placed.sort(key=lambda item: item[0])
    # Der erste Durchlauf schiebt Wiederholungen ans Ende, der zweite (rückwärts)
    # verteilt sie von dort wieder nach vorn.
    result = [track for _, track in placed]
    _separate_artists(result)
    result.reverse()
    _separate_artists(result)
    return result


def sorted_tracks(tracks: List[Track]) -> List[Track]:
    return sorted(
        tracks,
        key=lambda t: (t.artist.casefold(), t.album.casefold(), t.track_no, t.title.casefold()),
    )


def album_tracks(tracks: List[Track], track: Track) -> List[Track]:
    """Alle Titel aus dem Album von `track`, in Titelreihenfolge. Ohne Album-ID
    zählen Albumname und Interpret - ein "Greatest Hits" gibt es oft mehrfach.
    Die ID allein reicht nicht: liegt Musik lose in einem Ordner, gibt Jellyfin
    allen Titeln darin dieselbe AlbumId, auch bei ganz verschiedenen Alben."""
    if track.album_id:
        hits = [t for t in tracks if t.album_id == track.album_id and t.album == track.album]
    else:
        hits = [t for t in tracks if t.album == track.album and t.artist == track.artist]
    return sorted(hits, key=lambda t: (t.track_no, t.title.casefold()))
