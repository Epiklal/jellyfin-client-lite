"""Herunterladen: Dateinamen, Überspringen, Abbruch, Fehler - und der Dialog."""

import errno
import threading
import time
from collections import namedtuple

import pytest
import requests
from test_app import FakeClient, TRACKS, run_app, select_row
from test_client import SERVER, make_client
from textual.widgets import ListView

from jfclite import app as app_module
from jfclite import downloads
from jfclite.client import Track, _file_info
from jfclite.downloads import Downloader, find_target, make_plan, relative_path, safe_name


def track(id="1", title="Song", artist="Artist", album="Album", track_no=5):
    return Track(id, title, artist, album, 0, f"id-{album}", track_no)


def http_error(code):
    response = requests.Response()
    response.status_code = code
    return requests.HTTPError(str(code), response=response)


class Files(FakeClient):
    """Liefert je Titel Daten, einen Fehler oder wartet auf `gate`."""

    def __init__(self, data, tracks=TRACKS):
        super().__init__(tracks)
        self.data = data
        self.requested = []
        self.gate = None

    def fetch_files(self, ids):
        return {
            i: (len(self.data[i]) if isinstance(self.data[i], bytes) else 10, "flac")
            for i in ids if i in self.data
        }

    def download(self, track_id):
        self.requested.append(track_id)
        data = self.data[track_id]
        if isinstance(data, Exception):
            raise data
        yield data[:1]
        if self.gate:
            self.gate.wait(5)
        yield data[1:]


def finish(downloader):
    for _ in range(500):
        result = downloader.take_result()
        if result:
            return result
        time.sleep(0.01)
    raise AssertionError("Download wurde nicht fertig")


def files_in(folder):
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())


# --- Namen -------------------------------------------------------------------


@pytest.mark.parametrize("text, expected", [
    ("AC/DC", "AC_DC"),
    ("..", "_"),
    ("../../etc", "_.._etc"),
    ("", "_"),
    ("What?", "What_"),
    ("Ende...", "Ende"),
    ("con", "_con"),
    ("Straße & Söhne", "Straße & Söhne"),
])
def test_safe_name(text, expected):
    assert safe_name(text) == expected


def test_long_names_are_cut_by_bytes():
    assert len(safe_name("ü" * 300).encode()) <= 180


def test_relative_path():
    assert relative_path(track(), "flac").as_posix() == "Artist/Album/05 Song.flac"
    assert relative_path(track(track_no=1005), "mp3").as_posix() == "Artist/Album/05 Song.mp3"
    assert relative_path(track(track_no=2005), "mp3", True).as_posix() == "Artist/Album/2-05 Song.mp3"
    assert relative_path(track(album="", track_no=0), "mp3").as_posix() == "Artist/Song.mp3"


def test_other_file_with_the_same_name_is_kept(tmp_path):
    path = tmp_path / "Song.flac"
    assert find_target(path, 3) == (path, False)
    path.write_bytes(b"abc")
    assert find_target(path, 3) == (path, True)
    assert find_target(path, 4) == (tmp_path / "Song (2).flac", False)


