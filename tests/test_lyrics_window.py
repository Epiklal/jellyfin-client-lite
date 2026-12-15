"""Songtext-Fenster: Lesen der Dateien, Position, aktuelle Zeile (ohne Qt)."""

import json
import os
import subprocess
import sys

import pytest

from jfclite import lyrics_window as lw


def state(**extra):
    data = {"pid": os.getpid(), "id": "a", "title": "Song", "position": 10.0,
            "duration": 100.0, "paused": False, "updated": 1000.0}
    data.update(extra)
    return json.dumps(data)


def test_state_of_running_app():
    assert lw.parse_state(state())["title"] == "Song"


def test_state_of_crashed_app_is_ignored():
    assert lw.parse_state(state(pid=2**22 + 12345)) is None


def test_empty_state_means_not_running():
    assert lw.parse_state(None) is None
    assert lw.parse_state("  ") is None


def test_half_written_state_raises():
    with pytest.raises(ValueError):
        lw.parse_state('{"pid": 1')


def test_lyrics_only_for_matching_track():
    raw = json.dumps({"id": "a", "lines": [[1.5, "eins"], [None, "zwei"]]})
    assert lw.parse_lyrics(raw, "a") == [[1.5, "eins"], [None, "zwei"]]
    assert lw.parse_lyrics(raw, "b") is None
    assert lw.parse_lyrics("kaputt", "a") is None


def test_position_counts_on_while_playing():
    np = json.loads(state())
    assert lw.current_position(np, now=1002.5) == pytest.approx(12.5)
    assert lw.current_position(np, now=5000) == 100.0  # nicht über das Ende
    np["paused"] = True
    assert lw.current_position(np, now=1002.5) == 10.0
    assert lw.current_position(None) == 0.0


def test_lyric_index():
    lines = [[0.0, "a"], [5.0, "b"], [9.0, "c"]]
    assert lw.lyric_index(lines, 4.0) == 0
    assert lw.lyric_index(lines, 4.9) == 1  # etwas früher, wie im Widget
    assert lw.lyric_index(lines, 50) == 2
    assert lw.lyric_index([[3.0, "a"]], 0) == -1
    assert lw.lyric_index([[None, "a"], [None, "b"]], 10) == -1


def test_format_time():
    assert lw.format_time(0) == "0:00"
    assert lw.format_time(152.9) == "2:32"
    assert lw.format_time(-3) == "0:00"


def test_mpris_names_from_list_names():
    out = '''array [
      string "org.freedesktop.DBus"
      string "org.mpris.MediaPlayer2.mpv"
      string "org.mpris.MediaPlayer2.mpv.instance8261"
      string "org.mpris.MediaPlayer2.firefox.instance_1_2"
   ]'''
    assert lw.mpris_names(out) == ["org.mpris.MediaPlayer2.mpv",
                                   "org.mpris.MediaPlayer2.mpv.instance8261"]


def test_pid_alive():
    assert lw.pid_alive(os.getpid())
    assert not lw.pid_alive(None)
    assert not lw.pid_alive(0)
    assert not lw.pid_alive("x")


def test_pid_alive_after_exit():
    # beendeter Prozess gilt als weg (unter Windows ohne Strg+C an uns selbst)
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    assert proc.wait(timeout=30) == 0
    assert not lw.pid_alive(proc.pid)
