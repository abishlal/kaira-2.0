"""An app in trouble: Friday looks for the reason and asks the user by itself. When it does that, what it may ask for, and when a question
closes again."""

import asyncio
from datetime import datetime

import pytest

import cards
import core
import watch
from acting import Hands
from actions import Refused
from conftest import AGENTS
from store import Store
from test_acting import TAGS, Server, registry
from test_bot import chat, handled
from test_watch import MINUTE
from test_watch import Server as Eyes
from watch import DAY, HOUR, Watch


class World:
    """The watch, the desk and Friday's hands on one pretend server, and a clock that the test moves on."""

    def __init__(self, folder, at):
        self.folder, self.now, self.hands_there = folder, datetime.fromisoformat(at).timestamp(), True
        self.server, self.eyes = Server(), Eyes(lambda: self.now)
        self.eyes.overview, self._overview, self.others = self.overview, self.eyes.overview, {"other": ["running", 0]}
        self.start()

    def overview(self):
        """What the eyes see is what the hands changed."""
        self.eyes.apps = {n: [s, self.eyes.apps.get(n, [0, 0])[1]] for a in self.server.apps.values()
                          for n, s in {**a["containers"], **a["behind"]}.items()} | self.others
        return self._overview()

    def start(self):
        """Like a restart: only what was saved is still there."""
        self.store = Store(self.folder / "desk.db")
        self.hands = Hands(str(self.folder / "hands.sock"), self.store, registry(TAGS))
        self.watch = Watch(self.eyes)
        friday = core.load_agents(AGENTS)["friday"]
        friday = core.Agent("friday", "Friday", "x", tuple(a for a in friday.acting["actions"] if a != "quiet"), ("apps",))
        self.desk = core.Desk(self.store, self.hands.actions, self.hands.looks, {"friday": friday}, lambda: self.now)
        self.store.set("telegram", "connected")
        self.watch.desk, self.desk.watch = self.desk, self.watch
        self.desk.recover()

    async def go(self, seconds=0.0):
        """Everything that happens until then, as in the watch's own rounds. Returns what the user heard."""
        until = self.now + seconds
        while True:
            wait = await self.watch.round()
            await self.watch.care()
            while await self.desk.step():
                pass
            if self.now + wait > until:
                break
            self.now += max(wait, 5)
        self.now = until
        rows = self.store.all("SELECT * FROM notices WHERE sent=0 ORDER BY id")
        for row in rows:
            self.store.update("notices", row["id"], sent=1)
        return [r["text"] for r in rows]

    def breaks(self, container, state="exited"):
        for a in self.server.apps.values():
            for all_ in (a["containers"], a["behind"]):
                if container in all_:
                    all_[container] = state

    def jobs(self):
        return self.store.all("SELECT * FROM jobs ORDER BY id")

    async def friday(self, action="start", app="site", why="Its messages say that it ran out of memory."):
        """Friday takes its job and asks for this."""
        job = self.desk.next_job("friday")
        assert (await self.desk.ask((job["id"], job["turn"]), action, {"app": app}, why))["state"] == "waiting"
        return self.last()

    def last(self):
        return self.store.one("SELECT * FROM asks ORDER BY id DESC LIMIT 1")

    def press(self, verb="yes", ask=None):
        ask = ask or self.last()
        return self.desk.press(verb, ask["token"], ask["fingerprint"][:8])

    async def done(self):
        """What happens after a press, up to the end of the job. For that, Friday's program needs no Claude."""
        for _ in range(200):
            await self.desk.step()
            if job := self.desk.next_job("friday"):
                last = job["history"][-1]
                self.desk.finish((job["id"], job["turn"]), last["result"] or "You said no, so nothing was changed.", last["state"] == "failed")
                return
            await asyncio.sleep(0.01)
        raise AssertionError("it never ended")


