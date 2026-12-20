"""Die Oberfläche ohne Terminal, mpv und Server: Album-Sprung, Suche, Einstellungen."""

import asyncio

import pytest
from textual.widgets import Button, Input, Select, Switch

from jfclite import app as app_module
from jfclite.app import JellyfinClientLite, SettingsScreen, TrackTable
from jfclite.client import Track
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

    def update(self, track_id, position, paused):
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
    reporter=None, now_playing=None, client=None,
):
    """Startet die App headless, wartet auf die Bibliothek und führt `scenario` aus."""

    async def main():
        settings = {"autoplay": False, "start_mode": "sorted", **(config or {})}
        app = JellyfinClientLite(
            client or FakeClient(tracks), presence, settings, save_config, reporter, now_playing
        )
        async with app.run_test(size=size) as pilot:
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
