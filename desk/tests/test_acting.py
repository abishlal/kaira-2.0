"""Changes on the user's server: what the user is asked, that a Yes does exactly that once, and what happens when it takes long or
is cut off. The program on the server is pretended here; the real one is tried in server/pretend."""

import asyncio
import json
import time

import httpx2
import pytest

import acting
import core
import main
import watch
from acting import Hands
from actions import Refused
from conftest import AGENTS
from store import Store
from versions import Versions, big_step, is_newer, place

APP = {"may": ["restart", "stop", "start", "update"], "behind": {}, "comes_back": True, "data": False}


class Server:
    """Answers like server/hands.py. `takes`: how long a change needs. `cut`: it's killed in the middle."""

    def __init__(self):
        self.apps = {"site": {**APP, "name": "Portfolio", "containers": {"portfolio": "running (healthy)"}, "image": "you/site", "version": "1.0.0"},
                     "vault": {**APP, "name": "Passwords", "containers": {"passwords": "running"}, "image": "you/vault", "version": "2.5.1",
                               "data": True, "careful": "You can't open your passwords in the meantime."},
                     "photos": {**APP, "name": "Imagio", "containers": {"imagio_server": "running", "imagio_ml": "running"},
                                "behind": {"imagio_postgres": "running"}, "image": "you/photos", "version": "v1.3.3", "data": True,
                                "when_off": "The nightly backup reports a problem as long as it's off."},
                     "game": {**APP, "name": "Game", "containers": {"game-client-1": "running"}, "image": "you/game", "version": "latest"}}
        self.busy, self.can_update, self.takes, self.cut, self.broken, self.refuses = "", True, 0, False, False, ""
        self.asked, self.done, self.old = [], {}, ["you/vault:2.5.0"]

    def updated(self, app, before, at):
        """From here on it can go back, and there's something to tidy up."""
        a = self.apps[app]
        self.apps[app] = a | {"back": {"version": before, "at": at}, "left_over": 1.25e9, "may": [*APP["may"], "go_back", "tidy"]}

    async def one(self, reader, writer):
        r = json.loads(await reader.readline())
        self.asked.append(r)
        try:
            if (answer := await self.answer(r)) is not None:
                writer.write(json.dumps(answer).encode() + b"\n")
        finally:
            writer.close()

    async def answer(self, r):
        if r["do"] == "apps":
            return {"busy": self.busy, "can_update": self.can_update, "apps": self.apps}
        if r["do"].startswith("check_"):
            back = self.apps[r["app"]].get("back", {})
            return {"error": self.refuses} if self.refuses else {"ok": True, "copied": back.get("at", 0) + 0.5, "old": self.old, "copies": 2,
                                                                 "bytes": 1.25e9}
        if r["do"] == "result":
            return self.done.get(r["key"], {"state": "none", "text": ""})
        if self.refuses:
            return {"error": self.refuses}
        self.done[r["key"]] = {"state": "busy", "text": ""}
        await asyncio.sleep(self.takes)
        a = self.apps[r["app"]]
        if self.broken:
            self.done[r["key"]] = {"state": "failed", "text": f"{r['to']} didn't work: it doesn't answer. So I put {r['from']} back."}
        else:
            if r["do"] in ("update", "go_back"):
                a["version"] = r["to"]
                a.pop("back", None)
                a["may"] = [m for m in a["may"] if m != "go_back"]
            if r["do"] == "update":
                self.updated(r["app"], r["from"], time.time())
            a["containers"] = dict.fromkeys(a["containers"], "exited" if r["do"] == "stop" else "running")
            self.done[r["key"]] = {"state": "done", "text": f"{r['do']} {r['app']} is done."}
        return None if self.cut else self.done[r["key"]]

    def changes(self):
        return [r for r in self.asked if r["do"] in watch.CHANGES]