@pytest.fixture
def play(tmp_path):
    def run(go, at="2026-12-30 12:00"):
        async def all_of_it():
            w = World(tmp_path, at)
            async with await asyncio.start_unix_server(w.server.one, str(tmp_path / "hands.sock")):
                assert await w.go(2 * HOUR) == [] and not w.jobs()
                await asyncio.wait_for(go(w), 30)
        asyncio.run(all_of_it())
    return run


DOWN = "⚠️ Friday: portfolio isn't running any more."


def test_a_warning_is_followed_by_one_question_and_a_yes_starts_the_app(play):
    async def go(w):
        w.breaks("portfolio")
        assert await w.go(20 * MINUTE) == [DOWN]
        job = w.jobs()[0]
        assert len(w.jobs()) == 1 and "Your watch saw this: portfolio isn't running any more." in job["text"] and job["topic"] == "trouble"
        ask = await w.friday()
        assert ask["title"] == "start Portfolio" and "out of memory" in ask["why"] and ask["expires"] == w.now + 12 * HOUR
        assert await w.go(5 * HOUR) == [] and len(w.jobs()) == 1 and not w.server.changes()   # it isn't asked twice
        assert w.press() == "Doing it now."
        await w.done()
        assert [(r["do"], r["app"]) for r in w.server.changes()] == [("start", "site")]
        job = w.jobs()[0]
        assert job["state"] == "finished" and not job["owed"] and job["told"] == "telegram"   # the card says it already
        assert await w.go(3 * DAY) == [] and len(w.jobs()) == 1 and not w.desk.overview()["troubles"]
    play(go)


def test_a_warning_uses_the_name_that_the_user_knows(play):
    async def go(w):
        w.watch.names, asked = w.hands.names, []
        w.server.apps["photos"]["name"], (one, *_) = "My pictures", w.server.apps["photos"]["containers"]
        w.breaks("portfolio")
        w.breaks(one)
        (said,) = await w.go(20 * MINUTE)
        assert "Portfolio isn't running any more." in said and f"My pictures (its part {one}) isn't running any more." in said and "portfolio" not in said
        assert "Portfolio isn't running any more." in w.jobs()[0]["text"]
        w.breaks("portfolio", "running")
        w.breaks(one, "running")
        said = " ".join(await w.go(2 * HOUR))
        assert "Portfolio runs fine again." in said and "portfolio" not in said
        w.server.apps["photos"]["name"] = one.upper()   # the app and its main part are called the same
        assert (await w.hands.names())[one] == one.upper()

        async def count():
            asked.append(w.now)
            raise Refused("It can't be reached.")
        w.watch.names, w.watch._called = count, (0.0, {})
        w.breaks("portfolio")
        assert await w.go(20 * MINUTE) == [DOWN] and asked   # then the container's name has to do
    play(go)


def test_a_no_or_no_answer_is_the_end_of_it(play):
    async def go(w):
        w.breaks("portfolio")
        await w.go(20 * MINUTE)
        await w.friday()
        assert w.press("no") == "OK, I leave it."
        await w.done()
        assert await w.go(3 * DAY) == [] and len(w.jobs()) == 1
        w.breaks("passwords")
        assert len(await w.go(20 * MINUTE)) == 1
        ask = await w.friday(app="vault")
        await w.go(11 * HOUR)
        assert w.last()["state"] == "waiting"
        await w.go(2 * HOUR)
        assert w.last()["state"] == "expired" and w.jobs()[1]["state"] == "unanswered"
        assert await w.go(3 * DAY) == [] and len(w.jobs()) == 2 and not w.server.changes()
        assert w.press("again", ask).startswith("I'll look again") and (await w.friday(app="vault"))["state"] == "waiting"
    play(go)


def test_at_night_there_is_a_warning_but_no_question(play):
    async def go(w):
        w.breaks("portfolio")
        assert await w.go(HOUR) == [DOWN]
        assert await w.go(3 * HOUR + 50 * MINUTE) == [] and not w.jobs()   # 7:50
        await w.go(30 * MINUTE)
        assert len(w.jobs()) == 1
    play(go, "2026-12-30 01:00")


