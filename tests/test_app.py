"""Die Oberfläche ohne Terminal, mpv und Server: Album-Sprung, Suche, Einstellungen."""

import asyncio

import pytest
import requests
from textual.widgets import Button, Input, Select, Static, Switch

from jfclite import app as app_module
from jfclite.app import DevicesScreen, JellyfinClientLite, SettingsScreen, TrackTable
from jfclite.client import RemoteSession, Track
from jfclite.i18n import t
from jfclite.nowplaying import NowPlayingFile


def track(id, title, album, track_no=0, artist="Artist"):
    return Track(id, title, artist, album, 1_800_000_000, f"album-{album}", track_no)


TRACKS = [
    track("a2", "Zwei", "Album A", 2),
    track("b1", "Anderes", "[Live] Album B", 1),
    track("a1", "Eins", "Album A", 1),
    track("x1", "Einzeln", ""),
    track("a3", "Drei", "Album A", 3),
]


class FakePlayer:
    LOG_PATH = "mpv.log"
    alive = True
    exit_code = None
    failures = 0
    is_idle = False
    is_paused = False
    position = 0.0
    duration = 0.0
    volume = 100.0
    muted = False

    def __init__(self, *args, **kwargs):
        self.loaded = []

    def load(self, url, *args, **kwargs):
        self.loaded.append(url)

    def playlist_step(self):
        return 0

    def get_property(self, *args, **kwargs):
        return None

    def __getattr__(self, name):
        # Restliche Steuerbefehle (Pause, Lautstärke, Beenden ...) tun hier nichts
        return lambda *args, **kwargs: None


class FakePresence:
    def __init__(self):
        self.updates = []
        self.cleared = 0

    def update(self, track, pos, dur, paused):
        self.updates.append(track.id)

    def clear(self):
        self.cleared += 1

    def close(self):
        pass


class FakeReporter:
    def __init__(self):
        self.updates = []
        self.stops = 0
        self.closed = False

    def update(self, track_id, position, paused, volume=None, muted=False):
        self.updates.append((track_id, paused))

    def stop(self):
        self.stops += 1

    def close(self):
        self.closed = True


class FakeClient:
    def __init__(self, tracks):
        self.tracks = tracks
        self.cover_requests = []

    def load_cache(self):
        return None

    def fetch_all_tracks(self):
        return self.tracks

    def library_changed(self, tracks, fetched_at):
        return False

    def stream_headers(self):
        return {}

    def stream_url(self, track_id):
        return f"http://jelly.test/{track_id}"

    def fetch_cover(self, item_id, size=96):
        self.cover_requests.append(item_id)
        return None

    def fetch_lyrics(self, *args, **kwargs):
        return []


@pytest.fixture(autouse=True)
def fake_player(monkeypatch):
    monkeypatch.setattr(app_module, "MPVPlayer", FakePlayer)


def run_app(
    scenario, tracks=TRACKS, config=None, save_config=None, size=(80, 24), presence=None,
    reporter=None, now_playing=None, client=None, remote=None, notifications=False,
):
    """Startet die App headless, wartet auf die Bibliothek und führt `scenario` aus."""

    async def main():
        settings = {"autoplay": False, "start_mode": "sorted", **(config or {})}
        app = JellyfinClientLite(
            client or FakeClient(tracks), presence, settings, save_config, reporter, now_playing,
            remote=remote,
        )
        async with app.run_test(size=size, notifications=notifications) as pilot:
            for _ in range(200):
                if app.all_tracks:
                    break
                await pilot.pause(0.01)
            assert app.all_tracks, "Bibliothek wurde nicht geladen"
            await pilot.pause()
            await scenario(app, pilot)

    asyncio.run(main())


def table_of(app):
    return app.main.query_one(TrackTable)


async def select_row(app, pilot, track_id):
    table = table_of(app)
    table.move_cursor(row=[t.id for t in app.shown].index(track_id))
    await pilot.pause()


def shown_ids(app):
    return [t.id for t in app.shown]


def test_album_key_shows_album_in_track_order():
    async def scenario(app, pilot):
        await select_row(app, pilot, "a3")
        await pilot.press("a")
        await pilot.pause()
        assert shown_ids(app) == ["a1", "a2", "a3"]
        # Der Cursor bleibt auf dem Titel, von dem aus gesprungen wurde
        assert app.shown[table_of(app).cursor_row].id == "a3"
        assert "Album A (3)" in str(table_of(app).border_title)

    run_app(scenario)


def test_album_name_with_brackets_stays_in_the_title():
    # Eckige Klammern dürfen nicht als Markup verschluckt werden
    async def scenario(app, pilot):
        await select_row(app, pilot, "b1")
        await pilot.press("a")
        await pilot.pause()
        assert shown_ids(app) == ["b1"]
        assert "[Live] Album B (1)" in str(table_of(app).border_title)

    run_app(scenario)


def test_track_without_album_stays_in_the_library():
    async def scenario(app, pilot):
        before = shown_ids(app)
        await select_row(app, pilot, "x1")
        await pilot.press("a")
        await pilot.pause()
        assert shown_ids(app) == before
        assert app._album_name is None

    run_app(scenario)


def test_escape_returns_from_album_to_library():
    async def scenario(app, pilot):
        before = shown_ids(app)
        await select_row(app, pilot, "a3")
        await pilot.press("a")
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
        assert shown_ids(app) == before
        assert app._album_name is None

    run_app(scenario)


def test_playing_from_album_keeps_the_track_after_escape():
    async def scenario(app, pilot):
        await select_row(app, pilot, "a2")
        await pilot.press("a")
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        assert app.search_active
        assert app.queue[app.current_index].id == "a2"
        assert app.player.loaded[-1].endswith("a2")

        await pilot.press("escape")
        await pilot.pause()
        assert not app.search_active
        assert sorted(shown_ids(app)) == sorted(t.id for t in TRACKS)
        assert app.queue[app.current_index].id == "a2"
        assert len(app.player.loaded) == 1  # läuft einfach weiter

    run_app(scenario)


