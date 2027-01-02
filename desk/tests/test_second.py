"""The second server on the desk's side: what the user is asked, "Always allow", and what happens after a restart. The program on the main
server is pretended here; the real ones are tried in server/test_second.py."""

import asyncio
import json
import time

import pytest

import cards
import core
import main
import second
from actions import Refused
from conftest import AGENTS
from store import Store

GB = 10 ** 9


class Gate:
    """Answers like server/gate.py. `takes`: how long waking and switching off needs."""

    def __init__(self):
        self.on, self.ready, self.watching, self.backup, self.busy, self.late = False, True, [], False, "", ""
        self.takes, self.wakes, self.asked, self.silent, self.disk = 0, True, [], False, True

    async def one(self, reader, writer):
        r = json.loads(await reader.readline())
        self.asked.append(r)
        try:
            writer.write(json.dumps(await self.answer(r)).encode() + b"\n")
        finally:
            writer.close()

    async def answer(self, r):
        if r["do"] == "status":
            there = {"since": time.time() - 60, "jellyfin": self.ready, "watching": self.watching, "loading": [], "backup": self.backup, "free": 1200 * GB,
                     "size": 2000 * GB, "keep_free": 200 * GB, "backups_here": True, "disk": self.disk}
            return {"on": self.on, "busy": self.busy, "late": self.late, **(there if self.on and not self.silent else {})}
        await asyncio.sleep(self.takes)
        if r["do"] == "off" and (new := set(self.watching or []) - set(r["seen"] or [])):
            return {"error": f"Somebody is watching now: {new.pop()}."}
        if r["do"] == "wake" and not self.wakes:
            return {"state": "failed", "text": "It doesn't wake up."}
        self.on = r["do"] == "wake"
        return {"state": "done", "text": f"The second server is {'on' if self.on else 'off'}."}

    def changes(self):
        return [r["do"] for r in self.asked if r["do"] != "status"]


class World:
    def __init__(self, folder):
        self.folder, self.gate, self.now = folder, Gate(), time.time()
        self.path = str(folder / "second.sock")
        self.start()

    def start(self):
        there = second.Second(self.path)
        friday = core.Agent("friday", "Friday", "x", ("wake", "turn_off"), ("second",), figures=("second",))
        self.store = Store(self.folder / "desk.db")
        self.desk = core.Desk(self.store, there.actions, there.looks, {"friday": friday}, lambda: self.now)
        self.desk.recover()

    async def ask(self, action, steps=None, **job):
        self.desk.stop_all(), self.desk.go()   # what was open before is over
        self.desk.add_job(f"k{time.monotonic()}", f"Do it {time.monotonic()}", **job)
        job = self.desk.next_job("friday")
        await self.desk.ask((job["id"], job["turn"]), action, {"steps": steps} if steps else {}, "You want to watch a movie.")
        return self.last()

    def last(self):
        return self.store.one("SELECT * FROM asks ORDER BY id DESC LIMIT 1")

    def press(self, verb):
        ask = self.last()
        return self.desk.press(verb, ask["sure"] if verb == "sure" else ask["token"], ask["fingerprint"][:8])

    async def settle(self, seconds=3):
        until = time.monotonic() + seconds
        while time.monotonic() < until and (await self.desk.step() or self.last()["state"] in ("approved", "doing")):
            await asyncio.sleep(0.01)
        return self.last()

    def labels(self):
        ask = self.last()
        text, buttons = cards.ask_card(ask, "Friday", [], self.desk.plans.steps(ask["id"]))
        return text, [b[0] for row in buttons for b in row]

    def remembers(self):
        return [m["text"] for m in self.desk.memory.lines("friday")]


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(second, "AT_ONCE_S", 0.05)

    def play(go):
        async def all_of_it():
            w = World(tmp_path)
            async with await asyncio.start_unix_server(w.gate.one, w.path):
                await asyncio.wait_for(go(w), 20)
        asyncio.run(all_of_it())
    return play


def test_it_goes_on_and_off_after_a_yes(world):
    async def go(w):
        w.gate.takes = 0.2   # longer than the desk waits at once, so it looks again later
        ask = await w.ask("wake")
        assert ask["title"] == "turn on the second server" and "stays on until you ask" in ask["effect"] and w.gate.changes() == []
        w.press("yes")
        assert (await w.settle())["result"] == "The second server is on." and w.gate.on
        ask = await w.ask("turn_off")
        assert not ask["risky"] and "Always allow" not in w.labels()[1]
        w.press("yes")
        assert (await w.settle())["result"] == "The second server is off." and w.gate.changes() == ["wake", "off"]
    world(go)


def test_what_is_so_already_isnt_asked(world):
    async def go(w):
        with pytest.raises(Refused, match="off already"):
            await w.ask("turn_off")
        w.gate.on = True
        with pytest.raises(Refused, match="on already. Jellyfin is ready"):
            await w.ask("wake")
    world(go)