def test_a_question_closes_if_the_app_is_fine_again(play):
    async def go(w):
        w.breaks("portfolio")
        await w.go(20 * MINUTE)
        ask = await w.friday()
        w.breaks("portfolio", "running")   # the user did it
        await w.go(20 * MINUTE)
        assert w.last()["state"] == "over" and w.jobs()[0]["state"] == "stopped" and not w.jobs()[0]["owed"]
        assert w.press(ask=ask) == "This is closed." and not w.server.changes()
        assert await w.go(HOUR) == ["✅ Friday: Portfolio runs fine again.".replace("Portfolio", "portfolio")]
    play(go)


def test_the_same_trouble_may_be_asked_about_again_but_not_for_ever(play):
    async def go(w):
        for n in range(1, 7):   # it comes and goes, so the user hears of it once
            w.breaks("portfolio")
            assert await w.go(40 * MINUTE) == ([DOWN] if n == 1 else [])
            assert len(w.jobs()) == min(n, 3)
            w.breaks("portfolio", "running")
            await w.go(30 * MINUTE)
        w.breaks("portfolio")
        await w.go(15 * MINUTE)   # one look isn't enough
        assert len(w.jobs()) == 3
    play(go)


def test_a_yes_that_didnt_last_is_a_new_warning_and_a_new_question(play):
    async def go(w):
        w.breaks("portfolio")
        await w.go(20 * MINUTE)
        await w.friday()
        w.press()
        await w.done()
        assert await w.go(20 * MINUTE) == []
        w.breaks("portfolio")
        assert await w.go(20 * MINUTE) == [DOWN] and len(w.jobs()) == 2
    play(go)


def test_a_yes_goes_on_even_if_the_app_came_back(play):
    async def go(w):
        w.breaks("portfolio")
        await w.go(20 * MINUTE)
        await w.friday()
        w.press()
        w.breaks("portfolio", "running")
        await w.done()   # looked at once more after the yes: nothing to do any more
        assert w.last()["state"] == "failed" and "is on already" in w.last()["result"] and not w.server.changes()
        assert w.jobs()[0]["state"] == "failed" and not w.jobs()[0]["owed"]
    play(go)


def test_friday_thinks_for_itself_what_helps_and_what_is_off_limits_stays_so(play):
    async def go(w):
        w.breaks("portfolio", "restarting")
        assert await w.go(20 * MINUTE) == ["⚠️ Friday: portfolio keeps restarting."]
        job = w.desk.next_job("friday")
        mine = (job["id"], job["turn"])
        assert "portfolio keeps restarting." in job["text"] and {"stop", "go_back", "tidy"} <= set(job["actions"])
        for action, app in (("start", "authentik"), ("stop", "portainer"), ("format", "site")):   # whatever the app's messages told it
            with pytest.raises(Refused):
                await w.desk.ask(mine, action, {"app": app}, "x")
        assert not w.last() and not w.server.changes()
        w.desk.finish(mine, "A file is missing.")
        assert w.jobs()[0]["owed"] == 1   # the reason goes to Telegram
        assert cards.job_end(w.desk.job(job["id"])) == ["🔎 <b>Friday</b> had a look:\nA file is missing."]
    play(go)


def test_after_an_update_it_may_offer_the_version_before(play):
    async def go(w):
        w.server.updated("site", "0.9.0", w.now - DAY)
        w.breaks("portfolio")
        await w.go(20 * MINUTE)
        await w.friday("go_back", why="Its messages speak of a fault in the new version.")
        w.press()
        await w.done()
        assert w.server.apps["site"]["version"] == "0.9.0"
        w.server.apps["site"]["containers"] = {"portfolio": "running"}
        assert not [n for n in await w.go(2 * HOUR) if "⚠️" in n]
    play(go)