def registry(tags, made=None):
    """A place for images that asks for a pass, and gives its list in two parts. `made`: when a version was made, "" if nobody says."""
    made = made or {}
    def answer(request):
        if request.url.path == "/token":
            return httpx2.Response(200, json={"token": "anybody"})
        if request.url.host == "files.test":
            assert "Authorization" not in request.headers
            return httpx2.Response(200, json={"created": made[request.url.path[8:].replace("+", "/")], "config": {}})
        if request.headers.get("Authorization") != "Bearer anybody":
            return httpx2.Response(401, headers={"WWW-Authenticate": 'Bearer realm="https://auth.test/token",service="s",scope="x"'})
        image, kind, what = request.url.path.removeprefix("/v2/").rpartition("/")[0].rpartition("/") if "/tags/" not in request.url.path else ("",) * 3
        last = request.url.path.rpartition("/")[2]
        if what == "manifests" and last.startswith("sha256:"):   # the one for a usual server
            return httpx2.Response(200, json={"config": {"digest": last}, "layers": [{"size": 700}, {"size": 300}]})
        if what == "manifests":
            if f"{image}:{last}" not in made:
                return httpx2.Response(404)
            return httpx2.Response(200, json={"manifests": [
                {"digest": "sha256:other", "platform": {"os": "linux", "architecture": "arm64"}},
                {"digest": f"sha256:{image}:{last}".replace("/", "+"), "platform": {"os": "linux", "architecture": "amd64"}},
                {"digest": "sha256:proof", "platform": {"os": "unknown", "architecture": "unknown"}}]})
        if what == "blobs":   # these files are somewhere else, and the pass must not go there
            return httpx2.Response(307, headers={"Location": f"https://files.test/{last}"})
        have = tags.get(request.url.path.removeprefix("/v2/").removesuffix("/tags/list"), [])
        if "last=half" in str(request.url):
            return httpx2.Response(200, json={"tags": have[len(have) // 2:]})
        return httpx2.Response(200, json={"tags": have[:len(have) // 2]},
                               headers={"Link": f'<{request.url.path}?last=half&n=1000>; rel="next"'})
    return Versions(httpx2.MockTransport(answer))


TAGS = {"you/site": ["1.0.0", "1.1.0", "1.10.0", "1.2.0", "2.0.0", "latest", "2.1.0-beta", "3"],
        "you/vault": ["2.5.1", "2.5.2", "2.6.0", "2.6.0-alpine", "testing"], "you/photos": ["release", "v1.3.3", "v1.4.0", "v2.0.0"]}


class World:
    def __init__(self, folder):
        self.folder, self.server, self.now = folder, Server(), time.time()
        self.path = str(folder / "hands.sock")
        self.backup = f"=== Backup started\nBackup exit=0\n=== Backup finished: Thu {time.strftime('%b %d %I:%M:%S %p')} IST {time.strftime('%Y')}"
        self.start()

    async def look(self, word, params):
        return self.backup

    def start(self):
        store = Store(self.folder / "desk.db")
        self.hands = Hands(self.path, store, registry(TAGS), eyes=self)
        friday = core.load_agents(AGENTS)["friday"]
        friday = core.Agent("friday", "Friday", "x", tuple(a for a in friday.acting["actions"] if a != "quiet"), tuple(friday.acting["looks"]))
        self.desk = core.Desk(store, self.hands.actions, self.hands.looks, {"friday": friday}, lambda: self.now)
        self.desk.recover()
        self.store = store

    async def ask(self, action, text="Do it", **details):
        self.desk.stop_all(), self.desk.go()   # what was open before is over
        self.desk.add_job(f"k{time.monotonic()}", f"{text} {time.monotonic()}")
        job = self.desk.next_job("friday")
        await self.desk.ask((job["id"], job["turn"]), action, details, "It runs fine right now.")
        return self.last()

    def last(self):
        return self.store.one("SELECT * FROM asks ORDER BY id DESC LIMIT 1")

    def yes(self, ask=None):
        ask = ask or self.last()
        if self.desk.press("yes", ask["token"], ask["fingerprint"][:8]).startswith("This one is risky"):
            assert self.desk.press("sure", self.last()["sure"], ask["fingerprint"][:8]) == "Doing it now."

    async def settle(self, seconds=5):
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            if not await self.desk.step() and self.last()["state"] not in ("approved", "doing"):
                return self.last()
            await asyncio.sleep(0.01)
        return self.last()


@pytest.fixture
def world(tmp_path):
    def play(go):
        async def all_of_it():
            w = World(tmp_path)
            async with await asyncio.start_unix_server(w.server.one, w.path):
                await asyncio.wait_for(go(w), 20)
        asyncio.run(all_of_it())
    return play


# ---------- what the user reads, and what a Yes does ----------
def test_a_restart_waits_for_the_yes_and_happens_once(world):
    async def go(w):
        ask = await w.ask("restart", app="Imagio")
        assert ask["title"] == "restart Imagio" and "less than a minute" in ask["effect"] and not ask["risky"]
        await w.settle(0.1)
        assert not w.server.changes()
        w.yes()
        w.yes(ask)
        done = await w.settle()
        assert done["state"] == "done" and done["result"] == "restart photos is done."
        await w.settle(0.1)
        assert [(r["do"], r["app"]) for r in w.server.changes()] == [("restart", "photos")]
    world(go)


def test_a_no_changes_nothing(world):
    async def go(w):
        ask = await w.ask("stop", app="site")
        w.desk.press("no", ask["token"], ask["fingerprint"][:8])
        await w.settle(0.1)
        assert not w.server.changes()
    world(go)


@pytest.mark.parametrize("said", ["photos", "Imagio", "imagio_server", "IMAGIO", "imagio app", "imagio_postgres", "the Imagio site"])
def test_the_app_is_found_by_the_names_that_people_use(world, said):
    async def go(w):
        assert (await w.hands.app(said))[0] == "photos"
    world(go)


@pytest.mark.parametrize("said", ["portainer", "kaira-desk-1", "", "i", "photos; reboot", "a photo vault", "t_imagio", "Imagio 2",
                                  "my old imagio", "immi", "the app"])
def test_no_other_app_can_be_named(world, said):
    async def go(w):
        with pytest.raises(Refused):
            await w.ask("restart", app=said)
        assert not w.server.changes()
    world(go)


def test_what_a_stop_means_is_on_the_question(world):
    async def go(w):
        ask = await w.ask("stop", app="photos")
        assert ask["effect"] == ("it stays off until you ask me to start it or until the whole server restarts. "
                                 "The nightly backup reports a problem as long as it's off") and not ask["risky"]
        w.yes()
        await w.settle()
        with pytest.raises(Refused, match="off already"):
            await w.ask("stop", app="photos")
        ask = await w.ask("restart", app="photos")
        assert "off now and starts again" in ask["effect"]
        assert (await w.ask("start", app="photos"))["effect"] == "it runs again, with version v1.3.3"
    world(go)


def test_a_careful_app_needs_a_second_press_for_stop_and_update_only(world):
    async def go(w):
        assert not (await w.ask("restart", app="vault"))["risky"]
        ask = await w.ask("stop", app="vault")
        assert ask["risky"] and "can't open your passwords" in ask["effect"]
        w.desk.press("yes", ask["token"], ask["fingerprint"][:8])
        await w.settle(0.1)
        assert not w.server.changes()   # one press isn't enough
        assert (await w.ask("update", app="vault", version="2.5.2"))["risky"]
    world(go)


# ---------- an update ----------
def test_an_update_goes_from_the_version_on_the_question_to_the_one_on_it(world):
    async def go(w):
        ask = await w.ask("update", app="Passwords", version="2.6.0")
        assert ask["title"] == "update Passwords from 2.5.1 to 2.6.0"
        assert "its database is copied first" in ask["effect"] and ask["fallback"] == "I put 2.5.1 back by myself, with its database as it was"
        w.yes()
        assert (await w.settle())["state"] == "done"
        r = w.server.changes()[0]
        assert (r["app"], r["from"], r["to"]) == ("vault", "2.5.1", "2.6.0")
    world(go)


def test_a_big_step_is_said_and_needs_a_second_press(world):
    async def go(w):
        ask = await w.ask("update", app="site", version="2.0.0")
        assert ask["risky"] and "big step" in ask["effect"]
        ask = await w.ask("update", app="site", version="1.10.0")
        assert not ask["risky"] and ask["effect"] == "it's away for a moment"
    world(go)


@pytest.mark.parametrize("app, version, why", [
    ("site", "latest", "exact version"), ("site", "", "exact version"), ("site", "0.9.0", "isn't a newer"), ("site", "1.0.0", "isn't a newer"),
    ("site", "1.99.0", "no version 1.99.0"), ("site", "2.1.0-beta", "isn't a newer"), ("site", "3", "isn't a newer"),
    ("vault", "2.6.0-alpine", "isn't a newer"), ("game", "1.0.0", "runs as 'latest'")])
def test_only_a_real_newer_version_of_the_same_kind_is_offered(world, app, version, why):
    async def go(w):
        with pytest.raises(Refused, match=why):
            await w.ask("update", app=app, version=version)
        assert not w.server.changes()
    world(go)


def test_what_the_server_would_refuse_is_not_even_asked(world):
    async def go(w):
        w.server.refuses = "Portainer doesn't know this app, so I can't update it."
        with pytest.raises(Refused, match="Portainer"):
            await w.ask("update", app="site", version="1.1.0")
        w.server.refuses, w.server.can_update = "", False
        with pytest.raises(Refused, match="no key"):
            await w.ask("update", app="site", version="1.1.0")
        w.server.busy = "The nightly backup is running right now."
        with pytest.raises(Refused, match="backup is running"):
            await w.ask("restart", app="site")
    world(go)


def test_an_app_with_data_is_only_updated_after_a_good_backup(world):
    async def go(w):
        w.backup = "=== Backup started\nBackup exit=1"
        with pytest.raises(Refused, match="good backup"):
            await w.ask("update", app="vault", version="2.6.0")
        await w.ask("update", app="site", version="1.1.0")   # it has no data
        w.backup = "something else"
        with pytest.raises(Refused, match="good"):
            await w.ask("update", app="photos", version="v1.4.0")
    world(go)


def test_the_address_of_whats_new_is_on_the_question(world):
    async def go(w):
        w.server.apps["site"]["news"] = "https://news.test/v{version}"
        assert (await w.ask("update", app="site", version="1.1.0"))["details"] == "What's new: https://news.test/v1.1.0"
        assert (await w.ask("update", app="vault", version="2.6.0"))["details"] == ""
    world(go)


# ---------- back to the version before, and what updates leave behind ----------
LONG_AGO = time.mktime((2027, 1, 2, 12, 31, 0, 0, 0, -1))


def test_going_back_says_what_is_lost_and_needs_two_presses_if_the_app_has_data(world):
    async def go(w):
        w.server.apps["photos"]["on_back"] = "New photos stay on the disk, but Imagio doesn't know them any more."
        w.server.updated("photos", "v1.3.0", LONG_AGO)
        ask = await w.ask("go_back", app="Imagio")
        assert ask["title"] == "put Imagio back from v1.3.3 to v1.3.0" and ask["risky"]
        assert ask["effect"] == ("it's away for some minutes, and its database goes back to how it was on Saturday, 02 January, 12:31. What you did "
                                 "in it since then is lost. New photos stay on the disk, but Imagio doesn't know them any more")
        assert ask["fallback"] == "v1.3.3 comes back by itself, with everything that is in it now"
        w.desk.press("yes", ask["token"], ask["fingerprint"][:8])
        await w.settle(0.1)
        assert not w.server.changes()   # one press isn't enough
        w.yes()
        assert (await w.settle())["state"] == "done"
        r, = w.server.changes()
        assert (r["do"], r["app"], r["from"], r["to"]) == ("go_back", "photos", "v1.3.3", "v1.3.0")
        with pytest.raises(Refused, match="no earlier version"):
            await w.ask("go_back", app="photos")
        w.server.updated("site", "0.9.0", LONG_AGO)
        ask = await w.ask("go_back", app="site")
        assert not ask["risky"] and ask["effect"] == "it's away for a moment" and ask["fallback"] == "1.0.0 comes back by itself"
    world(go)


def test_going_back_is_asked_afresh_if_there_was_another_update_in_between(world):
    async def go(w):
        w.server.updated("vault", "2.5.0", LONG_AGO)
        ask = await w.ask("go_back", app="vault")
        w.server.apps["vault"]["version"] = "2.5.2"
        w.server.updated("vault", "2.5.1", LONG_AGO + 60)
        w.desk.press("yes", ask["token"], ask["fingerprint"][:8])
        w.desk.press("sure", w.last()["sure"], ask["fingerprint"][:8])
        assert (await w.settle())["state"] == "waiting" and not w.server.changes()   # the time of the copy differs
    world(go)


def test_going_back_without_a_key_or_an_update_isnt_asked(world):
    async def go(w):
        for app in ("site", "game"):
            with pytest.raises(Refused, match="no earlier version"):
                await w.ask("go_back", app=app)
        w.server.updated("site", "0.9.0", LONG_AGO)
        w.server.can_update = False
        with pytest.raises(Refused, match="no key"):
            await w.ask("go_back", app="site")
        w.server.can_update, w.server.refuses = True, "A part of Portfolio is missing."
        with pytest.raises(Refused, match="missing"):
            await w.ask("go_back", app="site")
    world(go)


def test_tidying_up_names_what_goes_and_needs_two_presses_if_a_copy_goes(world):
    async def go(w):
        with pytest.raises(Refused, match="nothing left over"):
            await w.ask("tidy", app="vault")
        w.server.updated("vault", "2.5.0", LONG_AGO)
        ask = await w.ask("tidy", app="Passwords")
        assert ask["title"] == "remove what Passwords's updates left behind" and ask["risky"] and ask["details"] == "vault:2.5.0"
        assert ask["effect"] == ("1 old version and the copies of its database from the updates are deleted for good, up to 1.2 GB. The app itself and "
                                 "its data stay as they are. I can't go back to 2.5.0 after that")
        w.server.old = ["you/vault:2.5.0", "you/vault:2.4.0"]   # it's more now than what stood on the question
        w.yes()
        assert (await w.settle())["state"] == "waiting" and not w.server.changes()
        w.yes()
        assert (await w.settle())["state"] == "done" and [r["do"] for r in w.server.changes()] == ["tidy"]
    world(go)


def test_a_new_version_that_didnt_work_is_reported_as_that(world):
    async def go(w):
        await w.ask("update", app="site", version="1.1.0")
        w.server.broken = True
        w.yes()
        done = await w.settle()
        assert done["state"] == "failed" and done["result"] == "1.1.0 didn't work: it doesn't answer. So I put 1.0.0 back."
    world(go)


def test_if_things_changed_since_the_question_the_user_is_asked_again(world):
    async def go(w):
        await w.ask("restart", app="site")
        w.server.apps["site"]["containers"]["portfolio"] = "exited"
        w.yes()
        again = await w.settle()
        assert again["state"] == "waiting" and "off now" in again["effect"] and not w.server.changes()
        w.server.apps["site"]["containers"]["portfolio"] = "running"
        await w.ask("update", app="site", version="1.1.0")
        w.server.busy = "The nightly backup is running right now."
        w.yes()
        done = await w.settle()
        assert done["state"] == "failed" and "Nothing was changed" in done["result"] and not w.server.changes()
    world(go)


# ---------- long ones, and interruptions ----------
def test_the_desk_does_other_things_while_a_change_takes_long(world, monkeypatch):
    monkeypatch.setattr(acting, "AT_ONCE_S", 0.05)

    async def go(w):
        await w.ask("update", app="site", version="1.1.0")
        w.server.takes = 0.6
        w.yes()
        began, rounds = time.monotonic(), 0
        while w.last()["state"] in ("approved", "doing"):
            await w.desk.step()
            rounds += 1
            await asyncio.sleep(0.02)
        assert rounds > 5 and time.monotonic() - began > 0.5
        assert w.last()["result"] == "update site is done." and len(w.server.changes()) == 1
        assert not [r for r in w.server.asked if r["do"] == "result"]   # the first line is still open, so nobody has to ask
    world(go)


@pytest.mark.parametrize("broken", [False, True])
def test_a_desk_that_restarts_in_the_middle_hears_how_it_ended(world, monkeypatch, broken):
    monkeypatch.setattr(acting, "AT_ONCE_S", 0.05)

    async def go(w):
        await w.ask("update", app="site", version="1.1.0")
        w.server.takes, w.server.broken = 0.4, broken
        w.yes()
        await w.desk.step()
        assert w.last()["state"] == "doing"
        w.start()   # everything in memory is gone
        done = await w.settle()
        assert done["state"] == ("failed" if broken else "done") and "interrupted" not in done["result"]
        assert len(w.server.changes()) == 1
    world(go)


def test_a_change_that_was_cut_off_on_the_server_is_looked_up(world):
    async def go(w):
        await w.ask("restart", app="site")
        w.server.cut = True
        w.yes()
        done = await w.settle()
        assert done["state"] == "done" and done["result"] == "restart site is done." and len(w.server.changes()) == 1
    world(go)


def test_a_change_that_never_reached_the_server_is_asked_again(world):
    async def go(w):
        await w.ask("restart", app="site")

        async def gone(r):
            if r["do"] == "restart":
                return None   # the line broke before anything was saved
            return await Server.answer(w.server, r)
        w.server.answer = gone
        w.yes()
        again = await w.settle()
        assert again["state"] == "waiting" and "interrupted" in again["note"]
    world(go)


def test_the_numbers_of_an_earlier_desk_are_not_mixed_up_with_ours(tmp_path):
    names = {Hands("x", Store(tmp_path / f"{n}.db"), registry({}))._name("ask-1") for n in (1, 2)}
    assert len(names) == 2 and Hands("x", Store(tmp_path / "1.db"), registry({}))._name("ask-1") in names


# ---------- what Friday sees ----------
def test_friday_sees_what_it_can_go_back_to_and_what_is_left_over(world):
    async def go(w):
        w.server.updated("vault", "2.5.0", LONG_AGO)
        assert ("you may ask for: restart, stop, start, update, go_back (to 2.5.0, which ran until Saturday, 02 January, 12:31), "
                "tidy (1.2 GB of old versions and copies)") in await w.hands.look_apps({})
    world(go)


def test_friday_sees_what_she_may_ask_for(world):
    async def go(w):
        text = await w.hands.look_apps({})
        assert "photos | Imagio | version v1.3.3 | imagio_server running, imagio_ml running, imagio_postgres running | you may ask for: " \
               "restart, stop, start, update" in text
        assert "game | Game | version latest | game-client-1 running | you may ask for: restart, stop, start (no update, because it " \
               "runs as 'latest'" in text
        w.server.can_update = False
        assert "vault | Passwords | version 2.5.1 | passwords running | you may ask for: restart, stop, start (no update, because " \
               "there's no key for Portainer" in await w.hands.look_apps({})
    world(go)


def test_if_nothing_may_be_changed_friday_knows_it_and_nobody_is_asked(world):
    async def go(w):
        assert "only look" not in await w.hands.look_apps({})
        for a in w.server.apps.values():
            a["may"] = []
        said = await w.hands.look_apps({})
        assert said.count("you may ask for: nothing") == 4 and said.endswith("Right now you may only look: no app can be changed, not even after a Yes. That's set on the server.")
        for action, details in (("restart", {"app": "site"}), ("stop", {"app": "vault"}), ("start", {"app": "photos"}), ("update", {"app": "site", "version": "1.1.0"}),
                                ("go_back", {"app": "vault"}), ("tidy", {"app": "vault"})):
            with pytest.raises(Refused, match="no earlier version" if action == "go_back" else "nothing left over" if action == "tidy" else "set on the server"):
                await w.ask(action, **details)
        with pytest.raises(Refused, match="only look"):
            await w.ask("restart", app="portainer")
        assert not w.last() and not w.server.changes()
    world(go)


def test_a_yes_from_before_changes_nothing_if_only_looking_was_set_since(world):
    async def go(w):
        await w.ask("restart", app="site")
        for a in w.server.apps.values():
            a["may"] = []
        w.server.refuses = "This app isn't on my list for that."
        w.yes()
        assert (await w.settle())["state"] not in ("done", "approved", "doing") and not w.server.done
    world(go)


def test_versions_are_compared_by_their_numbers():
    assert is_newer("1.9.0", "1.10.0") and not is_newer("1.10.0", "1.9.0") and not is_newer("v1.0.0", "2.0.0")
    assert not is_newer("latest", "1.0.0") and not is_newer("1.0.0", "1.1") and not is_newer("1.0.0", "1.1.0-rc1")
    assert big_step("2024.3.1", "2025.1.0") and not big_step("v1.3.3", "v1.4.0")
    assert place("you/app") == ("registry-1.docker.io", "you/app") and place("redis") == ("registry-1.docker.io", "library/redis")
    assert place("ghcr.io/a/b") == ("ghcr.io", "a/b") and place("docker.io/redis") == ("registry-1.docker.io", "library/redis")
    assert place("localhost:5000/a/b") == ("localhost:5000", "a/b")


@pytest.mark.parametrize("can_act", [False, True])
def test_friday_can_act_only_if_the_desk_can(tmp_path, monkeypatch, can_act):
    monkeypatch.setenv("DESK_EYES", str(tmp_path / "eyes.sock"))
    monkeypatch.setenv("DESK_HANDS", str(tmp_path / "hands.sock") if can_act else "")
    desk = main.build(tmp_path, AGENTS)
    desk.add_job("k", "Restart Imagio")
    job, about = desk.next_job("friday"), desk.overview()["agents"][0]["about"]
    assert job["actions"] == ((*watch.CHANGES, "quiet") if can_act else ()) and ("apps" in job["looks"]) == can_act
    assert ("only look" in about) != can_act and ("It makes its own plan" in about) == can_act


# ---------- her watch ----------
def test_what_the_user_switched_off_is_no_alarm(world):
    async def go(w):
        await w.ask("stop", app="photos")
        w.yes()
        await w.settle()
        guard = watch.Watch(w)
        guard.desk = w.desk
        text = ("memory: 15.0 GB in all, 7.0 GB free for use\n  /mnt/data, 400G, 200G, 200G, 47%\n## apps: 2\n"
                "imagio_server | x:1 | {} | 0\nimagio_ml | x:1 | {} | 0\nother | x:1 | {} | 0\n")
        state = guard._state()
        state |= {"based": ["overview"], "known": {f"app:{n}": 1 for n in ("imagio_server", "imagio_ml", "other")} | {"disk:/mnt/data": 1},
                  "open": {"app:imagio_ml": {"level": 1, "fine": "runs fine again", "text": "keeps restarting", "calm": 0}}}
        w.store.set("watch", state)
        for _ in range(2):
            guard._judge("overview", text.format("exited", "exited", "exited"))
        said = [n["text"] for n in w.store.all("SELECT text FROM notices")]
        assert said == ["⚠️ Friday: other isn't running any more."]
        guard._state()
        w.store.set("watch", guard._state() | {"since": 1})
        assert "switched off because the user wanted it: Imagio" in await guard.week({})
        await w.ask("start", app="photos")
        w.yes()
        await w.settle()
        for _ in range(2):
            guard._judge("overview", text.format("exited", "running", "exited"))   # now it isn't meant to be off
        assert w.store.all("SELECT text FROM notices")[-1]["text"] == "⚠️ Friday: imagio_server isn't running any more."
    world(go)


def test_the_watch_looks_away_while_an_app_is_changed(world):
    async def go(w):
        await w.ask("restart", app="site")
        guard, looked = watch.Watch(w), []
        guard.desk = w.desk
        guard._judge = lambda word, _text: looked.append(word)
        w.store.update("asks", w.last()["id"], state="doing")
        await guard.round()
        assert "overview" not in looked and "security" in looked
        w.store.update("asks", w.last()["id"], state="done")
        w.now += watch.SECOND_LOOK_S + 1
        await guard.round()
        assert "overview" in looked
    world(go)