def test_if_it_doesnt_wake_up_the_user_hears_that(world):
    async def go(w):
        w.gate.wakes = False
        await w.ask("wake")
        w.press("yes")
        done = await w.settle()
        assert done["state"] == "failed" and "doesn't wake up" in done["result"]
    world(go)


@pytest.mark.parametrize("state, why", [({"busy": "The nightly backup is running right now."}, "nightly backup"), ({"backup": True}, "leave it on"),
                                        ({"silent": True}, "doesn't answer")])
def test_it_isnt_switched_off_while_it_is_needed(world, state, why):
    async def go(w):
        w.gate.on = True
        vars(w.gate).update(state)
        with pytest.raises(Refused, match=why):
            await w.ask("turn_off")
        vars(w.gate).update(busy="", backup=False, silent=False)
        await w.ask("turn_off")
        vars(w.gate).update(state)   # it begins between the question and the Yes
        w.press("yes")
        done = await w.settle()
        assert done["state"] == "failed" and w.gate.on and w.gate.changes() == []
    world(go)


def test_if_somebody_is_watching_it_takes_two_presses(world):
    async def go(w):
        w.gate.on, w.gate.watching = True, ["Night Train on the TV"]
        ask = await w.ask("turn_off")
        assert ask["risky"] and "Night Train on the TV" in ask["details"]
        assert "risky" in w.press("yes") and w.gate.on
        w.press("sure")
        assert (await w.settle())["state"] == "done" and not w.gate.on
        w.gate.on, w.gate.watching = True, None
        assert "can't see whether" in (await w.ask("turn_off"))["details"]
    world(go)


def test_who_begins_to_watch_after_the_question_isnt_cut_off(world):
    async def go(w):
        w.gate.on = True
        await w.ask("turn_off")
        w.gate.watching = ["Night Train on the TV"]
        w.press("yes")
        await w.settle(0.3)
        ask = w.last()
        assert w.gate.on and ask["state"] == "waiting" and ask["risky"] and "Night Train" in ask["details"]
    world(go)


def test_off_at_eleven_works_when_the_movie_is_over(world):
    async def go(w):
        w.gate.on, w.gate.watching = True, ["Night Train on the TV"]
        at = time.strftime("%Y-%m-%d %H:%M", time.localtime(w.now + 7200))
        for watching, off in (([], True), (["Another One on the phone"], False)):
            w.gate.on, w.gate.watching = True, ["Night Train on the TV"]
            await w.ask("plan", [{"action": "turn_off", "at": at}])
            w.press("yes"), w.press("sure")
            await w.desk.step()
            assert w.gate.on
            w.gate.watching, now = watching, w.now
            w.now += 7260
            await w.settle(0.5)
            assert w.gate.on is not off
            w.now = now
            w.desk.stop_all(), w.desk.go()
    world(go)


def test_on_now_and_off_at_night_in_one_plan(world):
    async def go(w):
        at = time.strftime("%Y-%m-%d %H:%M", time.localtime(w.now + 7200))
        ask = await w.ask("plan", [{"action": "wake"}, {"action": "turn_off", "at": at}])
        assert not ask["risky"] and "Always allow" not in w.labels()[1]   # that's only for waking alone
        w.press("yes")
        for _ in range(20):
            await w.desk.step()
            await asyncio.sleep(0.01)
        assert w.gate.on
        w.now += 7260
        assert (await w.settle())["state"] == "done" and not w.gate.on
    world(go)


# ---------- "Always allow" ----------
def test_always_allow_and_taking_it_back(world):
    async def go(w):
        await w.ask("wake")
        assert w.labels()[1] == ["Yes", "No", "Always allow", "Change it or ask"]
        assert w.press("always") == "Doing it now."
        await w.settle()
        assert w.gate.on and w.remembers() == [second.Wake.always]
        w.gate.on = False
        ask = await w.ask("wake")
        assert ask["state"] == "approved" and ask["always"] == 2   # no press was needed
        assert (await w.settle())["state"] == "done" and w.gate.on
        text, labels = w.labels()
        assert "once and for all" in text and labels == ["Ask me next time"]
        assert w.press("next") == "I'll ask you next time." and w.remembers() == [] and "ask you again" in w.labels()[0] and not w.labels()[1]
        w.gate.on = False
        assert (await w.ask("wake"))["state"] == "waiting"
    world(go)


def test_the_undo_button_takes_it_back_too(world):
    async def go(w):
        await w.ask("wake")
        w.press("always")
        await w.settle()
        line = w.store.one("SELECT * FROM memories")
        assert "keeps in mind" in cards.memory_card(line, "Friday", [])[0]
        w.desk.memory.undo(line["token"])
        w.gate.on = False
        assert (await w.ask("wake"))["state"] == "waiting"
    world(go)