def test_cover_is_requested_for_the_cover_id_only():
    tracks = [
        Track("1", "Mit Bild", "Artist", "Eins", 1_800_000_000, "ordner", 0, "1"),
        Track("2", "Ohne Bild", "Artist", "Zwei", 1_800_000_000, "ordner", 0, ""),
    ]

    async def scenario(app, pilot):
        await select_row(app, pilot, "1")
        await pilot.press("enter")
        await pilot.pause(0.1)
        await select_row(app, pilot, "2")
        await pilot.press("enter")
        await pilot.pause(0.1)
        assert app.queue[app.current_index].id == "2"
        assert app.client.cover_requests == ["1"]

    run_app(scenario, tracks=tracks, config={"show_cover": True})


def test_search_filters_and_escape_ends_it():
    async def scenario(app, pilot):
        await pilot.press("slash")
        await pilot.pause()
        search = app.main.query_one("#search", Input)
        assert app.focused is search
        await pilot.press(*"eins")
        await pilot.pause(0.3)
        assert shown_ids(app) == ["a1"]
        await pilot.press("escape")
        await pilot.pause()
        assert len(app.shown) == len(TRACKS)

    run_app(scenario)


@pytest.mark.parametrize("size", [(80, 24), (120, 40)])
@pytest.mark.parametrize("presence", [None, FakePresence()])
@pytest.mark.parametrize("taskbar", [False, True])
def test_settings_dialog_fits_the_terminal(size, presence, taskbar, tmp_path):
    async def scenario(app, pilot):
        await pilot.press("s")
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, SettingsScreen)
        for widget in screen.query("Switch, Select, Button"):
            region = widget.region
            assert region.height > 0, widget.id
            assert region.y >= 0 and region.bottom <= size[1], widget.id
            assert region.x >= 0 and region.right <= size[0], widget.id

    now_playing = NowPlayingFile(tmp_path / "np.json") if taskbar else None
    run_app(scenario, size=size, presence=presence, now_playing=now_playing)


@pytest.mark.parametrize("label", ["Sortiert (Interpret, Album)", "Sorted (artist, album)"])
@pytest.mark.parametrize("presence", [None, FakePresence()])
@pytest.mark.parametrize("taskbar", [False, True])
def test_settings_dialog_needs_no_scrolling_at_80x24(monkeypatch, label, presence, taskbar, tmp_path):
    # Ein umbrochener Eintrag in der Auswahl schob früher den unteren Rand aus dem Bild
    monkeypatch.setattr(app_module, "START_MODES", [(label, "sorted"), ("Shuffle", "shuffle")])

    async def scenario(app, pilot):
        await pilot.press("s")
        await pilot.pause()
        screen = app.screen
        assert screen.max_scroll_y == 0
        assert screen.max_scroll_x == 0
        assert screen.query_one("#settings").region.bottom <= 24

    now_playing = NowPlayingFile(tmp_path / "np.json") if taskbar else None
    run_app(scenario, presence=presence, now_playing=now_playing)


def test_settings_save_updates_and_stores_the_config():
    saved = []

    async def scenario(app, pilot):
        await pilot.press("s")
        await pilot.pause()
        screen = app.screen
        screen.query_one("#set-cover", Switch).value = False
        screen.query_one("#set-language", Select).value = "en"
        screen.query_one("#save", Button).press()
        await pilot.pause()
        assert not isinstance(app.screen, SettingsScreen)
        assert app.config["show_cover"] is False
        assert app.config["language"] == "en"
        assert saved == [True]

    run_app(scenario, save_config=lambda: saved.append(True))


def test_settings_open_with_an_unknown_start_mode():
    # Von Hand eingetragen; die Auswahlliste kennt nur "shuffle" und "sorted"
    async def scenario(app, pilot):
        await pilot.press("s")
        await pilot.pause()
        assert app.screen.query_one("#set-start-mode", Select).value == "sorted"

    run_app(scenario, config={"start_mode": "random"})


def test_settings_cancel_changes_nothing():
    saved = []

    async def scenario(app, pilot):
        await pilot.press("s")
        await pilot.pause()
        app.screen.query_one("#set-cover", Switch).value = False
        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(app.screen, SettingsScreen)
        assert "show_cover" not in app.config
        assert saved == []

    run_app(scenario, save_config=lambda: saved.append(True))


def test_discord_switch_needs_an_application_id():
    async def scenario(app, pilot):
        await pilot.press("s")
        await pilot.pause()
        assert not app.screen.query("#set-discord")
        app.screen.query_one("#save", Button).press()
        await pilot.pause()
        assert "discord_presence" not in app.config

    run_app(scenario)


def test_turning_discord_off_and_on_again():
    presence = FakePresence()
    saved = []

    async def set_sharing(app, pilot, value):
        await pilot.press("s")
        await pilot.pause()
        app.screen.query_one("#set-discord", Switch).value = value
        app.screen.query_one("#save", Button).press()
        await pilot.pause()

    async def scenario(app, pilot):
        app.current_index = 0
        app._refresh_status()
        assert presence.updates and presence.cleared == 0

        await set_sharing(app, pilot, False)
        assert app.config["discord_presence"] is False
        assert saved == [True]
        assert presence.cleared == 1
        presence.updates.clear()
        app._refresh_status()
        assert presence.updates == []

        await set_sharing(app, pilot, True)
        assert presence.cleared == 1
        app._refresh_status()
        assert presence.updates

    run_app(scenario, save_config=lambda: saved.append(True), presence=presence)


