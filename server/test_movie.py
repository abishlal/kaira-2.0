"""Loading a movie with the real programs on a pretend second server: a good one lands in Jellyfin, and everything else is refused."""

import fcntl
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path[:0] = [str(Path(__file__).parent), str(Path(__file__).parent / "pretend")]
import gate  # noqa: E402
import link  # noqa: E402
import second  # noqa: E402
from machine import Machine  # noqa: E402
from movie_site import Site  # noqa: E402

GOOD = "Night.Train.2019.1080p.mkv"


class World:
    def __init__(self, folder):
        self.site = Site()
        self.m = Machine(folder, pretend_sites={"movies.test": list(self.site.address)})
        self.m.start()

    def ask(self, **request):
        r = subprocess.run([sys.executable, gate.__file__], input=json.dumps(request) + "\n", capture_output=True, text=True,
                           env=os.environ | {"GATE_SETTINGS": str(self.m.folder / "gate.json")}, timeout=60)
        return json.loads(r.stdout)

    def load(self, file, name="Night Train (2019)", key="k1", size=None):
        return self.ask(do="load", key=key, url=f"http://movies.test/{file}", name=name, size=len(self.site.files[file]) if size is None and file in self.site.files else size)

    def until(self, *states, key="k1", seconds=20):
        end = time.monotonic() + seconds
        while (s := self.ask(do="loading", key=key))["state"] not in states and time.monotonic() < end:
            time.sleep(0.05)
        return s

    def movies(self):
        return sorted(str(f.relative_to(self.m.folder / "movies")) for f in (self.m.folder / "movies").rglob("*") if f.is_file())

    def left(self):
        """What is still in the box, except how it ended."""
        return sorted(f.name for f in (self.m.folder / "box").rglob("*") if f.is_file() and f.name not in ("state.json", "lock") and f.suffix != ".json")


@pytest.fixture
def w(tmp_path):
    world = World(tmp_path)
    yield world
    world.m.backup(False)
    world.m.stop()
    world.site.close()


# ---------- a good one ----------
@pytest.mark.parametrize("file, ends", [(GOOD, "mkv"), ("Blue.Harbour.2021.mp4", "mp4"), ("Old.Lamp.1950.avi", "avi"), ("Strange.Words.2018.mkv", "mkv")])
def test_a_good_movie_lands_in_jellyfin(w, file, ends):
    assert w.load(file) == {"state": "busy"}
    done = w.until("done", "failed")
    assert done["state"] == "done" and done["shown"] and done["seconds"] >= 88 * 60 and w.movies() == [f"Night Train (2019)/Night Train (2019).{ends}"]
    assert w.left() == [] and not list((w.m.folder / "box").glob("k1/*")) and "movies.test" not in (w.m.folder / "box/k1.json").read_text()   # the link is gone
    assert w.ask(do="loading", key="k1")["state"] == "done" and w.load(file) == {"state": "busy"} and w.until("done")["state"] == "done" and len(w.movies()) == 1   # asked twice, loaded once


def _inside(w):
    """What the made-up ffmpeg wrote."""
    return json.loads(next((w.m.folder / "movies").rglob("*.*")).read_bytes().split(b"PRETEND ", 1)[1].split(b"\n", 1)[0])


@pytest.mark.parametrize("file, sounds", [(GOOD, ["eng", "tam*"]), ("Blue.Harbour.2021.mp4", ["eng", "tam*"]), ("Odd.Languages.mkv", ["", "*", "pt-BR"])])
def test_the_languages_come_along_and_nothing_else_that_was_written_in_it(w, file, sounds):
    w.load(file)
    assert w.until("done", "failed")["state"] == "done" and _inside(w)["languages"] == sounds   # * is the one that is played by itself


