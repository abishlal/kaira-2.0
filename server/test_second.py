"""The way to the second server, with a pretend one on this PC (see pretend/machine.py): waking it, asking how it is, and switching it off."""

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path[:0] = [str(Path(__file__).parent), str(Path(__file__).parent / "pretend")]
import gate  # noqa: E402
import second  # noqa: E402
from machine import Machine  # noqa: E402


@pytest.fixture
def m(tmp_path):
    machine = Machine(tmp_path)
    yield machine
    machine.backup(False)
    machine.stop()


def ask(m, **request):
    """As the desk asks: through the program, with one line."""
    r = subprocess.run([sys.executable, str(Path(gate.__file__))], input=json.dumps(request) + "\n", capture_output=True, text=True,
                       env=os.environ | {"GATE_SETTINGS": str(m.folder / "gate.json")}, timeout=60)
    return json.loads(r.stdout)


def test_on_and_off_ten_times_in_a_row(m):
    for n in range(1, 11):
        assert ask(m, do="status")["on"] is False
        assert ask(m, do="wake") == {"state": "done", "text": "The second server is on, and Jellyfin is ready."} and m.on and m.calls >= n
        there = ask(m, do="status")
        assert there["on"] and there["jellyfin"] and there["watching"] == [] and there["backup"] is False and there["free"] > 0
        assert ask(m, do="off", seen=[]) == {"state": "done", "text": "The second server is off."} and not m.on and m.times_off == n


def test_an_answer_that_gets_lost_while_it_goes_off(m):
    """The way there can be cut before the answer is through. Then only looking tells whether it's off."""
    talk = m.gate["talk"]
    m.start()
    m.gate["talk"] = ["sh", "-c", '"$@" > /dev/null', "sh", *talk]
    m.save()
    assert ask(m, do="off", seen=[]) == {"state": "done", "text": "The second server is off."} and not m.on and m.times_off == 1
    m.start()
    m.gate["talk"] = ["sh", "-c", "cat > /dev/null"]   # nothing there takes the request
    m.save()
    assert "still on" in ask(m, do="off", seen=[])["error"] and m.on


def test_it_never_goes_off_while_the_backup_needs_it(m):
    ask(m, do="wake")
    m.backup(True)
    for _ in range(10):
        assert ask(m, do="off", seen=[]) == {"error": second.BUSY} and m.on
    assert ask(m, do="status")["backup"] is True
    m.backup(False)
    assert ask(m, do="off", seen=[])["state"] == "done"


def test_at_the_time_of_the_nightly_backup_nothing_is_changed(m, monkeypatch):
    m.start()
    g = gate.Gate(m.gate | {"backup": {"program": "nothing-like-this", "from": "03:45", "to": "04:15", "switches_it_off": "it goes off at 4"}})
    for at, free, late in (("03:44", True, True), ("03:45", False, False), ("04:14", False, False), ("04:15", True, False), ("22:59", True, False),
                           ("23:00", True, True), ("00:30", True, True)):
        monkeypatch.setattr(gate.time, "strftime", lambda _f, at=at: at)
        s = g.status()
        assert bool(s["busy"]) is not free and bool(s["late"]) is late, at
        if not free:
            with pytest.raises(gate.Refused, match="nightly backup"):
                g.off([])
    monkeypatch.setattr(gate.time, "strftime", lambda _f: "03:50")
    m.stop()
    with pytest.raises(gate.Refused, match="nightly backup"):
        g.wake()
    assert not m.on
    running = subprocess.Popen(["bash", "-c", "exec -a /the-real-backup.sh sleep 60"])
    try:
        time.sleep(0.2)
        g = gate.Gate(m.gate | {"backup": {"program": "/the-real-backup.sh"}})
        assert "running right now" in g.status()["busy"]
    finally:
        running.kill()