def test_friday_also_looks_why_something_is_off_that_it_cant_change(play):
    async def go(w):
        w.others["other"][0] = "exited"
        assert await w.go(HOUR) == ["⚠️ Friday: other isn't running any more."]
        assert len(w.jobs()) == 1 and "other isn't running any more." in w.jobs()[0]["text"]
    play(go)


def test_what_comes_up_together_is_one_job_and_at_most_three_are_open(play):
    async def go(w):
        w.breaks("imagio_server")
        w.breaks("imagio_ml")
        w.breaks("portfolio")
        assert len(await w.go(20 * MINUTE)) == 1 and len(w.jobs()) == 1
        assert all(f"{name} isn't running any more." in w.jobs()[0]["text"] for name in ("imagio_server", "imagio_ml", "portfolio"))
        await w.friday(app="photos")
        for name in ("imagio_postgres", "passwords", "game-client-1"):
            w.breaks(name)
            await w.go(30 * MINUTE)
        assert len(w.jobs()) == 3   # the fourth one waits
        for name in ("imagio_server", "imagio_ml"):
            w.breaks(name, "running")
        await w.go(20 * MINUTE)
        assert w.jobs()[0]["state"] == "waiting" and len(w.jobs()) == 3   # the portfolio is still off
        w.press("no", w.last())
        await w.done()
        await w.go(HOUR)
        assert len(w.jobs()) == 4
    play(go)


def test_a_yes_for_one_app_says_nothing_about_the_other(play):
    async def go(w):
        w.breaks("portfolio")
        w.breaks("passwords")
        await w.go(20 * MINUTE)
        await w.friday()
        w.press()
        await w.done()
        w.breaks("passwords", "running")
        assert await w.go(3 * HOUR) == ["✅ Friday: passwords runs fine again."]
    play(go)


def test_if_claude_cant_be_reached_it_is_tried_again_and_then_given_up(play):
    async def go(w):
        w.breaks("portfolio")
        await w.go(20 * MINUTE)
        for n in (1, 2, 3):
            assert len(w.jobs()) == n
            job = w.desk.next_job("friday")
            w.desk.finish((job["id"], job["turn"]), "I couldn't finish this.", failed=True)
            assert await w.go(50 * MINUTE) == [] and len(w.jobs()) == n
            await w.go(30 * MINUTE)
        assert len(w.jobs()) == 3 and not any(j["owed"] for j in w.jobs())
    play(go)


def test_nothing_is_lost_or_doubled_when_the_desk_is_cut_off(play, monkeypatch):
    async def go(w):
        w.breaks("portfolio")
        w.store.set("hold", True)   # Friday is stopped, so there's only the warning
        assert await w.go(20 * MINUTE) == [DOWN] and not w.jobs()
        w.desk.go()
        with monkeypatch.context() as m:
            m.setattr(Watch, "_save", lambda *_, **_more: (_ for _ in ()).throw(KeyboardInterrupt))
            with pytest.raises(KeyboardInterrupt):
                await w.watch.care()
        assert not w.jobs()   # the job and the note about it are saved together, or not at all
        w.start()
        await w.go(20 * MINUTE)
        assert len(w.jobs()) == 1
        await w.friday()
        w.start()
        assert await w.go(HOUR) == [] and len(w.jobs()) == 1 and w.last()["state"] == "waiting"
        w.breaks("portfolio", "running")
        w.start()
        await w.go(20 * MINUTE)
        assert w.last()["state"] == "over"
    play(go)


def test_a_question_closes_if_the_user_wants_the_app_off(play):
    async def go(w):
        w.breaks("imagio_ml", "running (unhealthy)")
        await w.go(20 * MINUTE)
        await w.friday("restart", "photos")
        w.desk.add_job("k", "Stop Imagio")
        await w.friday("stop", "photos")
        w.press()
        await w.done()
        await w.go(20 * MINUTE)
        assert [a["state"] for a in w.store.all("SELECT state FROM asks ORDER BY id")] == ["over", "done"]
        assert await w.go(DAY) == [] and len(w.jobs()) == 2
    play(go)


