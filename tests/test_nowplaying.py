"""Datei fürs Panel-Widget: Inhalt, nur bei Änderungen schreiben, Fehler schlucken."""

import json
import os

from jfclite import nowplaying
from jfclite.nowplaying import NowPlayingFile


def test_writes_track_and_line(tmp_path):
    path = tmp_path / "sub" / "np.json"
    NowPlayingFile(path).update("Song", "Band", "Hallo Welt", False)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["title"] == "Song"
    assert data["artist"] == "Band"
    assert data["line"] == "Hallo Welt"
    assert data["synced"] is True
    assert data["paused"] is False
    assert data["pid"] == os.getpid()
    assert not path.with_suffix(".tmp").exists()


def test_keeps_umlauts_readable(tmp_path):
    path = tmp_path / "np.json"
    NowPlayingFile(path).update("Über", "Ärzte", "schön", True)
    assert "Über" in path.read_text(encoding="utf-8")


def test_writes_only_on_change(tmp_path):
    path = tmp_path / "np.json"
    np = NowPlayingFile(path)
    np.update("Song", "Band", None, False)
    path.unlink()
    np.update("Song", "Band", None, False)
    assert not path.exists()
    np.update("Song", "Band", None, True)
    assert path.exists()


def test_clear_removes_the_file_and_forgets_the_state(tmp_path):
    path = tmp_path / "np.json"
    np = NowPlayingFile(path)
    np.update("Song", "Band", "", False)
    np.clear()
    assert not path.exists()
    np.clear()  # schon weg - kein Fehler
    np.update("Song", "Band", "", False)
    assert path.exists()


def test_unwritable_location_is_ignored(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("")
    NowPlayingFile(blocker / "np.json").update("Song", "Band", "x", False)


def test_default_path_uses_the_runtime_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    assert nowplaying.default_path() == tmp_path / "jellyfin-client-lite" / "now-playing.json"
    monkeypatch.delenv("XDG_RUNTIME_DIR")
    assert nowplaying.default_path() == nowplaying.CACHE_DIR / "now-playing.json"


def test_position_and_details(tmp_path):
    path = tmp_path / "np.json"
    NowPlayingFile(path).update(
        "Song", "Band", "x", False, track_id="t1", album="Platte", index=3,
        position=12.345, duration=180.0, mpv_pid=4242,
    )
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["id"] == "t1"
    assert data["album"] == "Platte"
    assert data["index"] == 3
    assert data["position"] == 12.35
    assert data["duration"] == 180.0
    assert data["mpv_pid"] == 4242
    assert data["updated"] > 0


def test_position_is_written_once_per_second(tmp_path):
    path = tmp_path / "np.json"
    np = NowPlayingFile(path)
    np.update("Song", "Band", None, False, position=10.1)
    path.unlink()
    np.update("Song", "Band", None, False, position=10.6)
    assert not path.exists()
    np.update("Song", "Band", None, False, position=11.0)
    assert path.exists()


def test_lyrics_belong_to_their_track(tmp_path):
    path = tmp_path / "np.json"
    np = NowPlayingFile(path)
    np.set_lyrics("t1", [(0.0, "Eins"), (5.5, "Zwei")])
    lyrics = json.loads(np.lyrics_path.read_text(encoding="utf-8"))
    assert lyrics == {"id": "t1", "lines": [[0.0, "Eins"], [5.5, "Zwei"]]}
    np.update("Song", "Band", "Eins", False, track_id="t1")
    assert json.loads(path.read_text(encoding="utf-8"))["lyrics"] == "t1"
    # Nächster Titel, Songtext noch nicht geladen: kein falscher Verweis
    np.update("Anderes", "Band", None, False, track_id="t2")
    assert json.loads(path.read_text(encoding="utf-8"))["lyrics"] == ""


def test_cover_replaces_the_previous_one(tmp_path):
    path = tmp_path / "np.json"
    np = NowPlayingFile(path)
    np.set_cover("abc", b"jpeg1")
    first = np.cover_path
    assert first.read_bytes() == b"jpeg1"
    np.set_cover("../d e f", b"jpeg2")
    assert not first.exists()
    assert np.cover_path.parent == tmp_path  # nichts außerhalb des Ordners
    assert np.cover_path.name == "cover-def.jpg"
    np.update("Song", "Band", None, False)
    assert json.loads(path.read_text(encoding="utf-8"))["cover"] == str(np.cover_path)
    np.set_cover("ghi", None)  # Titel ohne Cover
    assert np.cover_path is None
    assert list(tmp_path.glob("cover-*")) == []


def test_clear_removes_everything(tmp_path):
    np = NowPlayingFile(tmp_path / "np.json")
    np.update("Song", "Band", None, False)
    np.set_lyrics("t1", [])
    np.set_cover("abc", b"x")
    np.clear()
    assert [p for p in tmp_path.iterdir() if p.is_file()] == []
