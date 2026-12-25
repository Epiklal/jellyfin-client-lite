from __future__ import annotations

import time
from typing import Callable, List, Optional, Tuple

import requests
from rich.markup import escape
from rich.text import Text
from textual.actions import SkipAction
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import (
    Button,
    DataTable,
    Footer,
    Header,
    Input,
    Label,
    ListItem,
    ListView,
    Select,
    Static,
    Switch,
)

from . import NAME
from .client import (
    _UNSAFE_CHARS,
    DEVICE_NAME,
    JellyfinClient,
    RemoteSession,
    Track,
    album_tracks,
    shuffled,
    sorted_tracks,
)
from .discord import DiscordPresence
from .downloads import Downloader, Plan, Result, fmt_size, make_plan, target_dir
from .remote import CommandQueue, RemoteReceiver
from .reporting import PlaybackReporter
from .i18n import t
from .nowplaying import COVER_SIZE, NowPlayingFile
from .player import MPVPlayer, replaygain_args
from .widgets import (
    Control,
    CoverArt,
    SeekBar,
    TrackTable,
    VolumeBar,
    cover_supported,
    render_cover,
    typical_width,
)

ACCENT = "#e63946"  # rot
# So viele Titel dürfen hintereinander scheitern, bevor die Wiedergabe anhält -
# sonst rauscht der Player bei einem Server-Neustart durch die ganze Bibliothek.
MAX_FAILURES = 5
# So oft pro Minute wird ein abgestürztes mpv von selbst neu gestartet - stürzt
# es öfter ab (z.B. an jedem Titel), bleibt es aus statt endlos neu zu starten.
MAX_RESTARTS = 3
# So viele Titel gehen höchstens an ein ferngesteuertes Gerät (die IDs stehen
# in der Adresse, und deren Länge ist begrenzt)
MAX_REMOTE_TRACKS = 100
# Abstand (s), in dem das ferngesteuerte Gerät bzw. die Geräteliste abgefragt wird
POLL_INTERVAL = 2.0
# So oft hintereinander darf das gesteuerte Gerät in der Liste fehlen
MAX_TARGET_MISSES = 3
# Ab dieser Größe (Bytes) fragt der Download vorher nach
CONFIRM_DOWNLOAD = 1_000_000_000

CSS = f"""
Screen {{
    background: transparent;
}}

#main {{
    height: 1fr;
    background: transparent;
}}

#list-panel {{
    width: 1fr;
}}

#search {{
    display: none;
    border: round {ACCENT};
    background: transparent;
}}

#search.visible {{
    display: block;
}}

#tracks {{
    height: 1fr;
    overflow-x: hidden;
    border: round {ACCENT};
    border-title-color: {ACCENT};
    background: transparent;
}}

#side {{
    width: 25%;
    min-width: 26;
    max-width: 40;
}}

#side.with-lyrics {{
    width: 35%;
    min-width: 32;
    max-width: 56;
}}

#lyrics-panel {{
    display: none;
    height: 2fr;
    border: round {ACCENT};
    border-title-color: {ACCENT};
    background: transparent;
    padding: 0 1;
}}

#side.with-lyrics #lyrics-panel {{
    display: block;
}}

#queue-panel {{
    height: 1fr;
    border: round {ACCENT};
    border-title-color: {ACCENT};
    background: transparent;
}}

#queue-panel > ListView {{
    background: transparent;
}}

ListItem {{
    background: transparent;
}}

#queue-list Label {{
    width: 100%;
    text-wrap: nowrap;
    text-overflow: ellipsis;
}}

DataTable {{
    background: transparent;
}}

DataTable > .datatable--cursor {{
    background: {ACCENT} 30%;
}}

#np-info {{
    width: 1fr;
}}

CoverArt {{
    display: none;
}}

#now-playing.with-cover {{
    height: 8;
}}

#now-playing.with-cover CoverArt {{
    display: block;
}}

#now-playing.with-cover #np-info {{
    align-vertical: middle;
}}

#now-playing {{
    height: 6;
    border: round {ACCENT};
    border-title-color: {ACCENT};
    border-title-style: bold;
    padding: 0 1;
    background: transparent;
}}

#np-title, #np-sub {{
    height: 1;
    text-wrap: nowrap;
    text-overflow: ellipsis;
}}

#np-title {{
    color: {ACCENT};
    text-style: bold;
}}

#np-sub {{
    color: #a86a6f;
}}

#controls {{
    height: 1;
}}

#controls-spacer {{
    width: 1fr;
}}

Control {{
    color: {ACCENT};
    text-style: bold;
}}

Control:hover {{
    background: {ACCENT} 30%;
}}

SettingsScreen {{
    align: center middle;
}}

#settings {{
    width: 66;
    height: auto;
    border: round {ACCENT};
    padding: 0 2;
    background: $surface;
}}

#settings-title {{
    color: {ACCENT};
    text-style: bold;
}}

#settings Horizontal {{
    height: auto;
}}

#settings Horizontal Label {{
    width: 1fr;
    padding-top: 1;
}}

/* Schalter ohne Rahmen, eine Zeile hoch: mit allen fünf Schaltern passt der
   Dialog sonst nicht mehr in 24 Zeilen */
#settings .switch-row {{
    margin-top: 1;
}}

#settings .switch-row Label {{
    padding-top: 0;
}}

/* Passt der Dialog nicht ins Terminal (sieben Schalter in 24 Zeilen), fallen
   die Leerzeilen zwischen den Schaltern weg, siehe SettingsScreen._fit_height */
#settings.dense .switch-row {{
    margin-top: 0;
}}

#settings.dense #settings-title {{
    margin-bottom: 1;
}}

/* Ohne Rahmen fehlt die Fokus-Markierung des Schalters - dafür die Zeile hervorheben */
#settings .switch-row:focus-within {{
    background: {ACCENT} 25%;
}}

#settings Switch {{
    height: 1;
    border: none;
    padding: 0;
}}

/* Breit genug, dass kein Eintrag umbricht: sonst passt der Dialog nicht in 24 Zeilen */
#settings Select {{
    width: 36;
}}

#settings-buttons {{
    align-horizontal: right;
}}

#settings-buttons Button {{
    margin-left: 1;
}}

HelpScreen {{
    align: center middle;
}}

#help {{
    width: 66;
    height: auto;
    border: round {ACCENT};
    padding: 0 2;
    background: $surface;
}}

#help-title {{
    color: {ACCENT};
    text-style: bold;
    margin-bottom: 1;
}}

#help-hint {{
    color: $text-muted;
    margin-top: 1;
}}

DevicesScreen {{
    align: center middle;
}}

#devices {{
    width: 70;
    max-width: 100%;
    height: auto;
    max-height: 100%;
    border: round {ACCENT};
    padding: 0 1;
    background: $surface;
}}

#devices-title {{
    color: {ACCENT};
    text-style: bold;
    margin-bottom: 1;
}}

#device-list {{
    height: auto;
    max-height: 12;
    background: transparent;
}}

#device-list > ListItem {{
    padding: 0 1;
    background: transparent;
}}

#device-list > ListItem.-highlight {{
    background: {ACCENT} 30%;
}}

#devices-status {{
    color: $text-muted;
    margin-top: 1;
}}

#devices-hint {{
    color: $text-muted;
    margin-top: 1;
}}

DownloadScreen, ConfirmScreen {{
    align: center middle;
}}

#download, #confirm {{
    width: 70;
    max-width: 100%;
    height: auto;
    max-height: 100%;
    border: round {ACCENT};
    padding: 0 1;
    background: $surface;
}}

#download-title, #confirm-title {{
    color: {ACCENT};
    text-style: bold;
    margin-bottom: 1;
}}

#download-list {{
    height: auto;
    background: transparent;
}}

#download-list > ListItem {{
    padding: 0 1;
    background: transparent;
}}

#download-list > ListItem.-highlight {{
    background: {ACCENT} 30%;
}}

#download-folder {{
    color: $text-muted;
    margin-top: 1;
}}

#confirm-buttons {{
    height: auto;
    margin-top: 1;
    align-horizontal: right;
}}

#confirm-buttons Button {{
    margin-left: 1;
}}
"""

START_MODES = [(t("Zufällig gemischt"), "shuffle"), (t("Sortiert (Interpret, Album)"), "sorted")]
LANGUAGES = [(t("Automatisch"), "auto"), ("Deutsch", "de"), ("English", "en")]


class SettingsScreen(ModalScreen[Optional[dict]]):
    """Einstellungen; Ergebnis ist das geänderte Dict oder None bei Abbruch."""

    BINDINGS = [("escape", "dismiss(None)", t("Abbrechen"))]

    def __init__(self, settings: dict) -> None:
        super().__init__()
        self._settings = settings

    def compose(self) -> ComposeResult:
        # Erste Schätzung, damit es in 24 Zeilen nicht kurz springt;
        # _fit_height entscheidet dann nach der echten Höhe
        optional = ("discord_presence", "taskbar_lyrics", "remote_control")
        dense = sum(key in self._settings for key in optional) == len(optional)
        with Vertical(id="settings", classes="dense" if dense else ""):
            yield Label(t("Einstellungen"), id="settings-title")
            with Horizontal(classes="switch-row"):
                yield Label(t("Autoplay (beim Start sofort abspielen)"))
                yield Switch(self._settings["autoplay"], id="set-autoplay")
            with Horizontal(classes="switch-row"):
                yield Label(t("Cover neben dem Titel anzeigen"))
                yield Switch(self._settings["show_cover"], id="set-cover")
            with Horizontal(classes="switch-row"):
                yield Label(t("Songtext anzeigen"))
                yield Switch(self._settings["show_lyrics"], id="set-lyrics")
            # Ohne Application-ID wird ohnehin nichts an Discord gesendet
            if "discord_presence" in self._settings:
                with Horizontal(classes="switch-row"):
                    yield Label(t("Aktuellen Titel in Discord teilen"))
                    yield Switch(self._settings["discord_presence"], id="set-discord")
            with Horizontal(classes="switch-row"):
                yield Label(t("Wiedergabe an Jellyfin melden"))
                yield Switch(self._settings["report_playback"], id="set-report")
            if "taskbar_lyrics" in self._settings:
                with Horizontal(classes="switch-row"):
                    yield Label(t("In der Taskleiste anzeigen (Panel-Widget)"))
                    yield Switch(self._settings["taskbar_lyrics"], id="set-taskbar")
            if "remote_control" in self._settings:
                with Horizontal(classes="switch-row"):
                    yield Label(t("Fernsteuerung durch andere Geräte erlauben"))
                    yield Switch(self._settings["remote_control"], id="set-remote")
            with Horizontal():
                yield Label(t("Beim Start: Reihenfolge"))
                yield Select(
                    START_MODES,
                    value=self._settings["start_mode"],
                    allow_blank=False,
                    id="set-start-mode",
                )
            with Horizontal():
                yield Label(t("Sprache"))
                yield Select(
                    LANGUAGES,
                    value=self._settings["language"],
                    allow_blank=False,
                    id="set-language",
                )
            with Horizontal(id="settings-buttons"):
                yield Button(t("Abbrechen"), id="cancel")
                yield Button(t("Speichern"), id="save", variant="primary")

    def on_mount(self) -> None:
        self.call_after_refresh(self._fit_height)

    def on_resize(self) -> None:
        self.call_after_refresh(self._fit_height)

    def _fit_height(self) -> None:
        box = self.query_one("#settings")
        height = box.outer_size.height
        if not height:
            return
        if box.has_class("dense"):
            # ohne "dense" kommt vor jedem Schalter außer dem ersten eine Zeile dazu
            height += len(self.query(".switch-row")) - 1
        box.set_class(height > self.size.height, "dense")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "save":
            result = {
                "autoplay": self.query_one("#set-autoplay", Switch).value,
                "show_cover": self.query_one("#set-cover", Switch).value,
                "show_lyrics": self.query_one("#set-lyrics", Switch).value,
                "report_playback": self.query_one("#set-report", Switch).value,
                "start_mode": self.query_one("#set-start-mode", Select).value,
                "language": self.query_one("#set-language", Select).value,
            }
            if "discord_presence" in self._settings:
                result["discord_presence"] = self.query_one("#set-discord", Switch).value
            if "taskbar_lyrics" in self._settings:
                result["taskbar_lyrics"] = self.query_one("#set-taskbar", Switch).value
            if "remote_control" in self._settings:
                result["remote_control"] = self.query_one("#set-remote", Switch).value
            self.dismiss(result)
        else:
            self.dismiss(None)