def test_discord_stays_silent_if_turned_off_in_the_config():
    presence = FakePresence()

    async def scenario(app, pilot):
        app.current_index = 0
        app._refresh_status()
        assert presence.updates == []
        await pilot.press("s")
        await pilot.pause()
        assert app.screen.query_one("#set-discord", Switch).value is False

    run_app(scenario, config={"discord_presence": False}, presence=presence)


def test_turning_discord_off_works_even_if_saving_fails():
    presence = FakePresence()

    def fail():
        raise OSError("read-only")

    async def scenario(app, pilot):
        await pilot.press("s")
        await pilot.pause()
        app.screen.query_one("#set-discord", Switch).value = False
        app.screen.query_one("#save", Button).press()
        await pilot.pause()
        assert presence.cleared == 1

    run_app(scenario, save_config=fail, presence=presence)


def test_failed_save_does_not_crash():
    def fail():
        raise OSError("read-only")

    async def scenario(app, pilot):
        await pilot.press("s")
        await pilot.pause()
        app.screen.query_one("#save", Button).press()
        await pilot.pause()
        assert not isinstance(app.screen, SettingsScreen)

    run_app(scenario, save_config=fail)


def test_tick_updates_the_status_while_running():
    presence = FakePresence()

    async def scenario(app, pilot):
        app.current_index = 0
        app._tick()
        assert presence.updates

    run_app(scenario, presence=presence)


def test_tick_during_shutdown_does_not_crash():
    # Der Timer feuerte in der CI gelegentlich, als die Widgets schon abgebaut waren
    async def scenario(app, pilot):
        app.set_interval(0.0005, app._tick)

    run_app(scenario)


def test_playing_track_is_reported_to_jellyfin():
    reporter = FakeReporter()

    async def scenario(app, pilot):
        app._play_track(0)
        app._refresh_status()
        assert reporter.updates[-1] == (app.queue[0].id, False)
        app._halt()
        assert reporter.stops >= 1

    run_app(scenario, reporter=reporter)
    assert reporter.closed  # beim Beenden: laufenden Titel als beendet melden


def test_nothing_is_reported_while_switched_off():
    reporter = FakeReporter()

    async def scenario(app, pilot):
        app._play_track(0)
        app._refresh_status()
        assert reporter.updates == []

    run_app(scenario, config={"report_playback": False}, reporter=reporter)


def test_switching_reporting_off_in_the_settings_ends_the_playback_report():
    reporter = FakeReporter()

    async def scenario(app, pilot):
        app._play_track(0)
        await pilot.press("s")
        await pilot.pause()
        app.screen.query_one("#set-report", Switch).value = False
        app.screen.query_one("#save", Button).press()
        await pilot.pause()
        assert app.config["report_playback"] is False
        assert reporter.stops == 1

    run_app(scenario, reporter=reporter)
class LyricsClient(FakeClient):
    def __init__(self, tracks, lyrics):
        super().__init__(tracks)
        self.lyrics = lyrics

    def fetch_lyrics(self, *args, **kwargs):
        return self.lyrics


async def wait_for(pilot, condition):
    for _ in range(200):
        if condition():
            return
        await pilot.pause(0.01)
    assert condition()


def read_json(path):
    import json

    return json.loads(path.read_text(encoding="utf-8"))


SYNCED = [(0.0, "Erste Zeile"), (10.0, "Zweite Zeile")]


@pytest.mark.parametrize("show_lyrics", [True, False])
def test_taskbar_gets_the_current_lyric_line(tmp_path, show_lyrics):
    # Auch mit ausgeblendetem Songtext-Panel bekommt die Taskleiste ihre Zeile
    path = tmp_path / "np.json"

    async def scenario(app, pilot):
        app._play_track(0)
        await wait_for(pilot, lambda: app._lyrics)
        app.player.position = 12.0
        app._tick()
        data = read_json(path)
        assert data["line"] == "Zweite Zeile"
        assert data["synced"] is True
        assert data["title"] == app.queue[0].title
        assert data["artist"] == "Artist"

    run_app(
        scenario,
        config={"show_lyrics": show_lyrics},
        now_playing=NowPlayingFile(path),
        client=LyricsClient(TRACKS, SYNCED),
    )


def test_taskbar_without_synced_lyrics_shows_only_the_track(tmp_path):
    path = tmp_path / "np.json"

    async def scenario(app, pilot):
        app._play_track(0)
        await wait_for(pilot, lambda: app._lyrics)
        app._tick()
        data = read_json(path)
        assert data["line"] is None
        assert data["synced"] is False

    run_app(
        scenario,
        now_playing=NowPlayingFile(path),
        client=LyricsClient(TRACKS, [(None, "Ohne Zeit")]),
    )


def test_turning_taskbar_off_removes_the_file(tmp_path):
    path = tmp_path / "np.json"

    async def scenario(app, pilot):
        app._play_track(0)
        app._tick()
        assert path.exists()
        await pilot.press("s")
        await pilot.pause()
        app.screen.query_one("#set-taskbar", Switch).value = False
        app.screen.query_one("#save", Button).press()
        await pilot.pause()
        assert not path.exists()
        app._tick()
        assert not path.exists()

    run_app(scenario, now_playing=NowPlayingFile(path))


def test_taskbar_file_is_removed_on_exit(tmp_path):
    path = tmp_path / "np.json"

    async def scenario(app, pilot):
        app._play_track(0)
        app._tick()
        assert path.exists()

    run_app(scenario, now_playing=NowPlayingFile(path))
    assert not path.exists()


class CoverClient(LyricsClient):
    def fetch_cover(self, item_id, size=96):
        self.cover_requests.append((item_id, size))
        return b"jpeg"


