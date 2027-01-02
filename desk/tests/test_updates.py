"""The weekly look for newer versions: which one counts, when the user is asked and how often, and what a yes, a no or no answer means."""

import asyncio
from datetime import datetime, timedelta, timezone

import httpx2
import pytest

import updates
import versions
from actions import Refused
from test_acting import registry
from test_care import World
from updates import Updates
from watch import DAY, HOUR, _next_morning

SATURDAY = "2027-01-02 11:50"
TAGS = {"you/site": ["1.0.0", "1.1.0", "1.2.0", "2.0.0", "latest"], "you/vault": ["2.5.1", "2.5.2"], "you/photos": ["v1.3.3", "v1.4.0"],
        "you/game": ["latest", "3.0.0"]}


def ago(days, at=SATURDAY):
    return (datetime.fromisoformat(at).astimezone(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S.123456789Z")


MADE = {"you/site:1.1.0": ago(40), "you/site:1.2.0": ago(9), "you/site:2.0.0": ago(20), "you/vault:2.5.2": ago(8), "you/photos:v1.4.0": ago(70)}


class Week(World):
    """The same world, at Saturday noon."""
    tags, made = TAGS, MADE

    def start(self):
        super().start()
        self.asked, self.away = [], set()
        self.places = registry(self.tags, self.made)
        fine = self.places._transport.handler

        def answer(request):
            self.asked.append(request.url.path)
            if any(a in request.url.path for a in self.away):
                raise httpx2.ConnectError("away")
            return fine(request)
        self.places._transport = httpx2.MockTransport(answer)
        self.hands.versions = self.places
        self.watch.updates = self.updates = Updates(self.hands, self.places)

    async def rounds(self, seconds=0.0):
        """Every quarter of an hour, as the watch does it. Returns what the user heard."""
        until = self.now + seconds
        while True:
            await self.updates.round(self.desk)
            while await self.desk.step():
                pass
            if self.now >= until:
                break
            self.now = min(until, self.now + 900)
        rows = self.store.all("SELECT * FROM notices WHERE sent=0 ORDER BY id")
        for row in rows:
            self.store.update("notices", row["id"], sent=1)
        return [r["text"] for r in rows]

    def questions(self):
        return [a["title"] for a in self.store.all("SELECT * FROM asks ORDER BY id")]

    def open(self):
        return [a["title"] for a in self.store.all("SELECT * FROM asks WHERE state='waiting'")]

    async def yes(self):
        self.press()
        if self.last()["state"] == "waiting":
            assert self.press("yes").startswith("This one is risky")
            ask = self.last()
            self.desk.press("sure", ask["sure"], ask["fingerprint"][:8])
        await self.done()


@pytest.fixture
def week(tmp_path, monkeypatch):
    async def no_wait(_):
        pass

    def run(go, at=SATURDAY, tags=None, made=None):
        monkeypatch.setattr(versions, "WAITS", (0,))
        monkeypatch.setattr(Week, "tags", TAGS if tags is None else tags)
        monkeypatch.setattr(Week, "made", MADE if made is None else made)

        async def all_of_it():
            w = Week(tmp_path, at)
            w.hands.no_good_backup = lambda: asyncio.sleep(0, "")
            for a in w.server.apps.values():
                a["news"] = "https://news.test/{version}"
            async with await asyncio.start_unix_server(w.server.one, str(tmp_path / "hands.sock")):
                await asyncio.wait_for(go(w), 40)
        asyncio.run(all_of_it())
    return run


SITE, VAULT, PHOTOS = "update Portfolio from 1.0.0 to 1.2.0", "update Passwords from 2.5.1 to 2.5.2", "update Imagio from v1.3.3 to v1.4.0"


def test_on_saturday_at_noon_the_user_is_asked_about_one_app_and_a_yes_updates_it(week):
    async def go(w):
        assert await w.rounds(9 * 60) == [] and not w.asked   # 11:59
        assert await w.rounds(60) == ["ℹ️ Friday: Portfolio 2.0.0 is there, and you have 1.0.0. That's a big step, so something can break, and I "
                                      "don't offer it with a button. What's new: https://news.test/2.0.0\nIf you want it anyway, ask Kaira for it."]
        assert w.questions() == [SITE]
        ask = w.last()
        assert ask["details"] == "What's new: https://news.test/1.2.0" and ask["why"] == "1.2.0 came out 9 days ago, and nothing newer replaced it since."
        assert not ask["risky"] and ask["expires"] == w.now + 12 * HOUR and w.server.changes() == []
        await w.rounds(3 * HOUR)
        assert w.questions() == [SITE]   # one at a time
        await w.yes()
        assert w.server.apps["site"]["version"] == "1.2.0" and w.last()["state"] == "done"
        assert len(w.server.changes()) == 1 and w.jobs()[-1]["owed"] == 0   # the card says it already
        await w.rounds(900)
        assert w.questions() == [SITE, VAULT]
        await w.yes()
        await w.rounds(2 * DAY)
        assert w.questions() == [SITE, VAULT]   # two a week are enough
        await w.rounds(5 * DAY)
        assert w.questions() == [SITE, VAULT, PHOTOS] and await w.rounds() == []   # and the news about 2.0.0 comes once
    week(go)


def test_a_no_is_about_this_version_and_no_answer_is_asked_again_next_week(week):
    async def go(w):
        await w.rounds(HOUR)
        w.press("no")
        await w.done()
        await w.rounds(HOUR)
        assert w.questions() == [SITE, VAULT]
        await w.rounds(DAY)   # no answer
        assert w.last()["state"] == "expired" and w.server.changes() == []
        assert w.jobs()[-1]["state"] == "unanswered" and w.jobs()[-1]["owed"] == 0
        await w.rounds(6 * DAY)
        assert w.questions() == [SITE, VAULT, PHOTOS]   # who wasn't asked for longest comes first
        w.press("no")
        await w.done()
        await w.rounds(HOUR)
        assert w.questions()[3:] == [VAULT]
        w.press("no")
        await w.done()
        await w.rounds(6 * DAY)
        w.places._transport = registry(TAGS | {"you/site": ["1.0.0", "1.1.0", "1.2.0", "1.2.1"]}, MADE | {"you/site:1.2.1": ago(0)})._transport
        await w.rounds(DAY + HOUR)
        assert w.questions()[4:] == ["update Portfolio from 1.0.0 to 1.2.1"]   # the next version is a new question
    week(go)


@pytest.mark.parametrize("made, offered", [
    ({"you/site:1.2.0": ago(2)}, "1.1.0"),                                  # too new, but the one before was fine for long
    ({"you/site:1.2.0": ago(2), "you/site:1.1.0": ago(4)}, None),           # replaced after two days, so it wasn't good
    ({"you/site:1.2.0": ago(4.9), "you/site:1.1.0": ago(9)}, None),
    ({"you/site:1.2.0": ago(5.1), "you/site:1.1.0": ago(9)}, "1.2.0")])
def test_a_version_counts_if_nothing_newer_replaced_it_for_five_days(week, made, offered):
    async def go(w):
        w.server.apps = {"site": w.server.apps["site"]}
        await w.rounds(HOUR)
        assert w.questions() == ([f"update Portfolio from 1.0.0 to {offered}"] if offered else [])
    week(go, made=MADE | made)


@pytest.mark.parametrize("date", ["1970-01-01T00:00:00Z", "0001-01-01T00:00:00Z", "", None, "gone"])
def test_without_a_real_date_a_version_counts_from_when_it_was_first_seen(week, date):
    """Also if its description is gone, which must not hold up the others."""
    made = {k: v for k, v in MADE.items() if "site" not in k}
    async def go(w):
        w.server.apps = {"site": w.server.apps["site"]}
        await w.rounds(HOUR)
        assert w.questions() == [] and await w.rounds() == []
        w.start()   # what it has seen is saved
        await w.rounds(7 * DAY)
        assert w.questions() == [SITE]
    week(go, made=made if date == "gone" else made | {f"you/site:{v}": date for v in ("1.1.0", "1.2.0", "2.0.0")})


def test_what_a_yes_already_showed_to_be_bad_isnt_offered_again(week):
    """One version didn't work, and from the other the user went back."""
    async def go(w):
        w.server.broken = True
        await w.rounds(HOUR)
        await w.yes()
        assert w.last()["state"] == "failed" and w.server.apps["site"]["version"] == "1.0.0"
        w.server.broken = False
        await w.rounds(HOUR)
        await w.yes()
        assert w.server.apps["vault"]["version"] == "2.5.2"
        job = w.desk.add_job("k", "Put my passwords back to the old version")
        turn = w.desk.next_job("friday")
        await w.desk.ask((job["id"], turn["turn"]), "go_back", {"app": "vault"}, "You asked for it.")
        await w.yes()
        assert w.server.apps["vault"]["version"] == "2.5.1"
        del w.server.apps["photos"]
        await w.rounds(22 * DAY)
        assert w.questions() == [SITE, VAULT, "put Passwords back from 2.5.2 to 2.5.1"]
    week(go)


def test_an_app_that_doesnt_run_well_is_asked_about_when_it_does(week):
    async def go(w):
        w.server.apps = {"site": w.server.apps["site"]}
        w.server.refuses = "Portfolio has to run well first."
        await w.rounds(3 * HOUR)
        assert w.questions() == [] and not w.jobs()
        w.server.refuses = ""
        await w.rounds(HOUR + 900)
        assert w.questions() == [SITE]
        w.server.refuses = "Portfolio has to run well first."   # and it broke before the yes
        await w.yes()
        assert w.last()["state"] == "failed" and w.last()["result"].startswith("Nothing was changed.") and not w.server.changes()
        w.server.refuses = ""
        await w.rounds(7 * DAY)
        assert w.questions() == [SITE, SITE]   # that said nothing about the version
    week(go)


def test_no_question_without_a_good_backup_if_the_app_has_data(week):
    async def go(w):
        w.server.apps = {"vault": w.server.apps["vault"]}
        w.hands.no_good_backup = lambda: asyncio.sleep(0, "There's no good backup from last night.")
        await w.rounds(8 * HOUR)
        assert w.questions() == []
    week(go)


@pytest.mark.parametrize("why", ["no key", "hold", "no telegram", "not on the list", "the server is away", "the backup runs"])
def test_when_there_is_nothing_to_ask(week, why):
    async def go(w):
        if why == "no key":
            w.server.can_update = False
        elif why == "hold":
            w.desk.stop_all()
        elif why == "no telegram":
            w.store.set("telegram", "can't be reached")
        elif why == "not on the list":
            for a in w.server.apps.values():
                a["may"] = ["restart", "stop", "start"]
        elif why == "the server is away":
            w.hands._path += "-gone"
        else:
            w.server.busy = "The nightly backup is running right now."
        assert await w.rounds(3 * DAY) == [] and w.questions() == [] and w.asked == []
    week(go)


def test_a_place_that_doesnt_answer_is_tried_three_times_and_spoils_nothing_for_the_others(week):
    async def go(w):
        w.away.add("you/site")
        await w.rounds(8 * HOUR)
        assert w.questions() == [VAULT]
        assert 3 <= len([p for p in w.asked if "you/site" in p]) <= 6
        w.away.clear()
        w.press("no")
        await w.done()
        await w.rounds(7 * DAY - 8 * HOUR + 900)
        assert w.questions()[1] == SITE or SITE in w.questions()
    week(go)


@pytest.mark.parametrize("at, asked", [("2027-01-02 15:00", True), ("2027-01-02 21:00", False), ("2027-01-03 11:00", False), ("2027-01-03 13:00", True),
                                       ("2027-01-04 12:30", False), ("2027-01-01 12:30", False), ("2027-01-02 03:00", False)])
def test_if_the_server_was_off_at_noon_it_happens_a_little_later(week, at, asked):
    async def go(w):
        await w.rounds(900)
        assert bool(w.questions()) == asked
    week(go, at=at)


def test_no_new_question_in_the_evening(week):
    async def go(w):
        await w.rounds(8 * HOUR + 1200)   # 20:10, and only now the answer comes
        w.press("no")
        await w.done()
        await w.rounds(15 * HOUR)
        assert w.questions() == [SITE]
    week(go)


def test_the_question_closes_if_the_user_updated_it_themselves(week):
    async def go(w):
        await w.rounds(HOUR)
        w.server.apps["site"]["version"] = "1.2.0"
        await w.rounds(900)
        assert w.store.one("SELECT state FROM asks WHERE id=1")["state"] == "over"
        assert w.questions() == [SITE, VAULT]
        w.now = _next_morning(w.now + 2 * DAY)   # also long after that Saturday
    week(go)


def test_nothing_is_lost_or_asked_twice_when_the_desk_is_cut_off(week, monkeypatch):
    import core

    class Cut(BaseException):
        pass

    async def go(w):
        w.now += 900
        for point in ("job saved", "question saved"):
            def cut(name, point=point):
                if name == point:
                    raise Cut
            monkeypatch.setattr(core, "checkpoint", cut)
            with pytest.raises(Cut):
                await w.updates.round(w.desk)
            monkeypatch.setattr(core, "checkpoint", lambda _name: None)
            w.start()
            w.hands.no_good_backup = lambda: asyncio.sleep(0, "")
            assert w.questions() == ([] if point == "job saved" else [SITE])
            assert len(w.jobs()) == len(w.questions())   # a job without its question would go to Friday
        await w.rounds(2 * HOUR)
        assert w.questions() == [SITE] and len(await w.rounds()) <= 1
        await w.yes()
        await w.rounds(4 * HOUR)
        assert w.questions() == [SITE, VAULT]
        w.press("no")
        await w.done()
        await w.rounds(HOUR)
        assert len(w.questions()) == 2
    week(go)


def test_an_app_that_is_asked_about_already_isnt_asked_about_twice(week):
    async def go(w):
        job = w.desk.add_job("k", "Update my portfolio")
        turn = w.desk.next_job("friday")
        await w.desk.ask((job["id"], turn["turn"]), "update", {"app": "site", "version": "1.1.0"}, "x")
        await w.rounds(20 * 60)
        assert w.open() == ["update Portfolio from 1.0.0 to 1.1.0", VAULT]
    week(go)


def test_friday_answers_a_question_about_it_and_cant_turn_it_into_something_else(week):
    async def go(w):
        await w.rounds(HOUR)
        assert w.desk.next_job("friday") is None   # nobody has to think about it so far
        w.desk.question(w.last()["id"], "Is that a big change?")
        job = w.desk.next_job("friday")
        mine = (job["id"], job["turn"])
        assert job["question"]["text"] == "Is that a big change?" and job["actions"] == ("update",)
        for action, params in (("stop", {"app": "site"}), ("update", {"app": "site", "version": "2.0.0"}), ("update", {"app": "vault", "version": "2.5.2"})):
            with pytest.raises(Refused, match="not on your list|only about"):
                await w.desk.ask(mine, action, params, "x")
        w.desk.answer(mine, "No, only a small one.")
        assert w.open() == [SITE]
        await w.yes()
        assert w.server.apps["site"]["version"] == "1.2.0"
    week(go)


def test_the_look_asks_little(week):
    async def go(w):
        w.server.apps = {"photos": w.server.apps["photos"]}
        await w.rounds(8 * HOUR)
        looked = {p for p in w.asked if "manifests" in p and "sha256" not in p}
        assert len(looked) == updates.LOOK_BACK
    week(go, tags={"you/photos": ["v1.3.3", *(f"v1.4.{n}" for n in range(40))]}, made={f"you/photos:v1.4.{n}": ago(40 - n) for n in range(40)})