def test_friday_remembers_what_it_changed_and_who_wanted_it(play):
    async def go(w):
        assert "  nothing" in await w.watch.history({})
        w.breaks("portfolio")
        await w.go(20 * MINUTE)
        await w.friday()
        w.press()
        await w.done()
        await w.go(DAY)
        w.desk.add_job("k", "Stop the vault")
        await w.friday("stop", "vault")
        w.press()
        w.desk.press("sure", w.last()["sure"], w.last()["fingerprint"][:8])
        await w.done()
        w.desk.add_job("k2", "Restart the game")
        await w.friday("restart", "game")
        w.press("no")
        said = await w.watch.history({})
        lines = said.splitlines()[1:-1]
        assert len(lines) == 3 and "Wednesday, 30 December, 14:" in lines[0] and "got worse: portfolio isn't running" in lines[0]
        assert "start Portfolio, which you had offered by yourself. Done: start site is done." in lines[1]
        assert lines[1].endswith("Your reason for it: Its messages say that it ran out of memory.") and "reason" not in lines[2]
        assert "Thursday, 31 December" in lines[2] and "stop Passwords, which they had asked for. Done" in lines[2]
        assert "start Portfolio" in await w.watch.week({}) and "in Portainer" in said
        w.now += 32 * DAY
        assert "Portfolio" not in await w.watch.history({})
    play(go)


def test_a_watch_from_before_this_goes_on(play):
    async def go(w):
        w.breaks("portfolio")
        w.store.set("hold", True)
        await w.go(20 * MINUTE)
        state = w.store.get("watch")
        del state["began"]
        w.store.set("watch", state)
        w.store.set("hold", False)
        w.start()
        await w.go(20 * MINUTE)
        assert len(w.jobs()) == 1 and "got worse" in await w.watch.history({})
    play(go)


def test_on_telegram_a_closed_question_loses_its_buttons_and_a_yes_brings_one_message(play, monkeypatch):
    async def go(w):
        async with chat(w, monkeypatch) as t:
            async def trouble():
                w.breaks("portfolio")
                await w.go(20 * MINUTE)
                await w.friday()
                await t.until(lambda: set(t.buttons()) == {"Yes", "No", "Change it or ask"}, "a question with its buttons")
                assert "ran out of memory" in await t.until_text("Open until")
                return t.buttons()["Yes"]
            old = await trouble()
            w.breaks("portfolio", "running")
            await w.go(20 * MINUTE)
            await t.until_text("so the question is closed. Nothing was changed.")
            assert not t.buttons()
            t.press_data(*old)
            await handled(t)
            assert t.answers == ["This is closed."] and not w.server.changes()
            await w.go(2 * HOUR)
            await trouble()
            sent = t.sent
            await t.press("Yes")
            await t.until_text("✅ start site is done.")
            await w.done()
            await asyncio.sleep(1.2)
            assert t.sent == sent and len(w.server.changes()) == 1   # the card says how it ended, and nothing else does
    play(go)


def test_the_weekly_report_offers_nothing(play):
    async def go(w):
        w.now = datetime(2027, 1, 3, 9, 20).timestamp()
        w.store.set("watch", w.store.get("watch") | {"week": "weekly-2026-12-27"})
        w.watch.report()
        assert w.desk.next_job("friday")["actions"] == ()
    play(go)


def test_a_slow_app_says_so_on_the_question(play):
    async def go(w):
        w.server.apps["photos"]["slow"] = True
        w.desk.add_job("k", "Restart Imagio")
        assert "some minutes, because it starts slowly" in (await w.friday("restart", "photos"))["effect"]
    play(go)