def test_taskbar_gets_position_lyrics_and_cover(tmp_path):
    path = tmp_path / "np.json"
    tracks = [Track("1", "Mit Bild", "Artist", "Platte", 1_800_000_000, "alb", 0, "cov")]

    async def scenario(app, pilot):
        app._play_track(0)
        await wait_for(pilot, lambda: app.now_playing.lyrics_for == "1")
        await wait_for(pilot, lambda: app.now_playing.cover_path is not None)
        app.player.position = 12.0
        app.player.duration = 180.0
        app._tick()
        data = read_json(path)
        assert data["album"] == "Platte"
        assert data["position"] == 12.0
        assert data["duration"] == 180.0
        assert data["index"] == 1
        assert data["lyrics"] == "1"
        assert data["cover"].endswith("cover-cov.jpg")
        assert ("cov", 256) in app.client.cover_requests
        assert read_json(tmp_path / "lyrics.json")["lines"][1] == [10.0, "Zweite Zeile"]

    run_app(scenario, tracks=tracks, now_playing=NowPlayingFile(path), client=CoverClient(tracks, SYNCED))


def test_duration_falls_back_to_the_library(tmp_path):
    # Kurz nach dem Start kennt mpv die Dauer noch nicht
    path = tmp_path / "np.json"

    async def scenario(app, pilot):
        app._play_track(0)
        app._tick()
        assert read_json(path)["duration"] == 180.0

    run_app(scenario, now_playing=NowPlayingFile(path))


class RescannedClient(FakeClient):
    """Server hat die Bibliothek neu eingelesen: alle Titel haben neue IDs."""

    def __init__(self, tracks, rescanned):
        super().__init__(tracks)
        self.rescanned = rescanned

    def load_cache(self):
        return (self.tracks, "2026-01-01T00:00:00Z")

    def library_changed(self, tracks, fetched_at):
        return tracks is self.tracks  # nur die alte Liste ist veraltet

    def fetch_all_tracks(self):
        return self.rescanned


def test_halt_reloads_a_rescanned_library_and_plays_on():
    rescanned = [track("new-" + t.id, t.title, t.album, t.track_no) for t in TRACKS]
    client = RescannedClient(TRACKS, rescanned)
    client.library_changed = lambda tracks, since: False  # Start: Cache gilt als aktuell

    async def scenario(app, pilot):
        app._play_track(0)
        client.library_changed = RescannedClient.library_changed.__get__(client)
        app._halt()
        assert app._halted
        for _ in range(200):
            if not app._halted:
                break
            await pilot.pause(0.01)
        assert not app._halted
        assert {t.id for t in app.queue} == {t.id for t in rescanned}
        assert app.player.loaded[-1] == client.stream_url(app.queue[0].id)

    run_app(scenario, client=client)


def test_library_that_was_empty_last_time_starts_playing():
    # Letztes Mal fehlte z.B. die Platte am Server: gemerkt ist eine leere Liste
    client = RescannedClient([], TRACKS)
    client.library_changed = lambda tracks, since: True

    async def scenario(app, pilot):
        assert app.player is not None
        assert app.current_index == 0 and len(app.player.loaded) == 1
        assert "♪" in str(app._local_np[0])

    run_app(scenario, client=client, config={"autoplay": True})


def test_library_update_keeps_an_open_search():
    rescanned = TRACKS + [track("neu", "Einsam", "Album N")]

    async def scenario(app, pilot):
        app._play_track(0)
        await pilot.press("slash", *"ein")
        await pilot.pause(0.3)
        app._on_library_updated(rescanned)
        await pilot.pause(0.3)
        search = app.main.query_one("#search", Input)
        assert app.focused is search and search.value == "ein"
        await pilot.press("s")  # weitertippen, statt die Einstellungen zu öffnen
        await pilot.pause(0.3)
        assert search.value == "eins"
        assert sorted(shown_ids(app)) == ["a1", "neu"]
        await pilot.press("escape")
        assert len(shown_ids(app)) == len(rescanned)

    run_app(scenario)


def test_halt_stays_halted_when_the_library_is_unchanged():
    async def scenario(app, pilot):
        app._play_track(0)
        app._halt()
        await pilot.pause(0.05)
        assert app._halted

    run_app(scenario)


def test_album_key_on_a_track_deleted_on_the_server():
    # Der laufende Titel bekam auf dem Server eine neue ID; die neue Liste kennt
    # ihn nur noch als "a2-neu", er selbst bleibt aber vorne in der Queue stehen
    updated = [track("a2-neu", "Zwei", "Album A", 2)] + [t for t in TRACKS if t.id != "a2"]

    async def scenario(app, pilot):
        app._play_track(app.queue.index(next(t for t in app.queue if t.id == "a2")))
        app._on_library_updated(updated)
        await pilot.pause()
        assert app.queue[0].id == "a2"
        table_of(app).move_cursor(row=0)
        await pilot.press("a")
        await pilot.pause()
        assert app._album_name == "Album A"
        assert app.shown[table_of(app).cursor_row].id == "a2"

    run_app(scenario)


def test_deleted_track_leaves_the_rotation_after_a_reshuffle():
    remaining = [t for t in TRACKS if t.id != "a2"]

    async def scenario(app, pilot):
        app._play_track(app.queue.index(next(t for t in app.queue if t.id == "a2")))
        app._on_library_updated(remaining)
        await pilot.pause()
        assert app.queue[0].id == "a2"  # läuft noch weiter
        app.current_index = len(app.queue) - 1
        app._play_next()  # Ende der Queue -> neu mischen
        assert "a2" not in [t.id for t in app.queue]
        app.action_reshuffle()
        assert "a2" not in [t.id for t in app.queue]

    run_app(scenario)


def test_footer_shows_only_the_essential_keys():
    async def scenario(app, pilot):
        shown = [b.key for b in app.BINDINGS if not isinstance(b, tuple) and b.show] + [
            b[0] for b in app.BINDINGS if isinstance(b, tuple)
        ]
        assert "question_mark" in shown
        assert len(shown) <= 7

    run_app(scenario)