@pytest.mark.parametrize("file, there, lost", [("Good.Words.mkv", "subrip", 0), ("Strange.Words.2018.mkv", "", 1), ("Broken.Words.mkv", "", 1)])
def test_subtitles_that_dont_fit_dont_stop_the_movie(w, file, there, lost):
    w.load(file)
    done = w.until("done", "failed")
    assert done["state"] == "done" and done["lost"] == lost and _inside(w)["subtitles"] == there


def test_a_good_one_isnt_touched_while_the_loader_still_tidies_up(w):
    """It takes a moment to delete a big file, and somebody can ask just then."""
    folder = _done(w)
    with open(folder / "lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        now = w.ask(do="loading", key="k1")
        assert now["state"] == "busy" and w.movies() == []
    assert w.until("done", "failed")["state"] == "done" and len(w.movies()) == 1


def test_if_jellyfin_doesnt_show_it_the_user_hears_that(w):
    w.m.sees = False
    w.load(GOOD)
    done = w.until("done", "failed")
    assert done["state"] == "done" and not done["shown"]


def test_how_far_it_is(w):
    w.site.speed = 1_500_000
    w.load(GOOD)
    time.sleep(0.8)
    now = w.ask(do="status")["loading"]
    assert len(now) == 1 and now[0]["name"] == "Night Train (2019)" and 0 < now[0]["loaded"] < now[0]["size"] == 3_000_000
    assert w.ask(do="off", seen=[]) == {"error": "A movie is being loaded now: Night Train (2019)."}
    assert w.until("done")["state"] == "done"


# ---------- what is refused ----------
@pytest.mark.parametrize("file, why", [
    ("page", "a web page"), ("program.mkv", "a Windows program"), ("linux.mp4", "a Linux program"), ("script.mkv", "a script"), ("packed.mkv", "a ZIP"), ("packed.rar", "a RAR"), ("song.mp4", "a song"),
    ("list.mkv", "a playlist"), ("movie.torrent", "a torrent"), ("empty.mkv", "an empty file"), ("broken.mkv", "isn't a good one"), ("silent.mkv", "no sound"), ("black.mkv", "no picture"),
    ("half.mkv", "no picture further in"), ("end.mkv", "ends after 71 of 102 minutes"), ("end.avi", "ends after 71 of 102 minutes"), ("stuffed.mkv", "wasn't a movie"), ("home", "home network"), ("round", "again and again"), ("over.mkv", "doesn't let me in"), ("gone.mkv", "nothing behind")])
def test_what_isnt_a_movie_is_never_kept(w, file, why):
    w.load(file)
    s = w.until("done", "failed")
    assert s["state"] == "failed" and why in s["text"] and w.movies() == [] and w.left() == []


def test_another_file_after_the_yes_is_refused(w):
    for later in (b"MZ" + b"\0" * 2_999_998, w.site.files["Blue.Harbour.2021.mp4"][:2_000_000]):
        w.site.later = {GOOD: later}
        key = f"k{len(later)}"
        w.load(GOOD, key=key)
        s = w.until("done", "failed", key=key)
        assert s["state"] == "failed" and ("Windows program" in s["text"] or "another file" in s["text"]) and w.movies() == []


def test_a_short_one_waits_for_the_users_word(w):
    for key, keeps in (("k1", True), ("k2", False)):
        w.load("Short.Trip.2020.mkv", name=f"Short Trip {key}", key=key)
        s = w.until("short", "done", "failed", key=key)
        assert s["state"] == "short" and s["seconds"] == 720 and not [f for f in w.movies() if key in f]
        w.ask(do="keep" if keeps else "drop", key=key)
        if keeps:
            assert w.until("done", key=key)["state"] == "done"
    assert w.movies() == ["Short Trip k1/Short Trip k1.mkv"] and w.left() == [] and w.ask(do="loading", key="k2") == {"state": "none"}


def test_there_has_to_be_enough_space(w):
    free = os.statvfs(w.m.folder).f_bavail * os.statvfs(w.m.folder).f_frsize
    assert "enough space" in w.load(GOOD, size=free)["error"]
    w.m.settings["keep_free_gb"] = free / 1e9 + 5
    w.m.save()
    assert "for your backups" in w.load(GOOD)["error"] and w.movies() == []


@pytest.mark.parametrize("name, folder", [("../../etc/Night", "etcNight"), ("/tmp/x", "tmpx"), ("..", None), ("", None), ("a\x00b", "ab"), ("Night: Train?", "Night Train")])
def test_a_name_cant_lead_anywhere_else(w, name, folder):
    answer = w.load(GOOD, name=name)
    if folder is None:
        assert "needs a name" in answer["error"]
        return
    w.until("done", "failed")
    (only,) = w.movies()
    assert only.replace(" ", "").split("/")[0].strip(".").endswith(folder.replace(" ", "")) and len(only.split("/")) == 2


def test_an_old_movie_is_never_replaced(w):
    w.load(GOOD)
    w.until("done")
    assert "already" in w.load("Blue.Harbour.2021.mp4", key="k2")["error"] and len(w.movies()) == 1


@pytest.mark.parametrize("key", ["../k1", "a/b", "", None, "x" * 99, {"a": 1}])
def test_only_its_own_numbers(w, key):
    for do in ("load", "loading", "keep", "drop"):
        assert "error" in w.ask(do=do, key=key, url="http://movies.test/x", name="x")


# ---------- when something breaks ----------
def test_the_line_breaks_and_it_goes_on_where_it_was(w):
    w.site.breaks = 3
    w.load(GOOD)
    assert w.until("done", "failed")["state"] == "done"
    begins = [at for name, at in w.site.asked if name == GOOD]
    assert begins[0] == 0 and begins[1] >= 1_000_000 and len(begins) == 4


@pytest.mark.parametrize("off", [False, True])
def test_it_also_goes_on_if_nobody_knew_the_size_before(w, off):
    w.site.breaks = 2
    if off:
        w.site.breaks, w.site.speed = 0, 1_500_000
    w.ask(do="load", key="k1", url=f"http://movies.test/{GOOD}", name="Night Train", size=None)
    if off:
        time.sleep(0.9)
        w.m.stop(), w.m.start()
        w.site.speed = 0
    assert w.until("done", "failed")["state"] == "done"
    begins = [at for name, at in w.site.asked if name == GOOD]
    assert begins[0] == 0 and begins[-1] > 0


def test_a_site_that_cant_go_on_in_the_middle(w):
    w.site.breaks, w.site.whole = 1, True
    w.load(GOOD)
    assert w.until("done", "failed")["state"] == "done" and w.movies()


def test_a_line_that_never_holds(w):
    w.site.later = {GOOD: b""}
    w.load(GOOD)
    assert w.until("done", "failed")["state"] == "failed" and w.left() == []


def test_the_server_goes_off_in_the_middle_and_it_goes_on_later(w):
    w.site.speed = 1_500_000
    w.load(GOOD)
    time.sleep(0.9)
    w.m.stop()
    assert w.ask(do="loading", key="k1") == {"state": "off"}
    w.m.start()
    w.site.speed = 0
    assert w.until("done", "failed")["state"] == "done"
    assert [at for name, at in w.site.asked if name == GOOD][-1] > 0   # not from the beginning


def test_if_the_disk_gives_up_the_movie_isnt_called_bad(w):
    """Then the loader stops without a word about the movie, and goes on when the disk takes something again."""
    w.site.speed = 700_000
    w.load(GOOD)
    there, folder = second.Second(w.m.settings), w.m.folder / "box/k1"

    def wait(for_):
        end = time.monotonic() + 15
        while not for_() and time.monotonic() < end:
            time.sleep(0.05)
        return for_()
    assert wait(lambda: there._state("k1")["loaded"] > 0)
    folder.chmod(0o500)
    assert wait(lambda: not there._runs("k1")) and there._state("k1")["state"] == "busy" and there._state("k1")["text"] == "loads it" and (folder / "part").stat().st_size > 0
    folder.chmod(0o770)
    w.site.speed = 0
    assert w.until("done", "failed")["state"] == "done" and len(w.movies()) == 1
    assert [at for name, at in w.site.asked if name == GOOD][-1] > 0   # not from the beginning


def test_it_waits_for_the_backup(w):
    w.site.speed = 1_000_000
    w.load(GOOD)
    time.sleep(0.5)
    w.m.backup(True)
    time.sleep(0.6)
    now = [w.ask(do="loading", key="k1") for _ in range(2)]
    assert all(s["state"] == "busy" and "until the backup is done" in s["text"] for s in now) and now[0]["loaded"] == now[1]["loaded"]
    assert w.load(GOOD, key="k2") == {"error": second.BUSY}
    w.m.backup(False)
    w.site.speed = 0
    assert w.until("done", "failed")["state"] == "done"


def test_stopping_it_leaves_nothing(w):
    w.site.speed = 500_000
    w.load(GOOD)
    time.sleep(0.5)
    w.ask(do="drop", key="k1")
    assert w.ask(do="status")["loading"] == [] and w.left() == [] and w.movies() == [] and not list((w.m.folder / "box").iterdir())


def test_a_loader_that_doesnt_start_is_told(w):
    w.m.settings["loader"] = ["false"]
    w.m.save()
    w.load(GOOD)
    assert "doesn't work on the second server" in w.until("failed", "done")["text"]


# ---------- if something in the box was broken into ----------
def _done(w):
    """Everything as after a good check, so a test can change what the box says."""
    folder = w.m.folder / "box/k1"
    w.m.settings["loader"] = ["true"]
    w.m.save()
    w.load(GOOD)
    (folder / "out.mkv").write_bytes(b"x")
    (folder / "state.json").write_text(json.dumps({"state": "checked", "out": "out.mkv", "seconds": 6000, "height": 1080, "width": 1920}))
    return folder


def test_the_box_cant_bring_out_another_file(w):
    secret = w.m.folder / "jellyfin-key"
    for make in (lambda f: f.symlink_to(secret), lambda f: f.hardlink_to(secret), lambda f: os.mkfifo(f)):
        folder = _done(w)
        (folder / "out.mkv").unlink()
        make(folder / "out.mkv")
        assert "Something is wrong" in w.ask(do="loading", key="k1")["error"] and w.movies() == [] and secret.exists()
        w.ask(do="drop", key="k1")
        assert secret.exists()


@pytest.mark.parametrize("said", ['{"state": "checked", "out": "../../jellyfin-key"}', '{"state": "checked", "out": "/etc/passwd"}', "[]", "{", '{"state": ["x"]}', "x" * 50_000, '{"state": "checked", "out": 5}'])
def test_what_the_box_says_cant_choose_a_file(w, said):
    folder = _done(w)
    (folder / "out.mkv").unlink()
    (folder / "state.json").write_text(said)
    (folder / "job.json").write_text(json.dumps({"name": "../../elsewhere", "url": "x"}))
    answer = w.ask(do="loading", key="k1")
    assert ("error" in answer or answer["state"] in ("busy", "failed")) and w.movies() == [] and (w.m.folder / "jellyfin-key").exists()


def test_a_box_that_says_nothing_sensible_doesnt_hang(w):
    folder = _done(w)
    (folder / "state.json").unlink()
    os.mkfifo(folder / "state.json")
    (folder / "lock").unlink(missing_ok=True)
    os.mkfifo(folder / "lock")
    begin = time.monotonic()
    w.ask(do="loading", key="k1"), w.ask(do="status")
    assert time.monotonic() - begin < 3


def test_the_rules_for_addresses_hold_in_the_box_too(w):
    """A site that was fine when the user said yes sends on to their home when it's loaded."""
    assert link.PRETEND == {}   # only the loader of a test knows the pretend site
    w.load("home", size=5)
    assert "home network" in w.until("failed", "done")["text"]