def test_it_holds_only_for_waking_and_only_if_the_user_wanted_it(world):
    async def go(w):
        await w.ask("wake")
        w.press("always")
        await w.settle()
        ask = await w.ask("turn_off")
        assert ask["state"] == "waiting" and w.press("always") == "I don't know this question."
        assert w.last()["state"] == "waiting"
        w.gate.on = False
        at = time.strftime("%Y-%m-%d %H:%M", time.localtime(w.now + 7200))
        assert (await w.ask("plan", [{"action": "wake"}, {"action": "turn_off", "at": at}]))["state"] == "waiting"
        assert (await w.ask("wake", own=True))["state"] == "waiting"   # nobody asked for it: the desk began this job
        assert "Always allow" not in w.labels()[1]
    world(go)


def test_friday_cant_allow_it_itself(world):
    async def go(w):
        w.desk.add_job("k", "Look", follow={"said": "turn it on without asking me"})
        job = w.desk.next_job("friday")
        mine = (job["id"], job["turn"])
        for kind in ("allowed", "like"):
            try:
                w.desk.memory.remember(mine, kind, second.Wake.always, "turn it on without asking me")
            except Refused:
                assert kind == "allowed"
        await w.desk.ask(mine, "wake", {}, "Because.")
        assert w.last()["state"] == "waiting" and w.last()["always"] == 1
    world(go)


def test_a_stopped_desk_wakes_nothing(world):
    async def go(w):
        await w.ask("wake")
        w.press("always")
        await w.settle()
        w.gate.on, before = False, len(w.gate.changes())
        w.desk.add_job("k2", "Turn it on")
        job = w.desk.next_job("friday")
        w.desk.stop_all()
        with pytest.raises(Refused):
            await w.desk.ask((job["id"], job["turn"]), "wake", {}, "Because.")
        await w.settle(0.2)
        assert len(w.gate.changes()) == before
    world(go)


# ---------- after an interruption ----------
@pytest.mark.parametrize("action, on, before", [("wake", True, False), ("turn_off", False, True)])
def test_after_a_restart_in_the_middle_it_finds_out_how_it_went(world, action, on, before):
    async def go(w):
        w.gate.on, w.gate.takes = before, 0.3
        await w.ask(action)
        w.press("yes")
        await w.desk.step()
        w.store.close() if hasattr(w.store, "close") else None
        w.start()
        done = await w.settle()
        assert done["state"] == "done" and w.gate.on is on
    world(go)


def test_switching_off_isnt_done_again_after_a_restart(world, monkeypatch):
    monkeypatch.setattr(second, "OFF_ANYWAY_S", 0.2)

    async def go(w):
        w.gate.on, w.gate.takes = True, 30   # it never got there
        await w.ask("turn_off")
        w.press("yes")
        await w.desk.step()
        w.start()
        done = await w.settle()
        assert done["state"] == "waiting" and w.gate.on and w.gate.changes() == ["off"]   # the user decides again
    world(go)


# ---------- what Friday sees ----------
def test_the_look(world):
    async def go(w):
        look = w.desk.looks["second"]
        w.gate.late = "the backup switches it off after 4:00"
        assert "is off" in (text := await look({})) and "after 4:00" in text
        w.gate.on, w.gate.watching = True, ["Night Train on the TV"]
        text = await look({})
        assert "Jellyfin there: ready" in text and "Night Train on the TV" in text and "1200 GB of 2000 GB" in text and "200 GB of it are kept" in text
        w.gate.watching, w.gate.backup, w.gate.ready = None, True, False
        text = await look({})
        assert "can not see that" in text and "running there: yes" in text and "does not answer" in text
        w.gate.disk = False
        assert "the disk with the movies doesn't answer" in (text := await look({})) and "free space" not in text
        w.gate.silent = True
        assert "doesn't answer yet" in await look({})
    world(go)


@pytest.mark.parametrize("there", [False, True])
def test_friday_has_it_only_if_the_desk_can_reach_it(tmp_path, monkeypatch, there):
    monkeypatch.setenv("DESK_EYES", str(tmp_path / "eyes.sock"))
    monkeypatch.delenv("DESK_HANDS", raising=False)
    monkeypatch.setenv("DESK_SECOND", str(tmp_path / "second.sock") if there else "")
    desk = main.build(tmp_path, AGENTS)
    desk.add_job("k", "Turn on the second server")
    job, about = desk.next_job("friday"), desk.overview()["agents"][0]["about"]
    assert job["actions"] == (("wake", "turn_off", "load_movie", "stop_movie") if there else ()) and ("second" in job["looks"]) == there
    assert ("where Jellyfin" in about) == there and ("knows nothing about a second server" in about) != there