def test_help_opens_and_closes():
    async def scenario(app, pilot):
        await pilot.press("question_mark")
        await pilot.pause()
        assert isinstance(app.screen, app_module.HelpScreen)
        # Andere Dialoge gehen nicht über der Hilfe auf
        await pilot.press("s")
        await pilot.pause()
        assert isinstance(app.screen, app_module.HelpScreen)
        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(app.screen, app_module.HelpScreen)
        await pilot.press("f1")
        await pilot.pause()
        assert isinstance(app.screen, app_module.HelpScreen)
        await pilot.press("question_mark")
        await pilot.pause()
        assert not isinstance(app.screen, app_module.HelpScreen)

    run_app(scenario)


@pytest.mark.parametrize("size", [(80, 24), (120, 40)])
def test_help_fits_the_terminal(size):
    async def scenario(app, pilot):
        await pilot.press("question_mark")
        await pilot.pause()
        region = app.screen.query_one("#help").region
        assert region.y >= 0 and region.bottom <= size[1]
        assert region.x >= 0 and region.right <= size[0]
        assert app.screen.max_scroll_y == 0

    run_app(scenario, size=size)


class VolumePlayer(FakePlayer):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.volume_set = []

    def set_volume(self, percent):
        self.volume_set.append(percent)
        self.volume = float(percent)


def test_volume_is_restored_and_remembered(monkeypatch):
    monkeypatch.setattr(app_module, "MPVPlayer", VolumePlayer)
    saved = []
    holder = {}

    async def scenario(app, pilot):
        holder["app"] = app
        assert app.player.volume_set == [40]
        app.player.volume = 65.0
        app._refresh_status()

    run_app(scenario, config={"volume": 40}, save_config=lambda: saved.append(True))
    assert holder["app"].config["volume"] == 65
    assert saved == [True]


def test_unchanged_volume_does_not_rewrite_the_config():
    saved = []

    async def scenario(app, pilot):
        app._refresh_status()

    run_app(scenario, save_config=lambda: saved.append(True))
    assert saved == []


# --- Fernsteuerung: andere Geräte steuern diesen Player -----------------------