def test_default_dir_reads_the_music_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(downloads.sys, "platform", "linux")
    monkeypatch.setattr(downloads.Path, "home", lambda: tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert downloads.target_dir(None) == tmp_path / "Music" / "Jellyfin"
    (tmp_path / "user-dirs.dirs").write_text('XDG_MUSIC_DIR="$HOME/Musik"\n')
    assert downloads.target_dir("") == tmp_path / "Musik" / "Jellyfin"
    assert downloads.target_dir(str(tmp_path / "x")) == tmp_path / "x"


# --- Client ------------------------------------------------------------------


@pytest.mark.parametrize("item, expected", [
    ({"MediaSources": [{"Size": 7, "Path": "/m/a.FLAC", "Container": "flac"}]}, (7, "flac")),
    ({"MediaSources": [{"Size": 7, "Container": "mov,mp4,m4a,3gp"}]}, (7, "m4a")),
    ({"Container": "mp3"}, (0, "mp3")),
    ({"MediaSources": [{"Container": "../x"}]}, (0, "audio")),
    ({}, (0, "audio")),
])
def test_file_info(item, expected):
    assert _file_info(item) == expected


class StreamResponse:
    def __init__(self, chunks, length, kind="audio/flac"):
        self.chunks, self.headers = chunks, {"Content-Length": str(length), "Content-Type": kind}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def raise_for_status(self):
        pass

    def iter_content(self, size):
        return iter(self.chunks)


def test_download_notices_a_cut_off_transfer():
    client, session = make_client({"/Items/1/Download": StreamResponse([b"ab", b"c"], 3)})
    assert b"".join(client.download("1")) == b"abc"
    session.responses["/Items/1/Download"] = StreamResponse([b"ab"], 3)
    with pytest.raises(requests.ConnectionError):
        list(client.download("1"))
    assert SERVER  # die Adresse enthält keinen Token, der geht als Header mit
    assert all("token" not in path.lower() for _, path, _, _ in session.calls)


def test_login_page_is_no_music():
    page = StreamResponse([b"<html>"], 6, "text/html; charset=utf-8")
    client, _ = make_client({"/Items/1/Download": page})
    with pytest.raises(requests.ConnectionError):
        list(client.download("1"))


# --- Downloader --------------------------------------------------------------


def test_downloads_everything_and_skips_it_the_second_time(tmp_path):
    tracks = [track("1", "Eins", track_no=1001), track("2", "Zwei", track_no=2001), track("weg")]
    client = Files({"1": b"abc", "2": b"defg"})
    downloader = Downloader(client)
    plan = make_plan(client, tracks, tracks, tmp_path)
    assert (len(plan.items), plan.present, plan.missing, plan.size) == (2, 0, 1, 7)
    assert downloader.add(plan) == 2
    result = finish(downloader)
    assert (result.saved, result.failed, result.aborted) == (2, 0, False)
    assert files_in(tmp_path) == ["Artist/Album/1-01 Eins.flac", "Artist/Album/2-01 Zwei.flac"]
    assert (tmp_path / "Artist/Album/2-01 Zwei.flac").read_bytes() == b"defg"
    assert downloader.status is None

    plan = make_plan(client, tracks, tracks, tmp_path)
    assert (len(plan.items), plan.present) == (0, 2)


def test_one_failure_does_not_stop_the_rest(tmp_path):
    tracks = [track("1", "Eins"), track("2", "Zwei")]
    client = Files({"1": http_error(500), "2": b"ok"})
    downloader = Downloader(client)
    downloader.add(make_plan(client, tracks, tracks, tmp_path))
    result = finish(downloader)
    assert (result.saved, result.failed, result.aborted) == (1, 1, False)
    assert files_in(tmp_path) == ["Artist/Album/05 Zwei.flac"]


@pytest.mark.parametrize("error, tries", [
    (http_error(403), 1),
    (OSError("Platte voll"), 1),
    (requests.ConnectionError("weg"), downloads.MAX_FAILURES),
])
def test_gives_up(tmp_path, error, tries):
    tracks = [track(str(i), f"T{i}") for i in range(9)]
    client = Files({t.id: error for t in tracks})
    downloader = Downloader(client)
    downloader.add(make_plan(client, tracks, tracks, tmp_path))
    result = finish(downloader)
    assert result.aborted and result.error is error
    assert len(client.requested) == tries
    assert files_in(tmp_path) == []


@pytest.mark.parametrize("code", [errno.ENAMETOOLONG, errno.ENOENT, errno.EACCES])
def test_unwritable_file_does_not_stop_the_rest(tmp_path, code):
    # Unter Windows z.B. ein Pfad mit mehr als 260 Zeichen
    # - gern gleich ein ganzes Album, weil der Ordnername so lang ist
    tracks = [track(str(i), f"T{i}") for i in range(12)]
    data = {t.id: OSError(code, "geht nicht") for t in tracks}
    client = Files({**data, "0": b"abc", "11": b"ghi"})
    downloader = Downloader(client)
    downloader.add(make_plan(client, tracks, tracks, tmp_path))
    result = finish(downloader)
    assert (result.saved, result.failed, result.aborted) == (2, 10, False)


def test_full_disk_stops_at_once(tmp_path):
    tracks = [track(str(i), f"T{i}") for i in range(4)]
    client = Files({t.id: OSError(errno.ENOSPC, "voll") for t in tracks})
    downloader = Downloader(client)
    downloader.add(make_plan(client, tracks, tracks, tmp_path))
    assert finish(downloader).aborted
    assert client.requested == ["0"]


def test_file_in_place_of_a_folder(tmp_path):
    (tmp_path / "Artist").write_bytes(b"")
    tracks = [track("1", "Eins"), track("2", "Zwei", artist="Other")]
    client = Files({"1": b"abc", "2": b"def"})
    downloader = Downloader(client)
    downloader.add(make_plan(client, tracks, tracks, tmp_path))
    result = finish(downloader)
    assert (result.saved, result.failed, result.aborted) == (1, 1, False)
    assert files_in(tmp_path) == ["Artist", "Other/Album/05 Zwei.flac"]


def test_wrong_size_on_the_server_makes_no_copies(tmp_path):
    # Server hat die Datei seit einer Änderung noch nicht neu eingelesen
    tracks = [track("1", "Eins")]
    client = Files({"1": b"abc"})
    client.fetch_files = lambda ids: {"1": (99, "flac")}
    for _ in range(3):
        downloader = Downloader(client)
        downloader.add(make_plan(client, tracks, tracks, tmp_path))
        assert finish(downloader).saved == 1
        assert files_in(tmp_path) == ["Artist/Album/05 Eins.flac"]


def test_cancel_removes_the_partial_file(tmp_path):
    tracks = [track("1", "Eins"), track("2", "Zwei")]
    client = Files({"1": b"abc", "2": b"def"})
    client.gate = threading.Event()
    downloader = Downloader(client)
    plan = make_plan(client, tracks, tracks, tmp_path)
    downloader.add(plan)
    assert downloader.add(plan) == 0  # ist schon eingereiht
    for _ in range(500):
        if files_in(tmp_path):
            break
        time.sleep(0.01)
    assert files_in(tmp_path) == ["Artist/Album/05 Eins.flac.part"]
    downloader.cancel()
    assert downloader.add(plan) is None
    client.gate.set()
    result = finish(downloader)
    assert result.cancelled and result.saved == 0
    assert client.requested == ["1"]
    assert files_in(tmp_path) == []


# --- Oberfläche --------------------------------------------------------------

DATA = {t.id: t.id.encode() * 3 for t in TRACKS}


async def choose(app, pilot, key):
    await pilot.press("d")
    await pilot.pause()
    screen = app.screen
    assert isinstance(screen, app_module.DownloadScreen)
    keys = [k for k, _ in screen._choices]
    view = screen.query_one("#download-list", ListView)
    assert app.focused is view
    view.index = keys.index(key)
    await pilot.pause()
    await pilot.press("enter")
    await pilot.pause()
    return keys


async def wait_for(pilot, condition):
    for _ in range(300):
        if condition():
            return
        await pilot.pause(0.02)
    raise AssertionError("nicht eingetreten")


@pytest.mark.parametrize("key, count", [("track", 1), ("album", 3), ("all", 5)])
def test_dialog_downloads_the_choice(tmp_path, key, count):
    async def scenario(app, pilot):
        await select_row(app, pilot, "a3")
        assert await choose(app, pilot, key) == ["track", "album", "all"]
        await wait_for(pilot, lambda: len(files_in(tmp_path)) == count and not app.downloader.status)

    run_app(scenario, client=Files(DATA), config={"download_dir": str(tmp_path)})


def test_dialog_offers_the_search_hits(tmp_path):
    async def scenario(app, pilot):
        app._apply_search("ei")  # Zwei, Eins, Einzeln, Drei
        await pilot.pause()
        assert "shown" in await choose(app, pilot, "shown")
        await wait_for(pilot, lambda: len(files_in(tmp_path)) == 4 and not app.downloader.status)

    run_app(scenario, client=Files(DATA), config={"download_dir": str(tmp_path)})


@pytest.mark.parametrize("answer, count", [("enter", 5), ("escape", 0)])
def test_big_download_asks_first(tmp_path, monkeypatch, answer, count):
    monkeypatch.setattr(app_module, "CONFIRM_DOWNLOAD", 1)

    async def scenario(app, pilot):
        await choose(app, pilot, "all")
        await wait_for(pilot, lambda: isinstance(app.screen, app_module.ConfirmScreen))
        await pilot.pause()
        assert files_in(tmp_path) == []
        assert app.screen.query_one("#confirm").region.bottom <= 24
        await pilot.press(answer)
        await wait_for(pilot, lambda: len(files_in(tmp_path)) == count and not app.downloader.status)

    run_app(scenario, client=Files(DATA), config={"download_dir": str(tmp_path)})


def test_too_little_space_downloads_nothing(tmp_path, monkeypatch):
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(downloads.shutil, "disk_usage", lambda path: usage(10, 9, 1))
    client = Files(DATA)

    async def scenario(app, pilot):
        await choose(app, pilot, "all")
        await wait_for(pilot, lambda: not app._planning)
        await pilot.pause()
        assert app.downloader.status is None and client.requested == []

    run_app(scenario, client=client, config={"download_dir": str(tmp_path)})


def test_queued_tracks_do_not_need_the_space_twice(tmp_path, monkeypatch):
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(downloads.shutil, "disk_usage", lambda path: usage(99, 0, 40))
    client = Files(DATA)  # 5 Titel zu 6 Bytes
    client.gate = threading.Event()

    async def scenario(app, pilot):
        notes = []
        app.notify = lambda message, **kwargs: notes.append(message)
        await choose(app, pilot, "all")
        await wait_for(pilot, lambda: "0/5" in app.sub_title)
        await choose(app, pilot, "all")
        await wait_for(pilot, lambda: not app._planning)
        assert notes[-1] == app_module.t("Wird schon heruntergeladen.")
        client.gate.set()
        await wait_for(pilot, lambda: not app.downloader.status)
        assert len(files_in(tmp_path)) == 5

    run_app(scenario, client=client, config={"download_dir": str(tmp_path)})


def test_progress_and_cancel_in_the_dialog(tmp_path):
    client = Files(DATA)
    client.gate = threading.Event()

    async def scenario(app, pilot):
        await choose(app, pilot, "all")
        await wait_for(pilot, lambda: "0/5" in app.sub_title)
        assert "cancel" in await choose(app, pilot, "cancel")
        client.gate.set()
        await wait_for(pilot, lambda: app.sub_title == "")
        assert files_in(tmp_path) == []

    run_app(scenario, client=client, config={"download_dir": str(tmp_path)})