def test_who_began_to_watch_in_the_meantime_isnt_cut_off(m):
    ask(m, do="wake")
    m.playing = [("Night Train", "the TV")]
    assert ask(m, do="status")["watching"] == ["Night Train on the TV"]
    assert ask(m, do="off", seen=[]) == {"error": "Somebody is watching now: Night Train on the TV."} and m.on
    assert ask(m, do="off", seen=["Night Train on the TV"])["state"] == "done" and not m.on   # the user knew, and wanted it


def test_without_the_key_it_cant_tell_who_is_watching(m):
    ask(m, do="wake")
    (m.folder / "jellyfin-key").write_text("wrong")
    m.playing = [("Night Train", "the TV")]
    assert ask(m, do="status")["watching"] is None
    (m.folder / "jellyfin-key").unlink()
    assert ask(m, do="status")["watching"] is None and ask(m, do="off", seen=None)["state"] == "done"


def test_if_it_doesnt_wake_up_the_user_hears_that(m):
    m.dead = True
    m.gate["speed"] = 0.005
    m.save()
    answer = ask(m, do="wake")
    assert answer["state"] == "failed" and "doesn't wake up" in answer["text"] and m.calls >= 5   # one call can get lost


def test_without_jellyfin_it_says_so(m, tmp_path):
    m.jellyfin_s = 4   # longer than it waits here
    threading.Thread(target=m.start, daemon=True).start()
    m.gate["speed"] = 0.005
    m.save()
    assert ask(m, do="wake") == {"state": "done", "text": "The second server is on, but Jellyfin doesn't answer there yet."}


def test_without_the_disk_of_the_movies_all_the_rest_still_works(m):
    """It's at a USB cable. If that is out, only its empty folder is there."""
    m.settings["disk"] = str(m.folder)
    m.save()
    assert "the disk with your movies doesn't answer" in (woken := ask(m, do="wake"))["text"] and woken["state"] == "done"
    there = ask(m, do="status")
    assert there["on"] and there["jellyfin"] and there["disk"] is False and there["free"] == 0 and there["loading"] == []
    for do in ("load", "keep", "drop"):
        assert ask(m, do=do, key="k1", url="http://movies.test/a.mkv", name="A", size=1) == {"error": second.NO_DISK}
    assert ask(m, do="loading", key="k1") == {"state": "off", "text": second.NO_DISK}
    assert not list((m.folder / "box").iterdir()) and ask(m, do="off", seen=[])["state"] == "done"


def test_a_disk_that_takes_nothing_more_counts_as_gone(m, monkeypatch):
    s = second.Second(m.settings)
    assert s.disk()
    real = os.statvfs

    def only_to_read(path):
        now = list(real(path))
        now[8] |= os.ST_RDONLY
        return os.statvfs_result(now)
    monkeypatch.setattr(second.os, "statvfs", only_to_read)
    assert not s.disk()

    def gave_up(_path):
        raise OSError(second.errno.EIO, "Input/output error")
    monkeypatch.setattr(second.os, "statvfs", gave_up)
    assert not s.disk()


def test_a_restart_in_between_isnt_off(m):
    """A server that only restarts is away for a moment, too."""
    m.start()
    g = gate.Gate(m.gate)
    looks = iter([True, False, False, True, False, False, False])
    g.on = lambda: next(looks)
    g.ask = lambda **_: {"ok": True}
    assert g.off([])["state"] == "done" and next(looks, "all used") == "all used"


@pytest.mark.parametrize("request_", [{"do": "shell"}, {"do": "off; reboot"}, {}, [], "status", {"do": None}])
def test_nothing_else_can_be_asked_for(m, request_):
    for program, settings in ((gate, "GATE_SETTINGS"), (second, "SECOND_SETTINGS")):
        file = m.folder / ("gate.json" if program is gate else "second.json")
        r = subprocess.run([sys.executable, program.__file__], input=json.dumps(request_) + "\n", capture_output=True, text=True,
                           env=os.environ | {settings: str(file)}, timeout=20)
        assert list(json.loads(r.stdout)) == ["error"] and not m.off_word.exists()