HELP_KEYS = [
    (t("Leertaste"), t("Abspielen / Pause")),
    ("n  /  p", t("Nächster / vorheriger Titel")),
    ("←  /  →", t("10 Sekunden zurück / vor")),
    ("+  /  -", t("Lauter / leiser")),
    ("↑ ↓  Enter", t("Titel auswählen und abspielen")),
    ("/", t("Suchen (Titel, Interpret, Album)")),
    ("a", t("Album des markierten Titels zeigen")),
    ("Esc", t("Zurück zur ganzen Bibliothek")),
    ("r", t("Alles neu mischen")),
    ("l  /  c", t("Songtext / Cover ein- und ausblenden")),
    ("d", t("Herunterladen: Titel, Album oder alles")),
    ("g", t("Geräte: anderes Gerät steuern")),
    ("s", t("Einstellungen")),
    ("q", t("Beenden")),
]


class HelpScreen(ModalScreen[None]):
    """Alle Tasten auf einen Blick; jede der Schließen-Tasten führt zurück."""

    BINDINGS = [
        ("escape", "dismiss(None)", t("Schließen")),
        ("question_mark", "dismiss(None)", t("Schließen")),
        ("f1", "dismiss(None)", t("Schließen")),
    ]

    def compose(self) -> ComposeResult:
        width = max(len(keys) for keys, _ in HELP_KEYS) + 2
        text = Text()
        for i, (keys, what) in enumerate(HELP_KEYS):
            if i:
                text.append("\n")
            text.append(keys.ljust(width), style=f"bold {ACCENT}")
            text.append(what)
        with Vertical(id="help"):
            yield Label(t("Alle Tasten"), id="help-title")
            yield Static(text, id="help-keys")
            yield Label(
                t("Unten ist alles auch anklickbar.  Esc = schließen"),
                id="help-hint",
            )

    def on_click(self) -> None:
        self.dismiss(None)


def describe_playing(track: Optional[Track], paused: bool) -> str:
    """Zweite Zeile eines Geräts in der Geräteliste."""
    if track is None:
        return t("spielt gerade nichts")
    return f"{'⏸' if paused else '♪'} {track.title} – {track.artist}"


def _unique(tracks: List[Track]) -> List[Track]:
    """Jeder Titel nur einmal (der erste zählt)."""
    seen: set = set()
    return [track for track in tracks if not (track.id in seen or seen.add(track.id))]


def _error_text(error: Optional[Exception]) -> str:
    """Kurz und ohne die Adresse: in der stehen oft hundert Titel-IDs, und die
    Meldung verdeckte dann den ganzen Bildschirm."""
    response = getattr(error, "response", None)
    if response is not None:
        return f"{response.status_code} {response.reason or ''}".strip()
    if isinstance(error, requests.RequestException):
        return type(error).__name__
    return str(error)


def _clean(value) -> str:
    """Text von einem anderen Gerät: ohne Steuerzeichen und nicht endlos lang."""
    if not isinstance(value, str):
        return ""
    return _UNSAFE_CHARS.sub(" ", value).strip()[:300]


class DevicesScreen(ModalScreen[Optional[Tuple[str, Optional[RemoteSession]]]]):
    """Dieser PC und alle anderen Geräte, die sich fernsteuern lassen.

    Ergebnis: ("control" oder "transfer", Gerät) - Gerät None ist dieser PC -,
    oder None, wenn nur geschlossen wurde. Die Liste füllt die App, solange der
    Dialog offen ist, alle paar Sekunden neu (set_sessions)."""

    # Ohne eigene Angabe gälte das "#tracks" der App - dann hätte nichts den Fokus
    AUTO_FOCUS = "#device-list"
    BINDINGS = [
        ("escape", "dismiss(None)", t("Schließen")),
        ("t", "transfer", t("Wiedergabe mitnehmen")),
    ]

    def __init__(
        self, here: str, current: Optional[str], on_ready: Optional[Callable[[], None]] = None
    ) -> None:
        super().__init__()
        self._on_ready = on_ready  # holt die Geräte, sobald der Dialog steht
        self._here = here  # was auf diesem PC läuft
        self._current = current  # Sitzung, die gerade gesteuert wird (None = dieser PC)
        self._sessions: List[RemoteSession] = []
        self._ids: List[Optional[str]] = [None]
        self._pending: Optional[Tuple[Optional[List[RemoteSession]], str]] = None

    def compose(self) -> ComposeResult:
        with Vertical(id="devices"):
            yield Label(t("Geräte"), id="devices-title")
            yield ListView(self._item(None), id="device-list")
            yield Static(t("Suche andere Geräte ..."), id="devices-status", markup=False)
            yield Static(self._hint(), id="devices-hint")

    @staticmethod
    def _hint() -> Text:
        keys = [
            ("Enter", t("dieses Gerät steuern")),
            ("t", t("was gerade läuft dorthin mitnehmen")),
            ("Esc", t("schließen")),
        ]
        text = Text()
        for i, (key, what) in enumerate(keys):
            if i:
                text.append("\n")
            text.append(key.ljust(7), style=f"bold {ACCENT}")
            text.append(what)
        return text

    def on_mount(self) -> None:
        if self._pending is not None:
            self.set_sessions(*self._pending)
        if self._on_ready:
            self._on_ready()

    def _text(self, session: Optional[RemoteSession]) -> Text:
        selected = (session.id if session else None) == self._current
        text = Text(no_wrap=True, overflow="ellipsis")
        text.append("▸ " if selected else "  ", style=f"bold {ACCENT}")
        if session is None:
            text.append(t("Dieser PC"), style="bold")
            text.append(f"  {DEVICE_NAME}", style="dim")
            text.append(f"\n  {self._here}")
        else:
            text.append(session.label, style="bold")
            if session.client and session.client != session.label:
                text.append(f"  {session.client}", style="dim")
            text.append(f"\n  {describe_playing(session.track, session.paused)}")
        return text

    def _item(self, session: Optional[RemoteSession]) -> ListItem:
        return ListItem(Static(self._text(session), markup=False))

    def set_sessions(self, sessions: Optional[List[RemoteSession]], here: str) -> None:
        """None = Server nicht erreichbar (die bisherige Liste bleibt stehen)."""
        if not self.is_mounted:
            self._pending = (sessions, here)
            return
        self._here = here
        if sessions is None:
            message = t("Der Server antwortet gerade nicht.")
            sessions = self._sessions
        elif not sessions:
            message = t(
                "Keine anderen Geräte gefunden. Steuern lassen sich Geräte, auf "
                "denen eine Jellyfin-App mit deinem Konto offen ist."
            )
        else:
            message = ""
        status = self.query_one("#devices-status", Static)
        status.update(message)
        status.display = bool(message)
        self._sessions = sessions
        ids = [None] + [session.id for session in sessions]
        view = self.query_one("#device-list", ListView)
        if ids == self._ids:
            for item, session in zip(view.children, [None] + sessions):
                item.query_one(Static).update(self._text(session))
            return
        old = self._ids[view.index] if view.index is not None and view.index < len(self._ids) else None
        self._ids = ids
        view.clear()
        view.extend([self._item(session) for session in [None] + sessions])
        index = ids.index(old) if old in ids else 0
        self.call_after_refresh(lambda: setattr(view, "index", index))

    def _chosen(self) -> Optional[RemoteSession]:
        index = self.query_one("#device-list", ListView).index or 0
        return self._sessions[index - 1] if 0 < index <= len(self._sessions) else None

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        event.stop()
        self.dismiss(("control", self._chosen()))

    def action_transfer(self) -> None:
        self.dismiss(("transfer", self._chosen()))


class DownloadScreen(ModalScreen[Optional[str]]):
    """Was heruntergeladen werden soll; Ergebnis ist der Schlüssel der Auswahl."""

    AUTO_FOCUS = "#download-list"
    BINDINGS = [
        ("escape", "dismiss(None)", t("Schließen")),
        ("d", "dismiss(None)", t("Schließen")),
    ]

    def __init__(self, choices: List[Tuple[str, str]], folder: str) -> None:
        super().__init__()
        self._choices = choices
        self._folder = folder

    def compose(self) -> ComposeResult:
        with Vertical(id="download"):
            yield Label(t("Herunterladen"), id="download-title")
            yield ListView(
                *(
                    ListItem(Static(Text(label, no_wrap=True, overflow="ellipsis")))
                    for _, label in self._choices
                ),
                id="download-list",
            )
            yield Static(
                t("Ordner: {path}", path=self._folder)
                + "\n"
                + t("Enter = herunterladen, Esc = schließen"),
                id="download-folder",
                markup=False,
            )

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        event.stop()
        index = event.list_view.index
        if index is not None:
            self.dismiss(self._choices[index][0])


class ConfirmScreen(ModalScreen[bool]):
    """Rückfrage vor einem großen Download."""

    AUTO_FOCUS = "#yes"
    BINDINGS = [("escape", "dismiss(False)", t("Abbrechen"))]

    def __init__(self, message: str) -> None:
        super().__init__()
        self._message = message

    def compose(self) -> ComposeResult:
        with Vertical(id="confirm"):
            yield Label(t("Herunterladen"), id="confirm-title")
            yield Static(self._message, id="confirm-text", markup=False)
            with Horizontal(id="confirm-buttons"):
                yield Button(t("Abbrechen"), id="no")
                yield Button(t("Herunterladen"), id="yes", variant="primary")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "yes")