class RecordingPlayer(FakePlayer):
    """Merkt sich die Steuerbefehle an mpv."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.calls = []

    def play_pause(self, pause=None):
        self.calls.append(("pause", pause))
        if pause is not None:
            self.is_paused = pause

    def seek(self, seconds, relative=True):
        self.calls.append(("seek", seconds, relative))

    def set_volume(self, percent):
        self.calls.append(("volume", percent))

    def change_volume(self, delta):
        self.calls.append(("change_volume", delta))

    def set_mute(self, mute=None):
        self.calls.append(("mute", mute))


class FakeRemote:
    def __init__(self):
        self.handler = None
        self.events = []
        self.running = False

    def start(self, handler):
        self.handler = handler
        self.running = True
        self.events.append("start")

    def stop(self, wait=True):
        self.running = False
        self.events.append(f"stop wait={wait}")

    async def send(self, kind, data):
        """Wie in echt aus dem Thread der Verbindung (call_from_thread verlangt das)."""
        await asyncio.to_thread(self.handler, kind, data)

    def close(self):
        self.events.append("close")


def record_notes(app):
    notes = []
    app.notify = lambda message, **kwargs: notes.append(str(message))
    return notes


def loaded_ids(app):
    return [url.rsplit("/", 1)[1] for url in app.player.loaded]


@pytest.fixture
def recording_player(monkeypatch):
    monkeypatch.setattr(app_module, "MPVPlayer", RecordingPlayer)


def test_receiver_starts_with_the_app_and_closes_on_exit():
    remote = FakeRemote()

    async def scenario(app, pilot):
        assert remote.events == ["start"]

    run_app(scenario, remote=remote)
    assert remote.events[-1] == "close"


def test_remote_control_can_be_switched_off():
    remote = FakeRemote()

    async def scenario(app, pilot):
        assert "start" not in remote.events  # in der Config aus: gar nicht erst verbinden
        await pilot.press("s")
        await pilot.pause()
        switch = app.screen.query_one("#set-remote", Switch)
        assert switch.value is False
        switch.value = True
        app.screen.query_one("#save", Button).press()
        await pilot.pause()
        assert app.config["remote_control"] is True
        assert remote.events == ["start"]
        app.config["remote_control"] = False
        app._apply_remote_setting()
        # Ausschalten darf die Oberfläche nicht aufhalten
        assert remote.events == ["start", "stop wait=False"]

    run_app(scenario, remote=remote, config={"remote_control": False})


@pytest.mark.parametrize("label", ["Sortiert (Interpret, Album)", "Sorted (artist, album)"])
def test_settings_with_every_switch_fit_into_80x24(monkeypatch, label, tmp_path):
    monkeypatch.setattr(app_module, "START_MODES", [(label, "sorted"), ("Shuffle", "shuffle")])

    async def scenario(app, pilot):
        await pilot.press("s")
        await pilot.pause()
        screen = app.screen
        assert screen.query_one("#set-remote", Switch)
        assert screen.max_scroll_y == 0
        assert screen.query_one("#settings").region.bottom <= 24
        for widget in screen.query("Switch, Select, Button"):
            assert widget.region.height > 0 and widget.region.bottom <= 24, widget.id

    run_app(
        scenario, presence=FakePresence(), now_playing=NowPlayingFile(tmp_path / "np.json"),
        remote=FakeRemote(),
    )


@pytest.mark.parametrize("size", [(80, 24), (100, 40)])
def test_settings_keep_the_gaps_when_there_is_room(size, tmp_path):
    async def scenario(app, pilot):
        await pilot.press("s")
        await pilot.pause()
        await pilot.pause()
        screen = app.screen
        assert screen.query_one("#settings").has_class("dense") == (size[1] < 30)
        assert screen.max_scroll_y == 0
        rows = [row.region.y for row in screen.query(".switch-row")]
        gaps = {b - a for a, b in zip(rows, rows[1:])}
        assert gaps == ({1} if size[1] < 30 else {2})

    run_app(
        scenario, size=size, presence=FakePresence(),
        now_playing=NowPlayingFile(tmp_path / "np.json"), remote=FakeRemote(),
    )


def test_play_command_plays_the_sent_tracks(recording_player):
    remote = FakeRemote()

    async def scenario(app, pilot):
        await remote.send("Play", {"ItemIds": ["a3", "a1", "b1"], "StartIndex": 1, "PlayCommand": "PlayNow"})
        await pilot.pause()
        assert [t.id for t in app.queue] == ["a3", "a1", "b1"]
        assert app.current_index == 1 and loaded_ids(app) == ["a1"]
        assert shown_ids(app) == ["a3", "a1", "b1"]
        # t(): die Tests laufen in der CI mit englischer Systemsprache
        assert t("Von einem anderen Gerät gestartet") in str(table_of(app).border_title)
        # Pausiert gewesen? Ein Abspielbefehl spielt trotzdem
        assert ("pause", False) in app.player.calls

    run_app(scenario, remote=remote)


def test_play_command_with_position_waits_for_the_track(recording_player):
    remote = FakeRemote()

    async def scenario(app, pilot):
        await remote.send("Play", {"ItemIds": ["a2"], "StartPositionTicks": 615_000_000})
        await pilot.pause()
        player = app.player
        player.duration = 180.0
        player.get_property = lambda name: "http://jelly.test/a2" if name == "path" else None
        await pilot.pause(0.3)
        assert ("seek", 61.5, False) in player.calls
        # erst pausiert laden, nach dem Sprung weiter
        pauses = [c for c in player.calls if c[0] == "pause"]
        assert pauses[0] == ("pause", True) and pauses[-1] == ("pause", False)

    run_app(scenario, remote=remote)


def test_pause_while_waiting_for_the_position_holds(recording_player):
    remote = FakeRemote()

    async def scenario(app, pilot):
        await remote.send("Play", {"ItemIds": ["a2"], "StartPositionTicks": 615_000_000})
        await remote.send("Playstate", {"Command": "Pause"})
        await remote.send("Playstate", {"Command": "Seek", "SeekPositionTicks": 700_000_000})
        player = app.player
        player.duration = 180.0
        player.get_property = lambda name: "http://jelly.test/a2" if name == "path" else None
        await pilot.pause(0.3)
        assert [c for c in player.calls if c[0] == "seek"] == [("seek", 70.0, False)]
        assert player.is_paused

    run_app(scenario, remote=remote)


def test_next_track_does_not_wait_for_the_position_of_the_last(recording_player):
    remote = FakeRemote()

    async def scenario(app, pilot):
        await remote.send("Play", {"ItemIds": ["a2", "a3"], "StartPositionTicks": 615_000_000})
        assert app.player.is_paused
        await pilot.press("n")
        assert loaded_ids(app) == ["a2", "a3"]
        assert not app.player.is_paused

    run_app(scenario, remote=remote)


def test_choosing_a_track_plays_it_even_after_a_pause(recording_player):
    async def scenario(app, pilot):
        app._play_track(0)
        app.player.play_pause(True)
        await select_row(app, pilot, "a3")
        await pilot.press("enter")
        await pilot.pause()
        assert loaded_ids(app)[-1] == "a3"
        assert not app.player.is_paused

    run_app(scenario)


class FetchingClient(FakeClient):
    def __init__(self, tracks):
        super().__init__(tracks)
        self.fetched = []

    def fetch_tracks(self, ids):
        self.fetched.append(ids)
        return {"neu": track("neu", "Neu", "Album N")} if "neu" in ids else {}


def test_unknown_tracks_are_fetched_from_the_server(recording_player):
    remote = FakeRemote()
    client = FetchingClient(TRACKS)

    async def scenario(app, pilot):
        # "weg" gibt es nicht (z.B. kein Audio): es geht ab dem nächsten los
        await remote.send("Play", {"ItemIds": ["a1", "weg", "neu"], "StartIndex": 1})
        for _ in range(50):
            await pilot.pause(0.02)
            if app.player.loaded:
                break
        assert client.fetched == [["weg", "neu"]]
        assert [t.id for t in app.queue] == ["a1", "neu"]
        assert loaded_ids(app) == ["neu"]

    run_app(scenario, remote=remote, client=client)


def test_play_next_moves_tracks_behind_the_current_one(recording_player):
    remote = FakeRemote()

    async def scenario(app, pilot):
        await select_row(app, pilot, "a1")
        await pilot.press("space")  # sortiert: x1 b1 a1 a2 a3, spielt a1
        await pilot.pause()
        await remote.send("Play", {"ItemIds": ["x1", "a1", "x1"], "PlayCommand": "PlayNext"})
        await pilot.pause()
        assert [t.id for t in app.queue] == ["b1", "a1", "x1", "a2", "a3"]
        assert app.queue[app.current_index].id == "a1"
        assert shown_ids(app) == [t.id for t in app.queue]  # Tabelle ohne Doppelte
        await remote.send("Play", {"ItemIds": ["a2"], "PlayCommand": "PlayLast"})
        await pilot.pause()
        assert [t.id for t in app.queue] == ["b1", "a1", "x1", "a3", "a2"]

    run_app(scenario, remote=remote)


def test_playstate_commands(recording_player):
    remote = FakeRemote()

    async def scenario(app, pilot):
        await pilot.press("space")
        await pilot.pause()
        player = app.player
        await remote.send("Playstate", {"Command": "Pause"})
        await pilot.pause()
        assert player.calls[-1] == ("pause", True)
        await remote.send("Playstate", {"Command": "Unpause"})
        await pilot.pause()
        assert player.calls[-1] == ("pause", None)  # war pausiert -> umschalten
        player.is_paused = False
        await remote.send("Playstate", {"Command": "Unpause"})  # läuft schon: nichts tun
        await remote.send("Playstate", {"Command": "Seek", "SeekPositionTicks": 900_000_000})
        await pilot.pause()
        assert player.calls[-1] == ("seek", 90.0, False)
        await remote.send("Playstate", {"Command": "NextTrack"})
        await pilot.pause()
        assert app.current_index == 1
        await remote.send("Playstate", {"Command": "PreviousTrack"})
        await remote.send("Playstate", {"Command": "FastForward"})
        await pilot.pause()
        assert app.current_index == 0 and player.calls[-1] == ("seek", 10, True)

    run_app(scenario, remote=remote)


def test_volume_mute_and_messages(recording_player):
    remote = FakeRemote()

    async def scenario(app, pilot):
        player = app.player
        notes = []
        app.notify = lambda message, **kwargs: notes.append(str(message) + str(kwargs.get("title")))
        await remote.send("GeneralCommand", {"Name": "SetVolume", "Arguments": {"Volume": "42"}})
        await remote.send("GeneralCommand", {"Name": "SetVolume", "Arguments": {"Volume": "laut"}})
        await remote.send("GeneralCommand", {"Name": "VolumeDown", "Arguments": {}})
        await remote.send("GeneralCommand", {"Name": "ToggleMute", "Arguments": {}})
        await remote.send("GeneralCommand", {"Name": "Mute"})
        await remote.send(
            "GeneralCommand",
            {"Name": "DisplayMessage", "Arguments": {"Header": "[b]Hi", "Text": "Hallo\x1b]52;", "TimeoutMs": "3000"}},
        )
        await pilot.pause()
        assert [c for c in player.calls if c[0] != "pause"] == [
            ("volume", 42), ("change_volume", -5), ("mute", None), ("mute", True),
        ]
        assert notes and "Hallo" in notes[-1] and "\x1b" not in notes[-1]

    run_app(scenario, remote=remote)


def visible_toasts(app):
    return [str(toast.render()) for toast in app.screen.query("Toast")]


@pytest.mark.parametrize("text", ["[b]fett[/b]", "[/b]", "Pfad [/", "[Errno 111] x", "[fd00::1]:8096"])
def test_brackets_from_other_devices_are_no_markup(text):
    # "[/b]" allein ließ die App mit einem MarkupError abstürzen
    remote = FakeRemote()

    async def scenario(app, pilot):
        await remote.send("GeneralCommand", {"Name": "DisplayMessage", "Arguments": {"Header": text, "Text": text}})
        await pilot.pause(0.1)
        assert f"{text}\n{text}" in visible_toasts(app)

    run_app(scenario, remote=remote, notifications=True)


def test_error_messages_leave_out_the_address():
    # In der Adresse stehen bis zu hundert Titel-IDs
    url = "http://jelly.test/Items?Ids=" + "a" * 3000
    assert len(app_module._error_text(requests.ConnectionError(f"Max retries exceeded with url: {url}"))) < 60
    response = requests.Response()
    response.status_code, response.reason = 500, "Internal Server Error"
    error = requests.HTTPError(f"500 Server Error for url: {url}", response=response)
    assert app_module._error_text(error) == "500 Internal Server Error"
    assert app_module._error_text(OSError("Platte voll")) == "Platte voll"


# --- Fernsteuerung: dieser Player steuert ein anderes Gerät -------------------


class ControllingClient(FakeClient):
    def __init__(self, tracks, sessions):
        super().__init__(tracks)
        self.sessions = sessions
        self.sent = []

    def remote_sessions(self):
        return [RemoteSession(**vars(s)) for s in self.sessions]

    def send_play(self, session_id, item_ids, start_index=0, position=0.0, command="PlayNow"):
        self.sent.append(("play", session_id, list(item_ids), position))

    def send_playstate(self, session_id, command, position=None):
        self.sent.append(("state", session_id, command, position))

    def send_volume(self, session_id, volume):
        self.sent.append(("volume", session_id, volume))


def phone(track=None, **kwargs):
    defaults = dict(
        id="s1", device_id="phone", device_name="Pixel 8", client="Jellyfin Client Lite",
        track=track, position=30.0, paused=False, volume=50,
    )
    return RemoteSession(**{**defaults, **kwargs})


async def wait_sent(app, pilot, client, count):
    for _ in range(100):
        if len(client.sent) >= count:
            break
        await pilot.pause(0.01)
    return client.sent


async def open_devices_and_pick(app, pilot, index):
    await pilot.press("g")
    for _ in range(100):
        await pilot.pause(0.01)
        screen = app.screen
        if isinstance(screen, DevicesScreen) and len(screen._ids) > 1:
            break
    app.screen.query_one("#device-list").index = index
    await pilot.pause()
    return app.screen


def test_device_list_shows_this_pc_and_the_other_devices():
    client = ControllingClient(TRACKS, [phone(TRACKS[0]), phone(None, id="s2", device_id="web", device_name="Firefox")])

    async def scenario(app, pilot):
        screen = await open_devices_and_pick(app, pilot, 0)
        texts = [str(item.query_one(Static).render()) for item in screen.query_one("#device-list").children]
        assert "Dieser PC" in texts[0] or "This PC" in texts[0]
        assert "Pixel 8" in texts[1] and "Zwei" in texts[1]
        assert "Firefox" in texts[2]
        await pilot.press("escape")
        await pilot.pause()
        assert app.target is None and not isinstance(app.screen, DevicesScreen)

    run_app(scenario, client=client)


def test_controlling_another_device_sends_the_commands_there(recording_player):
    client = ControllingClient(TRACKS, [phone(TRACKS[2])])  # a1 läuft dort

    async def scenario(app, pilot):
        await open_devices_and_pick(app, pilot, 1)
        await pilot.press("enter")
        await pilot.pause()
        assert app.target is not None and app.target.device_name == "Pixel 8"
        assert "Pixel 8" in str(app.main.query_one("#now-playing").border_title)
        assert "Eins" in str(app.main.query_one("#np-title", Static).render())
        await pilot.press("space")
        await pilot.press("n")
        await pilot.press("plus")
        sent = await wait_sent(app, pilot, client, 3)
        assert sent[:3] == [("state", "s1", "Pause", None), ("state", "s1", "NextTrack", None), ("volume", "s1", 55)]
        assert app.target.paused is True  # sofort angezeigt, ohne auf die Abfrage zu warten
        await pilot.press("right")
        sent = await wait_sent(app, pilot, client, 4)
        assert sent[3][:3] == ("state", "s1", "Seek") and 39 <= sent[3][3] <= 41
        # Enter auf einem Titel spielt ihn samt der folgenden dort
        await select_row(app, pilot, "a1")
        await pilot.press("enter")
        sent = await wait_sent(app, pilot, client, 5)
        assert sent[4] == ("play", "s1", ["a1", "a2", "a3"], 0.0)
        # Der eigene Player blieb unberührt
        assert app.player.loaded == [] and app.current_index == -1

    run_app(scenario, client=client)


def test_back_to_this_pc(recording_player):
    client = ControllingClient(TRACKS, [phone(TRACKS[2])])

    async def scenario(app, pilot):
        await select_row(app, pilot, "a1")
        await pilot.press("space")  # hier läuft a1
        await pilot.pause()
        await open_devices_and_pick(app, pilot, 1)
        await pilot.press("enter")
        await pilot.pause()
        await open_devices_and_pick(app, pilot, 0)
        await pilot.press("enter")
        await pilot.pause()
        assert app.target is None
        assert str(app.main.query_one("#now-playing").border_title) == ""
        assert "Eins" in str(app.main.query_one("#np-title", Static).render())
        await pilot.press("n")
        await pilot.pause()
        assert loaded_ids(app) == ["a1", "a2"]  # wieder der eigene Player
        assert client.sent == []

    run_app(scenario, client=client)


def test_take_playback_along_to_the_other_device(recording_player):
    client = ControllingClient(TRACKS, [phone(None)])

    async def scenario(app, pilot):
        await select_row(app, pilot, "a2")
        await pilot.press("enter")
        await pilot.pause()
        app.player.position = 75.0
        await open_devices_and_pick(app, pilot, 1)
        await pilot.press("t")
        sent = await wait_sent(app, pilot, client, 1)
        assert sent[0] == ("play", "s1", ["a2", "a3"], 75.0)
        assert app.player.calls[-1] == ("pause", True) or ("pause", True) in app.player.calls
        assert app.target is not None and app.target.track.id == "a2"

    run_app(scenario, client=client)


def test_take_playback_from_the_other_device_here(recording_player):
    client = ControllingClient(TRACKS, [phone(TRACKS[2], position=12.0)])

    async def scenario(app, pilot):
        await open_devices_and_pick(app, pilot, 1)
        await pilot.press("enter")
        await pilot.pause()
        await select_row(app, pilot, "a2")
        await pilot.press("enter")  # dort a2 a3
        await wait_sent(app, pilot, client, 1)
        await open_devices_and_pick(app, pilot, 0)
        await pilot.press("t")
        sent = await wait_sent(app, pilot, client, 2)
        assert sent[1] == ("state", "s1", "Pause", None)
        assert app.target is None
        assert [t.id for t in app.queue] == ["a2", "a3"]
        assert loaded_ids(app) == ["a2"]
        assert "Pixel 8" in str(table_of(app).border_title)

    run_app(scenario, client=client)


@pytest.mark.parametrize("name", ["Handy [/b]", "Handy [rot]"])
def test_device_names_with_brackets(recording_player, name):
    client = ControllingClient(TRACKS, [phone(TRACKS[2], device_name=name)])

    async def scenario(app, pilot):
        app._play_track(0)
        await open_devices_and_pick(app, pilot, 1)
        await pilot.press("t")
        await pilot.pause(0.1)
        assert name in str(app.main.query_one("#btn-device").render())
        assert any(name in toast for toast in visible_toasts(app))
        for _ in range(app_module.MAX_TARGET_MISSES):
            app._on_sessions([], 0.0)
        await pilot.pause(0.1)
        assert sum(name in toast for toast in visible_toasts(app)) == 2

    run_app(scenario, client=client, notifications=True)


def test_device_that_disappears_hands_control_back(recording_player):
    client = ControllingClient(TRACKS, [phone(TRACKS[2])])

    async def scenario(app, pilot):
        await open_devices_and_pick(app, pilot, 1)
        await pilot.press("enter")
        await pilot.pause()
        notes = record_notes(app)
        for _ in range(app_module.MAX_TARGET_MISSES - 1):
            app._on_sessions([], 0.0)
        assert app.target is not None  # einmal fehlen kann ein Schluckauf sein
        app._on_sessions([], 0.0)
        assert app.target is None
        assert any("Pixel 8" in note for note in notes)

    run_app(scenario, client=client)


def test_stale_answers_do_not_undo_a_command(recording_player):
    client = ControllingClient(TRACKS, [phone(TRACKS[2])])

    async def scenario(app, pilot):
        await open_devices_and_pick(app, pilot, 1)
        await pilot.press("enter")
        await pilot.pause()
        await pilot.press("space")
        await wait_sent(app, pilot, client, 1)
        await pilot.pause()
        # Abfrage, die vor dem Befehl losging: zeigt noch "läuft"
        app._on_sessions([phone(TRACKS[2], paused=False)], started=0.0)
        assert app.target.paused is True
        # Eine spätere Abfrage gilt
        app._on_sessions([phone(TRACKS[2], paused=False)], started=app._target_fresh_after + 1)
        assert app.target.paused is False

    run_app(scenario, client=client)