class JellyfinClientLite(App):
    CSS = CSS
    TITLE = NAME
    # Die Befehlspalette (Strg+P) braucht hier niemand, sie nahm nur Platz in
    # der Fußzeile weg und verwirrte eher
    ENABLE_COMMAND_PALETTE = False
    AUTO_FOCUS = "#tracks"
    # Die Fußzeile zeigt nur das Wichtigste, alles andere steht in der Hilfe (?)
    # - mit 15 Einträgen war sie in 80 Spalten abgeschnitten und unübersichtlich.
    BINDINGS = [
        ("space", "toggle_pause", "Play/Pause"),
        ("n", "next_track", t("Weiter")),
        Binding("p", "prev_track", t("Vorheriger Titel"), show=False),
        Binding("left", "seek_back", "-10s", show=False),
        Binding("right", "seek_fwd", "+10s", show=False),
        Binding("r", "reshuffle", t("Neu mischen"), show=False),
        # priority: sonst landet der "/" nach dem Fokuswechsel noch im Suchfeld
        Binding("slash", "search", t("Suche"), priority=True),
        Binding("a", "show_album", "Album", show=False),
        Binding("l", "toggle_lyrics", t("Songtext"), show=False),
        Binding("c", "toggle_cover", "Cover", show=False),
        ("s", "settings", t("Einstellungen")),
        Binding("escape", "close_search", t("Suche schließen"), show=False),
        Binding("plus", "vol_up", t("Lauter"), show=False),
        Binding("=", "vol_up", t("Lauter"), show=False),  # US-Layout
        Binding("-", "vol_down", t("Leiser"), show=False),
        Binding("question_mark", "help", t("Hilfe"), key_display="?"),
        Binding("f1", "help", t("Hilfe"), show=False),
        # In der Fußzeile kein Platz mehr (80 Spalten) - dafür gibt es den
        # Knopf "Gerät: ..." neben der Lautstärke
        Binding("g", "devices", t("Geräte"), show=False),
        Binding("d", "download", t("Herunterladen"), show=False),
        ("q", "quit", t("Beenden")),
    ]

    def __init__(
        self,
        client: JellyfinClient,
        presence: Optional[DiscordPresence] = None,
        config: Optional[dict] = None,
        save_config: Optional[Callable[[], None]] = None,
        reporter: Optional[PlaybackReporter] = None,
        now_playing: Optional[NowPlayingFile] = None,
        remote: Optional[RemoteReceiver] = None,
    ):
        # ansi_color=True: Textual malt keine eigene RGB-Hintergrundfarbe über
        # den Screen, sondern lässt die Standardfarbe (und damit z.B. die
        # Transparenz/Opacity-Einstellung) des Terminals durchscheinen.
        # Ältere Textual-Versionen (<0.80) kennen dieses Argument noch nicht -
        # dann eben ohne (dann bleibt der Hintergrund blickdicht).
        try:
            super().__init__(ansi_color=True)
        except TypeError:
            super().__init__()
        self.client = client
        self.presence = presence
        self.reporter = reporter
        self.now_playing = now_playing  # Titel + Songtextzeile fürs Panel-Widget
        self.remote = remote  # lässt andere Geräte diesen Player fernsteuern
        self.player: Optional[MPVPlayer] = None
        self.queue: List[Track] = []
        self.current_index: int = -1
        self._halted = False  # nach zu vielen Ladefehlern angehalten
        self._crashes: list = []  # Zeitpunkte der letzten mpv-Abstürze
        self._loading = False  # Bibliothek wird gerade geladen
        # Der neue Titel soll nicht am Anfang beginnen (_seek_after_load): bis er
        # geladen ist, läuft dieser Timer, danach geht es an _seek_to weiter
        self._seek_timer = None
        self._seek_to = 0.0
        self._seek_resume = True  # False: inzwischen wurde Pause gedrückt
        self.config = config if config is not None else {}
        self._save_config = save_config
        self.all_tracks: List[Track] = []
        self.shown = self.queue  # was die Tabelle zeigt: die Queue oder Suchtreffer
        self._ordered_shuffle = True
        self.search_active = False  # Queue besteht nur aus Suchtreffern
        self._album_name: Optional[str] = None  # Tabelle zeigt gerade dieses Album
        self._search_timer = None
        self._extras_for = ""  # Titel, für den Cover/Songtext geladen (werden)
        self._covers: dict = {}  # Cover-ID -> fertig gerendertes Bild (None = keins)
        self._lyrics: list = []  # (Startzeit oder None, Text)
        self._lyric_line = -1
        # Titel/Untertitel der eigenen Wiedergabe - steuert die App gerade ein
        # anderes Gerät, zeigt die Anzeige dessen Titel, und diese kommen zurück
        self._local_np = [t("Lade Bibliothek ..."), ""]
        # Überschrift, wenn die Queue von einem anderen Gerät kam ("" = nicht)
        self._remote_queue = ""
        # Fernsteuerung eines anderen Geräts
        self.target: Optional[RemoteSession] = None  # None = dieser PC wird bedient
        self._target_at = 0.0  # wann (monotonic) target.position galt
        self._target_misses = 0  # so oft fehlte das Gerät zuletzt in der Liste
        self._target_sent: List[Track] = []  # zuletzt an das Gerät geschickte Titel
        self._target_busy = False  # ein Befehl ist unterwegs: Abfragen wären veraltet
        self._target_fresh_after = 0.0  # erst danach begonnene Abfragen sind aktuell
        self._polling = False
        self._devices_screen: Optional[DevicesScreen] = None
        self._commands: Optional[CommandQueue] = None
        self.downloader = Downloader(client)
        self._planning = False  # Größe des nächsten Downloads wird gerade abgefragt
        volume = self.config.get("volume")
        # Zuletzt eingestellte Lautstärke, wird beim Beenden gespeichert
        self._volume: Optional[int] = (
            max(0, min(130, int(volume)))
            if isinstance(volume, (int, float)) and not isinstance(volume, bool)
            else None
        )

    @property
    def main(self):
        """Der Hauptbildschirm - auch dann, wenn gerade ein Dialog darüberliegt
        (die Wiedergabe läuft ja weiter und aktualisiert ihre Anzeige)."""
        return self.screen_stack[0]

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Horizontal(id="main"):
            with Vertical(id="list-panel"):
                # disabled, solange es unsichtbar ist: sonst bekäme es den Start-
                # fokus bzw. käme per Tab dran
                search = Input(
                    placeholder=t("Suche in Titel, Interpret, Album ..."),
                    id="search",
                    disabled=True,
                )
                search.border_title = t("Suche")
                search.border_subtitle = t("Enter = zur Liste, Esc = schließen")
                yield search
                table = TrackTable(id="tracks", cursor_type="row")
                table.border_subtitle = t("Klick/Enter = abspielen, d = herunterladen")
                yield table
            with Vertical(id="side"):
                with Vertical(id="queue-panel"):
                    yield Label("Queue", id="queue-label")
                    yield ListView(id="queue-list")
                with VerticalScroll(id="lyrics-panel"):
                    yield Static("", id="lyrics-text", markup=False)
        with Horizontal(id="now-playing"):
            yield CoverArt(id="cover")
            with Vertical(id="np-info"):
                yield Static(t("Lade Bibliothek ..."), id="np-title", markup=False)
                yield Static("", id="np-sub", markup=False)
                yield SeekBar(ACCENT, id="np-progress")
                with Horizontal(id="controls"):
                    yield Control("⏮", "prev_track")
                    yield Control("⏸", "toggle_pause", id="btn-play")
                    yield Control("⏭", "next_track")
                    yield Control(t("⇄ Mischen"), "reshuffle")
                    yield Static(id="controls-spacer")
                    yield Control(self._device_label(), "devices", id="btn-device")
                    yield Control("−", "vol_down")
                    yield VolumeBar(ACCENT)
                    yield Control("+", "vol_up")
        yield Footer()

    def on_mount(self) -> None:
        table = self.main.query_one("#tracks", DataTable)
        table.add_columns(t("Titel"), t("Interpret"), "Album", t("Dauer"))
        self._update_title()
        self.main.query_one("#lyrics-panel").border_title = t("Songtext")
        if self.config.get("show_cover", True) and not cover_supported():
            self.notify(t("Für Cover fehlt Pillow:  pip install pillow"), severity="warning")
        self._apply_view()
        self._np_title(t("Lade Bibliothek ..."))
        self._np_sub(
            t("Kann bei großen Bibliotheken oder über VPN/Tunnel einen Moment dauern.")
        )
        self._start_loading()
        self.set_interval(1.0, self._tick)
        self.set_interval(POLL_INTERVAL, self._poll_sessions)
        self.set_interval(1.0, self._show_download)
        self._apply_remote_setting()

    def _notify_text(self, message: str, **kwargs) -> None:
        """Meldung mit fremdem Text (Gerätename, Pfad, Fehler): eckige Klammern
        darin sind kein Markup - "[/b]" ließe die App sonst abstürzen."""
        try:
            self.notify(message, markup=False, **kwargs)
        except TypeError:  # ältere Textual-Versionen kennen markup noch nicht
            self.notify(escape(message), **kwargs)

    def _np_title(self, text) -> None:
        self._local_np[0] = text
        if self.target is None:
            self.main.query_one("#np-title", Static).update(text)

    def _np_sub(self, text) -> None:
        self._local_np[1] = text
        if self.target is None:
            self.main.query_one("#np-sub", Static).update(text)

    def _start_loading(self) -> None:
        """Lädt die Bibliothek im Hintergrund - nie zweimal gleichzeitig, auch
        wenn r mehrmals gedrückt wird, während der Server noch antwortet."""
        if self._loading:
            return
        self._loading = True
        self.run_worker(self._load_library, thread=True, exit_on_error=False)

    def _load_library(self) -> None:
        try:
            cached = self.client.load_cache()
            if cached:
                # Sofort aus dem Cache loslegen, danach im Hintergrund prüfen, ob
                # sich auf dem Server etwas geändert hat.
                tracks, fetched_at = cached
                self.call_from_thread(self._on_library_loaded, tracks)
                try:
                    if not self.client.library_changed(tracks, fetched_at):
                        return
                    tracks = self.client.fetch_all_tracks()
                except Exception:
                    return  # Server gerade nicht erreichbar -> mit dem Cache weiter
                self.call_from_thread(self._on_library_updated, tracks)
                return
            try:
                tracks = self.client.fetch_all_tracks()
            except Exception as exc:
                self.call_from_thread(self._on_library_error, exc)
                return
            self.call_from_thread(self._on_library_loaded, tracks)
        finally:
            self._loading = False

    def _on_library_error(self, exc: Exception) -> None:
        self._np_title(t("⚠ Bibliothek konnte nicht geladen werden"))
        self._np_sub(
            f"{_error_text(exc)}  —  " + t("[r] zum erneuten Versuch")
        )

    def _on_library_loaded(self, tracks: List[Track]) -> None:
        if not tracks:
            self._np_title(
                t("Keine Titel in der Jellyfin-Bibliothek gefunden.")
            )
            return
        self.all_tracks = tracks
        self._reshuffle(tracks)
        if self.player is None and not self._start_player():
            return
        if self.config.get("autoplay", True):
            self._play_next()
        else:
            self._np_title(
                t("{n} Titel geladen - Leertaste oder Enter zum Abspielen", n=len(tracks))
            )
            self._np_sub("")

    def _start_player(self) -> bool:
        """Startet mpv. Klappt das nicht, steht der Grund in der Anzeige."""
        try:
            self.player = MPVPlayer(replaygain_args(self.config.get("replaygain")))
        except Exception as exc:
            self._np_title(t("⚠ mpv ließ sich nicht starten"))
            self._np_sub(
                f"{exc}  —  " + t("Leertaste für neuen Versuch")
            )
            return False
        self.player.set_http_headers(self.client.stream_headers())
        # Lautstärke vom letzten Mal (bzw. vor einem mpv-Absturz) wiederherstellen
        if self._volume is not None:
            self.player.set_volume(self._volume)
        return True

    def _restart_player(self) -> None:
        """mpv ist abgestürzt oder wurde von außen beendet: neu starten und den
        aktuellen Titel noch einmal spielen - außer es passiert ständig."""
        code, log_path = self.player.exit_code, self.player.LOG_PATH
        self.player.shutdown()
        self.player = None
        now = time.monotonic()
        self._crashes = [c for c in self._crashes if now - c < 60] + [now]
        if len(self._crashes) > MAX_RESTARTS:
            if self.reporter:
                self.reporter.stop()
            self._np_title(t("⚠ mpv stürzt immer wieder ab"))
            self._np_sub(
                t("Details stehen in {path}  —  Leertaste für neuen Versuch", path=log_path)
            )
            return
        self.notify(
            t("mpv wurde unerwartet beendet (Exit-Code {code}) und neu gestartet.", code=code),
            severity="warning",
        )
        if self._start_player() and self.current_index >= 0 and not self._halted:
            self._play_track(self.current_index)

    def _on_library_updated(self, tracks: List[Track]) -> None:
        """Bibliothek hat sich auf dem Server geändert: neue Liste übernehmen,
        ohne den laufenden Titel zu unterbrechen."""
        if not tracks:
            return
        if not self.all_tracks:
            # Die gemerkte Liste war leer (z.B. Platte am Server nicht
            # eingehängt): erst jetzt gibt es etwas zu spielen
            self._on_library_loaded(tracks)
            return
        self.all_tracks = tracks
        if self._halted:
            # Angehalten, weil die alten IDs nicht mehr ladbar waren: mit der
            # neuen Liste gleich weiterspielen
            self._reshuffle(tracks)
            self._play_track(0)
            self.notify(t("Bibliothek aktualisiert: {n} Titel", n=len(tracks)))
            return
        if self.current_index < 0:
            self._reshuffle(tracks)  # es läuft noch nichts (Autoplay aus)
            self.notify(t("Bibliothek aktualisiert: {n} Titel", n=len(tracks)))
            return
        current = self.queue[self.current_index]
        # Wer gerade sucht, tippt sonst ins Leere - und die Tasten lösen etwas aus
        search = self.main.query_one("#search", Input)
        searching = search.has_class("visible")
        self._reshuffle(tracks, first=current, keep_search=searching)
        self.current_index = 0
        self._update_neighbors()
        self._show_current()
        if searching:
            self._apply_search(search.value)
        self.notify(t("Bibliothek aktualisiert: {n} Titel", n=len(tracks)))

    def _reshuffle(
        self,
        tracks: List[Track],
        first: Optional[Track] = None,
        shuffle: Optional[bool] = None,
        keep_search: bool = False,
    ) -> None:
        """Ordnet neu (gemischt oder sortiert, je nach Einstellung) und baut die
        Tabelle in der neuen Reihenfolge auf - sonst passt die markierte Zeile
        nicht mehr zum laufenden Titel. Beendet dabei auch eine Suche."""
        self._ordered_shuffle = (
            self.config.get("start_mode", "shuffle") == "shuffle" if shuffle is None else shuffle
        )
        self.queue = shuffled(tracks) if self._ordered_shuffle else sorted_tracks(tracks)
        if first is not None:
            self.queue = [first] + [track for track in self.queue if track.id != first.id]
        self.current_index = -1
        self.search_active = False
        self._remote_queue = ""
        self._album_name = None
        if not keep_search:
            self._close_search_box()
        self._fill_table(self.queue)

    def _close_search_box(self) -> None:
        search = self.main.query_one("#search", Input)
        if search.value:
            search.value = ""
        search.remove_class("visible")
        search.disabled = True

    def _fill_table(self, tracks: List[Track]) -> None:
        """Zeigt `tracks` in der Tabelle (Queue oder Suchtreffer)."""
        self.shown = tracks
        self._update_title()
        table = self.main.query_one(TrackTable)
        table.clear()
        # Text statt str: DataTable würde str als Markup lesen und z.B.
        # "[feat. Juice WRLD]" verschlucken; "ellipsis" kürzt mit "…".
        for track in tracks:
            table.add_row(
                Text(track.title, overflow="ellipsis"),
                Text(track.artist, overflow="ellipsis"),
                Text(track.album, overflow="ellipsis"),
                track.duration_str,
                key=track.id,
            )
        table.set_wanted_widths(
            [
                typical_width((track.title for track in tracks), t("Titel")),
                typical_width((track.artist for track in tracks), t("Interpret")),
                typical_width((track.album for track in tracks), "Album"),
                max(len(t("Dauer")), max((len(track.duration_str) for track in tracks), default=0)),
            ]
        )

    def _update_title(self) -> None:
        table = self.main.query_one(TrackTable)
        if self._album_name is not None:
            # Text statt str: der Rahmentitel würde str als Markup lesen
            table.border_title = Text(f"Album: {self._album_name} ({len(self.shown)})")
        elif self.shown is not self.queue:
            table.border_title = t("Suche: {n} Treffer", n=len(self.shown))
        elif self._remote_queue:
            table.border_title = Text(f"{self._remote_queue} ({len(self.queue)})")
        elif self.search_active:
            table.border_title = t("Suchtreffer ({n})", n=len(self.queue))
        elif self._ordered_shuffle:
            table.border_title = t("Alle Titel (zufällige Reihenfolge)")
        else:
            table.border_title = t("Alle Titel (sortiert)")

    def _refresh_queue_panel(self) -> None:
        lv = self.main.query_one("#queue-list", ListView)
        lv.clear()
        if self.target is not None:
            upcoming = self._target_upcoming()[:20]
        else:
            upcoming = self.queue[self.current_index + 1 : self.current_index + 21]
        for track in upcoming:
            lv.append(ListItem(Label(f"{track.title} - {track.artist}", markup=False)))

    def _play_track(self, index: int, position: float = 0.0) -> None:
        if not (0 <= index < len(self.queue)) or self.player is None:
            return
        self.current_index = index
        self._halted = False
        track = self.queue[index]
        url = self.client.stream_url(track.id)
        self.player.load(url)
        if self._seek_timer is not None:
            # Der vorige Titel wartete noch pausiert auf seinen Sprung
            self._cancel_seek()
            self.player.play_pause(not self._seek_resume)
        if position > 0:
            self._seek_after_load(url, position)
        self._update_neighbors()
        self._show_current()

    def _seek_after_load(self, url: str, position: float) -> None:
        """Springt an `position`, sobald mpv den Titel geladen hat - vorher geht
        Spulen ins Leere. Bis dahin pausiert, damit der Anfang nicht anklingt."""
        player = self.player
        player.play_pause(True)
        self._seek_to, self._seek_resume = position, True
        deadline = time.monotonic() + 5

        def check() -> None:
            if self.player is not player or not player.alive:
                self._cancel_seek()
                return
            loaded = player.get_property("path") == url and player.duration > 0
            if loaded or time.monotonic() > deadline:
                self._cancel_seek()
                if loaded:
                    player.seek(self._seek_to, relative=False)
                if self._seek_resume:
                    player.play_pause(False)
                self._refresh_status()

        self._seek_timer = self.set_interval(0.1, check)

    def _cancel_seek(self) -> None:
        if self._seek_timer is not None:
            self._seek_timer.stop()
            self._seek_timer = None

    def _update_neighbors(self) -> None:
        if self.player is None:
            return
        i = self.current_index
        prev_url = self.client.stream_url(self.queue[i - 1].id) if i > 0 else None
        next_url = (
            self.client.stream_url(self.queue[i + 1].id)
            if i + 1 < len(self.queue)
            else None
        )
        self.player.set_neighbors(prev_url, next_url)

    def _show_current(self) -> None:
        index = self.current_index
        track = self.queue[index]
        self._np_title(f"♪ {track.title}")
        self._np_sub(
            f"{track.artist} — {track.album}"
        )
        if self.target is not None:
            return  # die Anzeige gehört gerade dem ferngesteuerten Gerät
        if self.shown is self.queue:
            self.main.query_one("#tracks", DataTable).move_cursor(row=index)
        self._refresh_queue_panel()
        self._load_extras()

    def _play_next(self) -> None:
        if self.player is None:
            return
        if self.current_index + 1 >= len(self.queue):
            # Bibliothek durch - neu mischen statt zu stoppen (Endlos-Zufallswiedergabe)
            # Aus der ganzen Bibliothek, nicht aus der Queue: die kann Suchtreffer
            # oder einen inzwischen gelöschten laufenden Titel enthalten
            self._reshuffle(self.all_tracks)
        self._play_track(self.current_index + 1)

    def _play_prev(self) -> None:
        if self.current_index > 0:
            self._play_track(self.current_index - 1)

    def _refresh_status(self) -> None:
        """Zeit, Pause-Knopf und Lautstärke anzeigen - auch wenn sie über
        Medientasten oder das KDE/GNOME-Widget geändert wurden."""
        if self.target is not None:
            self._render_target()
        if self.player is None:
            return
        pos, dur, paused = self.player.position, self.player.duration, self.player.is_paused
        volume = self.player.volume
        if self.target is None:
            self.main.query_one(SeekBar).set_progress(pos, dur)
            self.main.query_one("#btn-play", Control).set_label("▶" if paused else "⏸")
            self.main.query_one(VolumeBar).set_volume(volume)
        if isinstance(volume, (int, float)) and volume > 0:
            self._volume = round(volume)
        if self.presence and self.config.get("discord_presence", True) and self.current_index >= 0:
            self.presence.update(self.queue[self.current_index], pos, dur, paused)
        if self.reporter and self.config.get("report_playback", True) and self.current_index >= 0:
            if self._halted:
                self.reporter.stop()
            else:
                self.reporter.update(
                    self.queue[self.current_index].id, pos, paused,
                    volume=volume if isinstance(volume, (int, float)) else None,
                    muted=bool(self.player.muted),
                )

    def _tick(self) -> None:
        # Beim Abbau sind die Widgets schon weg, der Timer läuft aber noch kurz weiter
        if not self.is_running:
            return
        if self.player is None:
            if self.target is not None:
                self._render_target()
                self._sync_lyrics()
            return
        if not self.player.alive:
            self._restart_player()
            return
        self._refresh_status()
        self._sync_lyrics()
        self._export_now_playing()
        if self._halted:
            return
        if self.player.failures >= MAX_FAILURES:
            self._halt()
            return
        if self.player.is_idle and self.current_index >= 0:
            self._play_next()
            return
        # mpv hat selbst den Titel gewechselt (Titelende oder Weiter/Zurück
        # über Medientasten bzw. KDE/GNOME-Widget) -> Anzeige nachziehen.
        step = self.player.playlist_step()
        if step:
            self.current_index += step
            self._update_neighbors()
            self._show_current()

    def _halt(self) -> None:
        self._cancel_seek()
        self.player.stop()
        self.player.failures = 0
        self._halted = True
        self._refresh_status()
        self._np_title(t("⚠ Server liefert keine Titel"))
        self._np_sub(
            t(
                "{n} Titel hintereinander ließen sich nicht laden. "
                "Wiedergabe angehalten - Leertaste für neuen Versuch.",
                n=MAX_FAILURES,
            )
        )
        # Vielleicht hat der Server die Bibliothek neu eingelesen und die
        # Titel haben neue IDs - dann hilft nur die neue Liste.
        if not self._loading:
            self._loading = True
            self.run_worker(self._recheck_library, thread=True, exit_on_error=False)

    def _recheck_library(self) -> None:
        try:
            cached = self.client.load_cache()
            if not cached or not self.client.library_changed(*cached):
                return
            tracks = self.client.fetch_all_tracks()
        except Exception:
            return  # Server ganz weg -> bleibt angehalten, Leertaste versucht es neu
        finally:
            self._loading = False
        self.call_from_thread(self._on_library_updated, tracks)

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        """Klick (oder Enter) auf einen Titel spielt ihn ab - auf dem
        ferngesteuerten Gerät samt der folgenden Titel der Liste."""
        row = event.cursor_row
        if self.target is not None:
            self._play_on_target(self.shown[row:])
            return
        if self.shown is not self.queue:
            # Treffer angeklickt: ab jetzt laufen die Treffer als Queue
            self.queue = self.shown
            self.search_active = True
            self._remote_queue = ""
            self.current_index = -1
            self._update_title()
        elif row == self.current_index:
            return
        self._play_chosen(row)

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        """Klick (oder Enter) auf einen Titel in der Queue spielt ihn ab."""
        if event.list_view.id != "queue-list" or event.list_view.index is None:
            return
        if self.target is not None:
            self._play_on_target(self._target_upcoming()[event.list_view.index :])
        else:
            self._play_chosen(self.current_index + 1 + event.list_view.index)

    def _play_chosen(self, index: int) -> None:
        """Ausgewählter Titel: läuft auch dann los, wenn vorher pausiert war."""
        self._play_track(index)
        if self.player is not None:
            self.player.play_pause(False)
            self._refresh_status()

    def on_seek_bar_seek(self, event: SeekBar.Seek) -> None:
        if self.target is not None:
            self._remote_seek(event.seconds, relative=False)
        elif self.player:
            self.player.seek(event.seconds, relative=False)
            self._refresh_status()

    def on_volume_bar_changed(self, event: VolumeBar.Changed) -> None:
        if self.target is not None:
            self._remote_volume(level=event.volume)
        elif self.player:
            self.player.set_volume(event.volume)
            self._refresh_status()

    def action_toggle_pause(self) -> None:
        if self.target is not None:
            self._remote_toggle_pause()
        else:
            self._toggle_pause_local()

    def _toggle_pause_local(self) -> None:
        if self.player is None:
            # mpv ließ sich nicht starten oder stürzte zu oft ab: neuer Versuch
            if not self.queue or not self._start_player():
                return
            self._crashes.clear()
            if self.current_index >= 0:
                self._play_track(self.current_index)
                return
        if self._halted and self.current_index >= 0:
            # Nach Ladefehlern angehalten: denselben Titel noch einmal versuchen
            self._play_track(self.current_index)
        elif self.current_index < 0 and self.queue:
            # Autoplay war aus: Leertaste startet bei der markierten Zeile
            table = self.main.query_one(TrackTable)
            self._play_track(table.cursor_row if self.shown is self.queue else 0)
        elif self._seek_timer is not None:
            self._seek_resume = True  # steht nur kurz still, bis der Titel geladen ist
        else:
            self.player.play_pause()
            self._refresh_status()

    def action_next_track(self) -> None:
        if self.target is not None:
            self._remote_playstate("NextTrack")
        else:
            self._play_next()

    def action_prev_track(self) -> None:
        if self.target is not None:
            self._remote_playstate("PreviousTrack")
        else:
            self._play_prev()

    def action_seek_back(self) -> None:
        if self.target is not None:
            self._remote_seek(-10)
        elif self.player:
            self.player.seek(-10)
            self._refresh_status()

    def action_seek_fwd(self) -> None:
        if self.target is not None:
            self._remote_seek(10)
        elif self.player:
            self.player.seek(10)
            self._refresh_status()

    def action_reshuffle(self) -> None:
        if self.target is not None:
            # Frisch gemischt aus der ganzen Bibliothek, gespielt auf dem Gerät
            if self.all_tracks:
                self._play_on_target(shuffled(self.all_tracks))
            return
        if not self.queue:
            # Laden ist vermutlich fehlgeschlagen -> erneut versuchen
            self._start_loading()
            return
        self._reshuffle(self.all_tracks, shuffle=True)
        self._play_next()

    @property
    def show_cover(self) -> bool:
        return bool(self.config.get("show_cover", True)) and cover_supported()

    @property
    def show_lyrics(self) -> bool:
        return bool(self.config.get("show_lyrics", True))

    @property
    def taskbar_lyrics(self) -> bool:
        return self.now_playing is not None and bool(self.config.get("taskbar_lyrics", True))

    def _apply_view(self) -> None:
        """Cover und Songtext je nach Einstellung ein- bzw. ausblenden."""
        if self.now_playing and not self.taskbar_lyrics:
            self.now_playing.clear()
        self.main.query_one("#now-playing").set_class(self.show_cover, "with-cover")
        self.main.query_one("#side").set_class(self.show_lyrics, "with-lyrics")
        self._load_extras(force=True)

    def _toggle_setting(self, key: str) -> None:
        self.config[key] = not self.config.get(key, True)
        try:
            if self._save_config:
                self._save_config()
        except OSError as exc:
            self._notify_text(t("Speichern fehlgeschlagen: {error}", error=exc), severity="error")
        self._apply_view()

    def action_toggle_lyrics(self) -> None:
        if not isinstance(self.screen, ModalScreen):
            self._toggle_setting("show_lyrics")

    def action_toggle_cover(self) -> None:
        if isinstance(self.screen, ModalScreen):
            return
        if not cover_supported():
            self.notify(t("Für Cover fehlt Pillow:  pip install pillow"), severity="warning")
            return
        self._toggle_setting("show_cover")

    def _shown_track(self) -> Optional[Track]:
        """Der Titel in der Anzeige: der des ferngesteuerten Geräts oder der eigene."""
        if self.target is not None:
            return self.target.track
        if 0 <= self.current_index < len(self.queue):
            return self.queue[self.current_index]
        return None

    def _load_extras(self, force: bool = False) -> None:
        """Cover und Songtext des angezeigten Titels holen (nur was sichtbar ist)."""
        track = self._shown_track()
        if track is None:
            if self.target is not None:
                self._extras_for = ""
                self._lyrics, self._lyric_line = [], -1
                if self.show_lyrics:
                    self._show_lyrics_text("")
                if self.show_cover:
                    self.main.query_one(CoverArt).set_art(None)
            return
        if track.id == self._extras_for and not force:
            return
        self._extras_for = track.id
        self._lyrics, self._lyric_line = [], -1
        if self.show_lyrics:
            self._show_lyrics_text(t("Lade Songtext ..."))
        if self.show_lyrics or self.taskbar_lyrics:
            self.run_worker(
                lambda: self._fetch_lyrics(track), thread=True, exit_on_error=False,
                group="lyrics", exclusive=True,
            )
        if (
            self.taskbar_lyrics
            and self.target is None  # das Panel zeigt immer die eigene Wiedergabe
            and track.cover_id != self.now_playing.cover_for
        ):
            # Größer als im Terminal: fürs Popup des Panel-Widgets
            self.run_worker(
                lambda: self._fetch_panel_cover(track), thread=True, exit_on_error=False,
                group="panel-cover", exclusive=True,
            )
        if self.show_cover:
            cover_id = track.cover_id
            if cover_id in self._covers:
                self.main.query_one(CoverArt).set_art(self._covers[cover_id])
            else:
                self.main.query_one(CoverArt).set_art(None)
                if not cover_id:
                    return
                self.run_worker(
                    lambda: self._fetch_cover(track, cover_id), thread=True,
                    exit_on_error=False, group="cover", exclusive=True,
                )

    def _is_current(self, track: Track) -> bool:
        shown = self._shown_track()
        return shown is not None and shown.id == track.id

    def _fetch_cover(self, track: Track, cover_id: str) -> None:
        try:
            data = self.client.fetch_cover(cover_id)
        except Exception:
            return  # dann eben ohne Cover
        art = render_cover(data) if data else None
        self.call_from_thread(self._on_cover, track, cover_id, art)

    def _on_cover(self, track: Track, cover_id: str, art) -> None:
        if len(self._covers) >= 16:
            self._covers.pop(next(iter(self._covers)))
        self._covers[cover_id] = art
        if self._is_current(track):
            self.main.query_one(CoverArt).set_art(art)

    def _fetch_panel_cover(self, track: Track) -> None:
        data = None
        if track.cover_id:
            try:
                data = self.client.fetch_cover(track.cover_id, size=COVER_SIZE)
            except Exception:
                return  # beim nächsten Titel wieder versuchen
        self.call_from_thread(self._on_panel_cover, track, data)

    def _on_panel_cover(self, track: Track, data) -> None:
        if self.taskbar_lyrics and self.target is None and self._is_current(track):
            self.now_playing.set_cover(track.cover_id, data)
            self._export_now_playing()

    def _fetch_lyrics(self, track: Track) -> None:
        try:
            lines = self.client.fetch_lyrics(track.id)
        except Exception:
            lines = []
        self.call_from_thread(self._on_lyrics, track, lines)

    def _on_lyrics(self, track: Track, lines: list) -> None:
        if not self._is_current(track):
            return
        self._lyrics, self._lyric_line = lines, -1
        if self.taskbar_lyrics and self.target is None:
            self.now_playing.set_lyrics(track.id, lines)
        if self.show_lyrics:
            if lines:
                self._render_lyrics()
            else:
                self._show_lyrics_text(t("Kein Songtext vorhanden."))
        self._sync_lyrics()
        self._export_now_playing()

    def _show_lyrics_text(self, message: str) -> None:
        self.main.query_one("#lyrics-text", Static).update(Text(message, style="dim"))

    def _render_lyrics(self) -> None:
        text = Text()
        for i, (_, line) in enumerate(self._lyrics):
            if i:
                text.append("\n")
            text.append(line, style=f"bold {ACCENT}" if i == self._lyric_line else "")
        self.main.query_one("#lyrics-text", Static).update(text)

    def _sync_lyrics(self) -> None:
        """Bei zeitgenau hinterlegtem Songtext die aktuelle Zeile hervorheben
        und in den sichtbaren Bereich scrollen."""
        if not self._lyrics or (self.player is None and self.target is None):
            return
        if any(start is None for start, _ in self._lyrics):
            return
        pos = self._target_position()[0] if self.target is not None else self.player.position
        line = -1
        for i, (start, _) in enumerate(self._lyrics):
            if start <= pos:
                line = i
            else:
                break
        if line != self._lyric_line:
            self._lyric_line = line
            if self.show_lyrics:
                self._render_lyrics()
                panel = self.main.query_one("#lyrics-panel", VerticalScroll)
                panel.scroll_to(y=max(0, line - panel.size.height // 2), animate=False)

    def _export_now_playing(self) -> None:
        """Titel, Songtextzeile und Position fürs Panel-Widget hinterlegen."""
        if not self.taskbar_lyrics:
            return
        if self.player is None or self._halted or not 0 <= self.current_index < len(self.queue):
            self.now_playing.clear()
            return
        track = self.queue[self.current_index]
        line = None  # kein zeitgenauer Songtext (oder noch nicht geladen)
        if track.id == self._extras_for and self._lyrics and all(
            start is not None for start, _ in self._lyrics
        ):
            line = self._lyrics[self._lyric_line][1] if self._lyric_line >= 0 else ""
        mpv_pid = getattr(self.player, "pid", None)
        self.now_playing.update(
            track.title, track.artist, line, self.player.is_paused,
            track_id=track.id,
            album=track.album,
            index=self._lyric_line if line is not None else -1,
            position=self.player.position,
            duration=self.player.duration or track.duration_seconds,
            mpv_pid=mpv_pid if isinstance(mpv_pid, int) else None,
        )

    def action_search(self) -> None:
        if not self.all_tracks or isinstance(self.screen, ModalScreen):
            return
        search = self.main.query_one("#search", Input)
        if self.focused is search:
            raise SkipAction()  # "/" im Suchfeld ist ein normales Zeichen
        search.disabled = False
        search.add_class("visible")
        search.focus()

    def action_show_album(self) -> None:
        """Zeigt das Album des markierten Titels, in Titelreihenfolge. Spielen
        klappt wie bei Suchtreffern, Esc führt zurück zur ganzen Bibliothek."""
        if not self.shown or isinstance(self.screen, ModalScreen):
            return
        table = self.main.query_one(TrackTable)
        track = self.shown[table.cursor_row]
        if not track.album:
            self.notify(t("Dieser Titel gehört zu keinem Album."))
            return
        # Eine noch ausstehende Suche überschriebe sonst gleich die Album-Ansicht
        if self._search_timer is not None:
            self._search_timer.stop()
        # Der markierte Titel kann in all_tracks fehlen (auf dem Server gelöscht
        # oder neue ID, läuft aber noch) - er gehört trotzdem in sein Album
        others = [hit for hit in self.all_tracks if hit.id != track.id]
        hits = album_tracks(others + [track], track)
        self._album_name = track.album
        self._fill_table(hits)
        table.move_cursor(row=next(i for i, hit in enumerate(hits) if hit.id == track.id))

    def action_close_search(self) -> None:
        search = self.main.query_one("#search", Input)
        if not search.has_class("visible") and self._album_name is None:
            return
        if self._search_timer is not None:
            self._search_timer.stop()
        search.value = ""
        search.remove_class("visible")
        search.disabled = True
        self._end_search()
        self.main.query_one(TrackTable).focus()

    def on_input_changed(self, event: Input.Changed) -> None:
        # Kurz warten, damit nicht jeder Tastenanschlag 3000 Zeilen neu aufbaut
        if self._search_timer is not None:
            self._search_timer.stop()
        self._search_timer = self.set_timer(0.2, lambda: self._apply_search(event.value))

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.main.query_one(TrackTable).focus()

    def _apply_search(self, text: str) -> None:
        words = text.casefold().split()
        if not words:
            self._end_search()
            return
        hits = [
            track
            for track in self.all_tracks
            if all(w in f"{track.title} {track.artist} {track.album}".casefold() for w in words)
        ]
        self._album_name = None
        self._fill_table(hits)

    def _end_search(self) -> None:
        """Suche beendet: Tabelle zeigt wieder die ganze Queue. Lief ein Treffer,
        wird die Bibliothek mit ihm als erstem Titel neu geordnet."""
        self._album_name = None
        if self.search_active:
            current = self.queue[self.current_index] if self.current_index >= 0 else None
            self._reshuffle(self.all_tracks, first=current)
            if current is not None:
                self.current_index = 0
                self._update_neighbors()
                self._show_current()
        elif self.shown is not self.queue:
            self._fill_table(self.queue)
            if self.current_index >= 0:
                self.main.query_one(TrackTable).move_cursor(row=self.current_index)

    def action_settings(self) -> None:
        if isinstance(self.screen, ModalScreen):
            return
        current = {
            "autoplay": self.config.get("autoplay", True),
            "show_cover": self.config.get("show_cover", True),
            "show_lyrics": self.config.get("show_lyrics", True),
            "report_playback": self.config.get("report_playback", True),
            # Etwas anderes aus der Datei gilt als sortiert (_reshuffle) - die
            # Auswahlliste nähme es nicht an
            "start_mode": "shuffle" if self.config.get("start_mode", "shuffle") == "shuffle" else "sorted",
            "language": self.config.get("language") if self.config.get("language") in ("de", "en") else "auto",
        }
        if self.presence:
            current["discord_presence"] = self.config.get("discord_presence", True)
        if self.now_playing:
            current["taskbar_lyrics"] = self.config.get("taskbar_lyrics", True)
        if self.remote:
            current["remote_control"] = self.config.get("remote_control", True)

        def done(result: Optional[dict]) -> None:
            if result is None:
                return
            self.config.update(result)
            # Vor dem Speichern: die Anzeige verschwindet auch, wenn das fehlschlägt
            if self.presence and not self.config.get("discord_presence", True):
                self.presence.clear()
            if self.reporter and not self.config.get("report_playback", True):
                self.reporter.stop()
            self._apply_remote_setting()
            try:
                if self._save_config:
                    self._save_config()
            except OSError as exc:
                self._notify_text(t("Speichern fehlgeschlagen: {error}", error=exc), severity="error")
                return
            self._apply_view()
            self.notify(t("Gespeichert (Autoplay, Reihenfolge und Sprache gelten ab dem nächsten Start)."))

        self.push_screen(SettingsScreen(current), done)

    def action_vol_up(self) -> None:
        if self.target is not None:
            self._remote_volume(delta=5)
        elif self.player:
            self.player.change_volume(5)
            self._refresh_status()

    def action_vol_down(self) -> None:
        if self.target is not None:
            self._remote_volume(delta=-5)
        elif self.player:
            self.player.change_volume(-5)
            self._refresh_status()

    # --- Fernsteuerung: dieser Player wird von einem anderen Gerät gesteuert ---

    def _apply_remote_setting(self) -> None:
        """Verbindung für die Fernsteuerung öffnen oder schließen (Einstellung)."""
        if self.remote is None:
            return
        if self.config.get("remote_control", True):
            self.remote.start(self._remote_from_thread)
        elif self.remote.running:
            self.remote.stop(wait=False)

    def _remote_from_thread(self, kind: str, data: dict) -> None:
        try:
            self.call_from_thread(self._on_remote_command, kind, data)
        except Exception:
            pass  # App wird gerade beendet

    def _on_remote_command(self, kind: str, data: dict) -> None:
        if not self.is_running:
            return
        if kind == "Play":
            self._handle_play(data)
        elif kind == "Playstate":
            self._handle_playstate(data.get("Command"), data.get("SeekPositionTicks"))
        elif kind == "GeneralCommand":
            self._handle_general(data.get("Name"), data.get("Arguments") or {})

    def _handle_play(self, data: dict) -> None:
        ids = [i for i in data.get("ItemIds") or [] if isinstance(i, str) and i]
        if not ids:
            return
        command = data.get("PlayCommand") or "PlayNow"
        start = data.get("StartIndex") or 0
        start_id = ids[start] if isinstance(start, int) and 0 <= start < len(ids) else ids[0]
        ticks = data.get("StartPositionTicks") or 0
        position = ticks / 10_000_000 if isinstance(ticks, (int, float)) else 0.0
        known = {track.id: track for track in self.all_tracks}
        missing = [i for i in ids if i not in known]
        if not missing:
            self._apply_play([known[i] for i in ids], ids.index(start_id), position, command)
            return

        def fetch() -> None:
            # Titel, die nicht in der eigenen Liste stehen (gerade erst
            # hinzugefügt oder aus einer anderen Bibliothek)
            try:
                found = {**known, **self.client.fetch_tracks(missing)}
            except Exception:
                found = known
            tracks = [found[i] for i in ids if i in found]
            # Fehlt der Starttitel, geht es mit dem nächsten vorhandenen los
            after = ids[ids.index(start_id) :]
            first = next((i for i in after if i in found), None)
            index = [track.id for track in tracks].index(first) if first else 0
            self.call_from_thread(self._apply_play, tracks, index, position, command)

        self.run_worker(fetch, thread=True, exit_on_error=False)

    def _apply_play(self, tracks: List[Track], start: int, position: float, command: str) -> None:
        if not tracks:
            self.notify(t("Die geschickten Titel gibt es hier nicht."), severity="warning")
            return
        if command in ("PlayNext", "PlayLast") and self.current_index >= 0 and self.player:
            self._enqueue(tracks, after_current=command == "PlayNext")
            return
        if command == "PlayShuffle":
            tracks, start = shuffled(tracks), 0
        self._play_list(tracks, start, position, t("Von einem anderen Gerät gestartet"))

    def _enqueue(self, tracks: List[Track], after_current: bool) -> None:
        """Titel hinter den laufenden (oder ans Ende) stellen. Stehen sie schon
        in der Queue, rücken sie an die neue Stelle - die Tabelle verträgt
        keinen Titel doppelt."""
        current = self.queue[self.current_index]
        tracks = [track for track in _unique(tracks) if track.id != current.id]
        if not tracks:
            return
        moved = {track.id for track in tracks}
        before = [track for track in self.queue[: self.current_index] if track.id not in moved]
        after = [track for track in self.queue[self.current_index + 1 :] if track.id not in moved]
        shown = self.shown is self.queue
        self.queue = before + [current] + (tracks + after if after_current else after + tracks)
        self.current_index = len(before)
        if shown:
            self._fill_table(self.queue)
            if self.target is None:
                self.main.query_one(TrackTable).move_cursor(row=self.current_index)
        self._update_title()
        self._update_neighbors()
        self._refresh_queue_panel()
        self.notify(t("{n} Titel zur Queue hinzugefügt", n=len(tracks)))

    def _play_list(
        self, tracks: List[Track], start: int = 0, position: float = 0.0, label: str = ""
    ) -> None:
        """Spielt `tracks` als neue Queue ab Titel `start` und `position` (s).
        `label` steht über der Liste."""
        if self.player is None and not self._start_player():
            return
        first = tracks[max(0, min(start, len(tracks) - 1))].id
        self.queue = _unique(tracks)
        self.current_index = -1
        self.search_active = False
        self._remote_queue = label
        self._album_name = None
        self._close_search_box()
        self._fill_table(self.queue)
        self._play_track([track.id for track in self.queue].index(first), position)
        if position <= 0:
            # mpv bleibt beim Titelwechsel pausiert, wenn es vorher pausiert war
            self.player.play_pause(False)
        self._refresh_status()

    def _handle_playstate(self, command, ticks=None) -> None:
        if self.player is None and command not in ("Unpause", "PlayPause"):
            return
        if command == "PlayPause":
            self._toggle_pause_local()
        elif command == "Unpause":
            if (
                self.player is None
                or self.current_index < 0
                or self._halted
                or self.player.is_paused
            ):
                self._toggle_pause_local()
        elif command in ("Pause", "Stop"):
            # Stop hält nur an: der Player bleibt bereit, Leertaste spielt weiter
            if not self._halted:
                self._seek_resume = False
                self.player.play_pause(True)
        elif command == "NextTrack":
            self._play_next()
        elif command == "PreviousTrack":
            self._play_prev()
        elif command == "Seek" and isinstance(ticks, (int, float)):
            self._seek_to = max(0.0, ticks / 10_000_000)
            if self._seek_timer is None:
                self.player.seek(self._seek_to, relative=False)
        elif command == "Rewind":
            self.player.seek(-10)
        elif command == "FastForward":
            self.player.seek(10)
        self._refresh_status()

    def _handle_general(self, name, args: dict) -> None:
        if name == "DisplayMessage":
            text = _clean(args.get("Text"))
            if text:
                timeout = args.get("TimeoutMs")
                try:
                    seconds = min(30.0, max(2.0, float(timeout) / 1000)) if timeout else 6.0
                except (TypeError, ValueError):
                    seconds = 6.0
                self._notify_text(text, title=_clean(args.get("Header")), timeout=seconds)
            return
        if self.player is None:
            return
        if name == "SetVolume":
            try:
                self.player.set_volume(max(0, min(100, round(float(args.get("Volume"))))))
            except (TypeError, ValueError):
                return
        elif name in ("VolumeUp", "VolumeDown"):
            self.player.change_volume(5 if name == "VolumeUp" else -5)
        elif name in ("Mute", "Unmute", "ToggleMute"):
            self.player.set_mute({"Mute": True, "Unmute": False}.get(name))
        else:
            return
        self._refresh_status()

    # --- Fernsteuerung: dieser Player steuert ein anderes Gerät ---

    def _device_label(self) -> str:
        if self.target is None:
            return t("Gerät: hier")
        name = self.target.label
        return t("Gerät: {name}", name=name if len(name) <= 16 else name[:15] + "…")

    def _here_line(self) -> str:
        if self.player is None or self.current_index < 0 or self._halted:
            return describe_playing(None, False)
        return describe_playing(self.queue[self.current_index], self.player.is_paused)

    def action_devices(self) -> None:
        if isinstance(self.screen, ModalScreen):
            return
        screen = DevicesScreen(
            self._here_line(), self.target.id if self.target else None, self._poll_sessions
        )
        self._devices_screen = screen

        def done(result) -> None:
            self._devices_screen = None
            if not result:
                return
            kind, session = result
            if kind == "transfer":
                self._transfer(session)
            else:
                self._control(session)

        self.push_screen(screen, done)

    def _control(self, session: Optional[RemoteSession]) -> None:
        """Ab jetzt `session` steuern (None = wieder diesen PC)."""
        if session is None:
            if self.target is None:
                return
            self.target = None
            self._target_sent = []
            self._show_local_mode()
            return
        if self.target is None or self.target.device_id != session.device_id:
            self._target_sent = []
        self.target = session
        self._target_at = time.monotonic()
        self._target_misses = 0
        self._target_busy = False
        self._show_target_mode()

    def _show_target_mode(self) -> None:
        self.main.query_one("#now-playing").border_title = Text(
            t("Fernsteuerung: {device}", device=self.target.label)
        )
        self.main.query_one(TrackTable).border_subtitle = Text(
            t("Klick oder Enter = auf {device} abspielen", device=self.target.label)
        )
        self.main.query_one("#btn-device", Control).set_label(self._device_label())
        self._render_target()
        self._refresh_queue_panel()
        self._load_extras(force=True)

    def _show_local_mode(self) -> None:
        self.main.query_one("#now-playing").border_title = ""
        self.main.query_one(TrackTable).border_subtitle = t("Klick/Enter = abspielen, d = herunterladen")
        self.main.query_one("#btn-device", Control).set_label(self._device_label())
        self.main.query_one("#np-title", Static).update(self._local_np[0])
        self.main.query_one("#np-sub", Static).update(self._local_np[1])
        if self.player is None:
            self.main.query_one(SeekBar).set_progress(0, 0)
        if 0 <= self.current_index < len(self.queue) and self.shown is self.queue:
            self.main.query_one(TrackTable).move_cursor(row=self.current_index)
        self._refresh_queue_panel()
        self._refresh_status()
        self._load_extras(force=True)

    def _transfer(self, dest: Optional[RemoteSession]) -> None:
        """Was gerade läuft (hier oder auf dem gesteuerten Gerät) auf `dest`
        weiterspielen - an derselben Stelle - und die Quelle anhalten."""
        source = self.target
        if (source is None and dest is None) or (source and dest and source.id == dest.id):
            self._control(dest)
            return
        tracks, position = self._playing_now()
        if not tracks:
            self.notify(t("Gerade läuft nichts, das sich mitnehmen ließe."))
            self._control(dest)
            return
        if source is None and self.player:
            self.player.play_pause(True)
            self._refresh_status()
        if dest is None:
            source_id = source.id
            self._send(lambda: self.client.send_playstate(source_id, "Pause"))
            self._control(None)
            self._play_list(tracks, 0, position, t("Von {device} übernommen", device=source.label))
            self.notify(t("Wiedergabe läuft jetzt hier."))
            return
        self._control(dest)
        self._play_on_target(tracks, position)
        if source is not None:
            source_id = source.id
            self._send(lambda: self.client.send_playstate(source_id, "Pause"))
        self._notify_text(t("Wiedergabe läuft jetzt auf {device}.", device=dest.label))

    def _playing_now(self) -> Tuple[List[Track], float]:
        """Laufender Titel samt der folgenden und die Position - von hier oder
        vom gesteuerten Gerät."""
        if self.target is None:
            if self.player is None or self.current_index < 0 or self._halted:
                return [], 0.0
            end = self.current_index + MAX_REMOTE_TRACKS
            return self.queue[self.current_index : end], self.player.position
        if self.target.track is None:
            return [], 0.0
        tracks = [self.target.track] + self._target_upcoming()
        return tracks[:MAX_REMOTE_TRACKS], self._target_position()[0]

    def _poll_sessions(self) -> None:
        """Fragt die Geräte ab, solange eins gesteuert wird oder die Liste offen ist."""
        if self._polling or (self.target is None and self._devices_screen is None):
            return
        self._polling = True
        started = time.monotonic()

        def fetch() -> None:
            try:
                sessions = self.client.remote_sessions()
            except Exception:
                sessions = None
            try:
                self.call_from_thread(self._on_sessions, sessions, started)
            except Exception:
                self._polling = False

        self.run_worker(fetch, thread=True, exit_on_error=False)

    def _on_sessions(self, sessions: Optional[List[RemoteSession]], started: float) -> None:
        self._polling = False
        if not self.is_running:
            return
        if self._devices_screen is not None:
            self._devices_screen.set_sessions(sessions, self._here_line())
        if self.target is None:
            return
        found = None
        for session in sessions or []:
            if session.id == self.target.id:
                found = session
                break
        # Nach einem Neustart der App hat das Gerät eine neue Sitzung, aber
        # dieselbe Geräte-ID
        found = found or next(
            (s for s in sessions or [] if s.device_id and s.device_id == self.target.device_id), None
        )
        if found is None:
            self._target_misses += 1
            if self._target_misses >= MAX_TARGET_MISSES:
                self._notify_text(
                    t("{device} ist nicht mehr erreichbar.", device=self.target.label),
                    severity="warning",
                )
                self._control(None)
            return
        self._target_misses = 0
        if self._target_busy or started < self._target_fresh_after:
            # Abfrage lief schon, bevor der letzte Befehl ankam - die eigene
            # Vorhersage ist aktueller
            found.track, found.position, found.paused = (
                self.target.track, *self._target_position_now()
            )
            found.volume, found.muted = self.target.volume, self.target.muted
        else:
            self._target_at = time.monotonic()
        changed = (found.track.id if found.track else "") != self._extras_for
        self.target = found
        self._render_target()
        if changed:
            self._refresh_queue_panel()
            self._load_extras()

    def _target_position_now(self) -> Tuple[float, bool]:
        position = self._target_position()[0]
        self._target_at = time.monotonic()
        return position, self.target.paused

    def _target_position(self) -> Tuple[float, float]:
        """(Position, Dauer) auf dem gesteuerten Gerät, zwischen zwei Abfragen
        selbst weitergezählt."""
        target = self.target
        if target is None or target.track is None:
            return 0.0, 0.0
        duration = target.track.duration_seconds
        position = target.position
        if not target.paused:
            position += time.monotonic() - self._target_at
        return (min(position, duration) if duration else position), duration

    def _target_upcoming(self) -> List[Track]:
        """Was nach dem laufenden Titel des Geräts kommt - bekannt nur, wenn die
        Titel von hier geschickt wurden (Jellyfin gibt die Queue nicht weiter)."""
        target = self.target
        if target is None or target.track is None:
            return []
        ids = [track.id for track in self._target_sent]
        if target.track.id not in ids:
            return []
        return self._target_sent[ids.index(target.track.id) + 1 :]

    def _render_target(self) -> None:
        target = self.target
        if target is None:
            return
        position, duration = self._target_position()
        if target.track:
            title = f"♪ {target.track.title}"
            sub = f"{target.track.artist} — {target.track.album}"
        else:
            title = t("Auf {device} läuft gerade nichts.", device=target.label)
            sub = t("Titel auswählen (Enter), um ihn dort abzuspielen.")
        self.main.query_one("#np-title", Static).update(title)
        self.main.query_one("#np-sub", Static).update(sub)
        self.main.query_one(SeekBar).set_progress(position, duration)
        self.main.query_one("#btn-play", Control).set_label(
            "▶" if target.paused or not target.track else "⏸"
        )
        volume = 100 if target.volume is None else target.volume
        self.main.query_one(VolumeBar).set_volume(0 if target.muted else volume)

    def _send(self, call: Callable[[], None]) -> None:
        """Befehl an das gesteuerte Gerät, im Hintergrund und in Reihenfolge."""
        if self._commands is None:
            self._commands = CommandQueue(self._on_send_error, self._on_send_done)
        self._target_busy = True
        self._commands.put(call)

    def _on_send_error(self, exc: Exception) -> None:
        try:
            self.call_from_thread(self._send_finished, exc)
        except Exception:
            pass

    def _on_send_done(self) -> None:
        try:
            self.call_from_thread(self._send_finished, None)
        except Exception:
            pass

    def _send_finished(self, error: Optional[Exception]) -> None:
        self._target_busy = False
        # Das Gerät braucht einen Moment, bis es den neuen Stand gemeldet hat
        self._target_fresh_after = time.monotonic() + 0.4
        if error is not None:
            self._notify_text(
                t("Befehl kam nicht an: {error}", error=_error_text(error)), severity="warning"
            )
        if self.is_running:
            self.set_timer(0.6, self._poll_sessions)

    def _play_on_target(self, tracks: List[Track], position: float = 0.0) -> None:
        """Lässt das gesteuerte Gerät `tracks` ab dem ersten spielen."""
        target = self.target
        if target is None or not tracks:
            return
        tracks = list(tracks[:MAX_REMOTE_TRACKS])
        ids = [track.id for track in tracks]
        session_id = target.id
        self._send(lambda: self.client.send_play(session_id, ids, position=position))
        self._target_sent = tracks
        target.track, target.position, target.paused = tracks[0], position, False
        self._target_at = time.monotonic()
        self._render_target()
        self._refresh_queue_panel()
        self._load_extras()

    def _remote_toggle_pause(self) -> None:
        target = self.target
        if target.track is None:
            # Dort läuft nichts: wie hier mit dem markierten Titel anfangen
            row = self.main.query_one(TrackTable).cursor_row
            self._play_on_target(self.shown[row:] if self.shown else [])
            return
        target.position = self._target_position()[0]
        target.paused = not target.paused
        self._target_at = time.monotonic()
        self._remote_playstate("Pause" if target.paused else "Unpause")
        self._render_target()

    def _remote_playstate(self, command: str, position: Optional[float] = None) -> None:
        session_id = self.target.id
        self._send(lambda: self.client.send_playstate(session_id, command, position))

    def _remote_seek(self, seconds: float, relative: bool = True) -> None:
        target = self.target
        if target.track is None:
            return
        position, duration = self._target_position()
        position = position + seconds if relative else seconds
        position = max(0.0, min(position, duration - 1) if duration else position)
        target.position = position
        self._target_at = time.monotonic()
        self._remote_playstate("Seek", position)
        self._render_target()

    def _remote_volume(self, level: Optional[int] = None, delta: int = 0) -> None:
        target = self.target
        current = 100 if target.volume is None else target.volume
        volume = max(0, min(100, current + delta if level is None else level))
        target.volume, target.muted = volume, False
        session_id = target.id
        self._send(lambda: self.client.send_volume(session_id, volume))
        self._render_target()

    # --- Herunterladen ---

    def action_download(self) -> None:
        if not self.all_tracks or isinstance(self.screen, ModalScreen):
            return
        choices: List[Tuple[str, str]] = []
        lists: dict = {}

        def offer(key: str, label: str, tracks: List[Track]) -> None:
            choices.append((key, label))
            lists[key] = tracks

        row = self.main.query_one(TrackTable).cursor_row
        if 0 <= row < len(self.shown):
            track = self.shown[row]
            offer("track", t("Titel: {name}", name=f"{track.title} – {track.artist}"), [track])
            if track.album:
                others = [hit for hit in self.all_tracks if hit.id != track.id]
                hits = album_tracks(others + [track], track)
                offer("album", f"Album: {track.album} ({len(hits)})", hits)
        # Suchtreffer oder von einem anderen Gerät geschickte Titel
        if self.shown and self._album_name is None and len(self.shown) < len(self.all_tracks):
            shown = list(self.shown)
            offer("shown", t("Alle Titel in der Liste ({n})", n=len(shown)), shown)
        everything = sorted_tracks(self.all_tracks)
        offer("all", t("Ganze Bibliothek ({n} Titel)", n=len(everything)), everything)
        status = self.downloader.status
        if status:
            choices.append(
                ("cancel", t("Download abbrechen ({done}/{total})", done=status.done, total=status.total))
            )
        folder = target_dir(self.config.get("download_dir"))

        def done(key: Optional[str]) -> None:
            if key == "cancel":
                self.downloader.cancel()
            elif key is not None:
                self._plan_download(lists[key], folder)

        self.push_screen(DownloadScreen(choices, str(folder)), done)

    def _plan_download(self, tracks: List[Track], folder) -> None:
        if self._planning:
            self.notify(t("Der letzte Download wird noch vorbereitet."))
            return
        self._planning = True
        if len(tracks) > 100:
            self.notify(t("Frage die Dateigrößen ab ..."))
        library = self.all_tracks

        def work() -> None:
            try:
                plan, error = make_plan(self.client, tracks, library, folder), None
            except Exception as exc:
                plan, error = None, exc
            try:
                self.call_from_thread(self._on_download_plan, plan, error)
            except Exception:
                pass  # App wird gerade beendet

        self.run_worker(work, thread=True, exit_on_error=False)

    def _on_download_plan(self, plan: Optional[Plan], error: Optional[Exception]) -> None:
        self._planning = False
        if plan is None:
            self._download_failed(error)
            return
        if plan.missing:
            self.notify(
                t("{n} Titel gibt es auf dem Server nicht mehr.", n=plan.missing), severity="warning"
            )
        if not plan.items:
            if plan.present:
                self.notify(t("Schon heruntergeladen."))
            return
        # Was schon in der Warteschlange steht, braucht den Platz nicht zweimal
        new = self.downloader.not_queued(plan.items)
        if not new:
            self._start_download(plan)  # meldet nur, dass alles schon läuft
            return
        plan.items = new
        if plan.size + self.downloader.pending_bytes > plan.free:
            self.notify(
                t(
                    "Zu wenig Platz: {size} nötig, {free} frei.",
                    size=fmt_size(plan.size + self.downloader.pending_bytes),
                    free=fmt_size(plan.free),
                ),
                severity="error",
                timeout=10,
            )
            return
        if plan.size < CONFIRM_DOWNLOAD:
            self._start_download(plan)
            return
        message = t(
            "{n} Titel, {size} ({free} frei)",
            n=len(plan.items), size=fmt_size(plan.size), free=fmt_size(plan.free),
        )
        if plan.present:
            message += "\n" + t("{n} Titel sind schon da und werden übersprungen.", n=plan.present)
        message += "\n" + t("Ordner: {path}", path=plan.folder)
        self.push_screen(ConfirmScreen(message), lambda ok: self._start_download(plan) if ok else None)

    def _start_download(self, plan: Plan) -> None:
        added = self.downloader.add(plan)
        if added is None:
            self.notify(t("Der letzte Download wird noch abgebrochen. Gleich noch einmal versuchen."))
        elif added:
            self.notify(t("Lade {n} Titel herunter ...", n=added))
        else:
            self.notify(t("Wird schon heruntergeladen."))
        self._show_download()

    def _show_download(self) -> None:
        """Fortschritt oben in der Titelzeile, am Ende eine Meldung."""
        if not self.is_running:
            return
        status = self.downloader.status
        self.sub_title = f"⬇ {status.done}/{status.total} · {status.percent} %" if status else ""
        result = self.downloader.take_result()
        if result:
            self._on_download_result(result)

    def _on_download_result(self, result: Result) -> None:
        if result.saved:
            self._notify_text(
                t("{n} Titel heruntergeladen nach {path}", n=result.saved, path=result.folder),
                timeout=10,
            )
        if result.cancelled:
            self.notify(t("Download abgebrochen."))
        elif result.aborted:
            self._download_failed(result.error)
        elif result.failed:
            self._notify_text(
                t(
                    "{n} Titel ließen sich nicht herunterladen: {error}",
                    n=result.failed, error=_error_text(result.error),
                ),
                severity="warning",
                timeout=10,
            )

    def _download_failed(self, error: Optional[Exception]) -> None:
        response = getattr(error, "response", None)
        if isinstance(error, requests.HTTPError) and response is not None and response.status_code == 403:
            message = t(
                "Dein Jellyfin-Benutzer darf nichts herunterladen. Das lässt sich im "
                "Dashboard bei den Benutzern erlauben."
            )
        else:
            message = t("Download fehlgeschlagen: {error}", error=_error_text(error))
        self._notify_text(message, severity="error", timeout=10)

    def action_help(self) -> None:
        if not isinstance(self.screen, ModalScreen):
            self.push_screen(HelpScreen())

    def _remember_volume(self) -> None:
        """Lautstärke für den nächsten Start merken - nur wenn sie sich geändert hat,
        damit die Config nicht bei jedem Beenden neu geschrieben wird."""
        if self._volume is None or self._volume == self.config.get("volume", 100):
            return
        self.config["volume"] = self._volume
        try:
            if self._save_config:
                self._save_config()
        except OSError:
            pass  # beim Beenden kann niemand mehr eine Meldung lesen

    def on_unmount(self) -> None:
        self._remember_volume()
        # Vor dem Reporter und dem Abmelden (run.py): die Verbindung braucht den Token
        if self.remote:
            self.remote.close()
        if self._commands:
            self._commands.close()
        self.downloader.close()
        if self.now_playing:
            self.now_playing.clear()
        if self.presence:
            self.presence.close()
        if self.reporter:
            self.reporter.close()
        if self.player:
            self.player.shutdown()
