"""What Friday makes of the things that the desk sees by itself: one message with the reason, updates that are worth it, and what to say about the
user's images. And the safety net: without Friday, the user hears everything as it is."""

import asyncio
from datetime import datetime
from html import unescape

import httpx2
import pytest

import cards
from actions import Refused
from news import News, plain
from test_care import DOWN, MINUTE, play   # noqa: F401
from test_images import SUNDAY, world   # noqa: F401
from test_updates import MADE, SITE, ago, week   # noqa: F401
from watch import A_DAY, DAY, HOUR, WAIT_S, Problem, judge_overview


def turn(w):
    job = w.desk.next_job("friday")
    return job, (job["id"], job["turn"])


# ---------- something is wrong ----------
def test_the_user_gets_one_message_with_the_reason(play):   # noqa: F811
    async def go(w):
        w.desk.arrived("friday")
        w.breaks("portfolio")
        while not w.jobs():
            assert await w.go(MINUTE) == []   # not a word so far
        job, mine = turn(w)
        assert job["topic"] == "trouble" and "portfolio isn't running any more." in job["text"]
        w.desk.finish(mine, "Its disk is full, so it can't start.")
        assert await w.go(HOUR) == []
        row = w.jobs()[0]
        assert row["owed"] == 1 and [unescape(m) for m in cards.job_end(w.desk.job(row["id"]))] == [
            "⚠️ Friday: portfolio isn't running any more.\n\nIts disk is full, so it can't start."]
        assert "got worse: portfolio isn't running" in await w.watch.history({})
        assert len(w.jobs()) == 1 and w.desk.overview()["troubles"]
    play(go)


def test_the_question_says_what_is_wrong_and_nothing_else_comes(play):   # noqa: F811
    async def go(w):
        w.desk.arrived("friday")
        w.breaks("portfolio")
        w.breaks("passwords")
        while not w.jobs():
            await w.go(MINUTE)
        job, mine = turn(w)
        steps = [{"action": "start", "details": {"app": a}} for a in ("vault", "site")]
        await w.desk.ask(mine, "plan", {"steps": steps}, "The server ran out of memory for a moment.")
        card, buttons = cards.ask_card(w.last(), "Friday", [])
        card = unescape(card)
        assert "⚠️ Friday sees 2 problems on your server:" in card and "passwords isn't running any more." in card and "ran out of memory" in card and buttons
        assert await w.go(HOUR) == [] and len(w.jobs()) == 1 and not w.jobs()[0]["facts"]
        w.press()
        await w.done()
        assert await w.go(DAY) == [] and len(w.server.changes()) == 2
    play(go)


@pytest.mark.parametrize("why", ["it thinks for too long", "Claude can't be reached", "it is gone", "it dies each time", "it is stopped"])
def test_without_a_reason_in_time_the_plain_warning_comes(play, why):   # noqa: F811
    async def go(w):
        w.desk.arrived("friday")
        w.breaks("portfolio")
        if why == "it is gone":
            w.desk.left("friday")
            w.now += MINUTE
            assert await w.go(20 * MINUTE) == [DOWN]
            return
        while not w.jobs():
            await w.go(MINUTE)
        if why == "it thinks for too long":
            job, mine = turn(w)
            assert w.now < w.jobs()[0]["due"] <= w.now + WAIT_S
            assert await w.go(w.jobs()[0]["due"] - w.now - 1) == []
            await w.go(1)
            assert await w.go() == [DOWN]
            w.desk.finish(mine, "It ran out of memory.")
            assert await w.go(HOUR) == []
            assert cards.job_end(w.desk.job(job["id"])) == ["🔎 <b>Friday</b> had a look:\nIt ran out of memory."]   # the reason follows
        elif why == "Claude can't be reached":
            job, mine = turn(w)
            w.desk.finish(mine, "", failed=True)
            assert await w.go() == [DOWN] and not w.jobs()[0]["owed"]
        elif why == "it dies each time":
            for _ in range(3):
                w.desk.dropped(turn(w)[1])
            assert await w.go() == [DOWN]
        else:
            w.desk.stop_all()
            assert await w.go() == [DOWN]
    play(go)


def test_something_serious_is_told_at_once_and_the_reason_follows(play):   # noqa: F811
    async def go(w):
        w.desk.arrived("friday")
        w.eyes.disks["/srv/data"] = 96
        assert await w.go(20 * MINUTE) == ["⚠️ Friday: The disk /srv/data is 96 percent full."]
        assert len(w.jobs()) == 1 and not w.jobs()[0]["facts"] and "96 percent" in w.jobs()[0]["text"]
        job, mine = turn(w)
        w.desk.finish(mine, "Imagio has grown by 40 gigabytes this week.")
        assert w.jobs()[0]["owed"] == 1
        w.eyes.disks["/srv/data"] = 99
        assert await w.go(20 * MINUTE) == ["⚠️ Friday: The disk /srv/data is 99 percent full."] and len(w.jobs()) == 2
    play(go)


def test_a_disk_that_fills_up_slowly_waits_for_the_reason_and_the_next_step_keeps_the_question(play):   # noqa: F811
    async def go(w):
        w.desk.arrived("friday")
        w.server.apps["photos"] |= {"may": [*w.server.apps["photos"]["may"], "tidy"], "left_over": 3e9}
        w.eyes.disks["/srv/data"] = 91
        while not w.jobs():
            assert await w.go(MINUTE) == []
        await w.friday("stop", "photos", "Imagio takes up the most.")
        w.eyes.disks["/srv/data"] = 96
        assert await w.go(30 * MINUTE) == ["⚠️ Friday: The disk /srv/data is 96 percent full."]
        assert len(w.jobs()) == 1 and w.last()["state"] == "waiting"
        w.eyes.disks["/srv/data"] = 60
        assert await w.go(30 * MINUTE) == ["✅ Friday: The disk /srv/data has space again."]
        assert w.last()["state"] == "over"   # nobody needs that question any more
    play(go)


def test_what_is_over_before_the_user_heard_of_it_is_no_news(play):   # noqa: F811
    async def go(w):
        w.desk.arrived("friday")
        for _ in range(2):
            w.eyes.free = 0.3
            jobs = len(w.jobs())
            while len(w.jobs()) == jobs:
                assert await w.go(MINUTE) == []
            w.eyes.free = 6.0
            w.watch._due["overview"] = w.now   # it's looked at again within the five minutes
            assert await w.go(1) == [] and w.jobs()[-1]["state"] == "stopped" and not w.jobs()[-1]["owed"]
            assert await w.go(HOUR) == []
        w.breaks("portfolio")
        while len(w.jobs()) == 2:
            await w.go(MINUTE)
        w.breaks("portfolio", "running")
        w.watch._due["overview"] = w.now
        assert await w.go(10 * MINUTE) == [] and w.jobs()[-1]["state"] == "stopped"
        w.breaks("portfolio")   # and again, before it counts as fine for good. Now they do hear of it
        said = await w.go(40 * MINUTE)
        assert said == [DOWN]
    play(go)


def test_what_begins_at_night_waits_until_the_morning(play):   # noqa: F811
    async def go(w):
        w.desk.arrived("friday")
        w.breaks("portfolio")
        w.breaks("passwords")
        assert await w.go(2 * HOUR) == []
        w.breaks("passwords", "running")
        assert await w.go(2 * HOUR + 20 * MINUTE) == [] and not w.jobs()   # 7:20
        w.eyes.disks["/srv/data"] = 96   # that one can't wait
        assert await w.go(30 * MINUTE) == ["⚠️ Friday: The disk /srv/data is 96 percent full."] and not w.jobs()
        w.eyes.disks["/srv/data"] = 60
        said = []
        while not w.jobs():
            said += await w.go(MINUTE)
        job, mine = turn(w)
        assert datetime.fromtimestamp(w.now).hour == 8 and w.jobs()[0]["facts"] == DOWN and "passwords" not in job["text"]
        w.desk.finish(mine, "Its disk is full.")
        assert said + await w.go(DAY) == ["✅ Friday: The disk /srv/data has space again."] and len(w.jobs()) == 1
        brief = "what was over by itself before you told the user of it:\n  from about Wednesday, 30 December, 03:"
        for said in (await w.watch.week({}), await w.watch.history({})):
            assert brief in said and "got worse: portfolio" in said and "worse: passwords" not in said
        w.breaks("portfolio", "running")
        assert await w.go(2 * HOUR) == ["✅ Friday: portfolio runs fine again."]
    play(go, "2026-12-30 01:00")


def test_if_friday_is_gone_in_the_morning_the_plain_warning_comes(play):   # noqa: F811
    async def go(w):
        w.desk.arrived("friday")
        w.breaks("portfolio")
        assert await w.go(2 * HOUR) == []
        w.start()   # the desk restarted, and Friday isn't back
        said = await w.go(2 * HOUR + 50 * MINUTE)
        assert said == [] and await w.go(20 * MINUTE) == [DOWN]
        assert await w.go(HOUR) == [] and len(w.jobs()) == 1 and not w.jobs()[0]["facts"]
    play(go, "2026-12-30 01:00")


def test_it_begins_only_so_often_in_a_day_and_then_the_plain_warnings_come(play):   # noqa: F811
    async def go(w):
        w.desk.arrived("friday")
        for n in range(A_DAY + 2):
            w.eyes.ports = [*w.eyes.ports, 9000 + n]
            w.watch._due["security"] = w.now
            said = await w.go(4 * MINUTE)
            assert said == ([] if n < A_DAY else [f"⚠️ Friday: Port {9000 + n} is new. Every device in your home network can reach it."])
            if n < A_DAY:
                w.desk.finish(turn(w)[1], "That's the new app.")
                assert w.jobs()[-1]["owed"] == 1
        assert len(w.jobs()) == A_DAY
        w.now += DAY
        w.breaks("portfolio")
        await w.go(20 * MINUTE)
        assert len(w.jobs()) == A_DAY + 1
    play(go, "2026-12-30 09:00")


def test_a_power_cut_loses_no_held_back_warning(play):   # noqa: F811
    async def go(w):
        w.desk.arrived("friday")
        w.breaks("portfolio")
        while not w.jobs():
            await w.go(MINUTE)
        turn(w)
        w.start()   # nobody is here now
        w.now += WAIT_S
        assert await w.go() == [DOWN]
        job, mine = turn(w)   # it gets its job again
        w.desk.finish(mine, "x")
        assert await w.go(HOUR) == [] and len(w.jobs()) == 1
    play(go)


def test_what_counts_as_serious():
    from test_watch import Clock, Server
    server = Server(Clock())
    server.disks["/srv/data"], server.heat = 92, 90
    assert [p.serious for p in judge_overview(server.overview(), {}, {}, 1e9, {})] == [False, False]
    server.disks["/srv/data"], server.heat = 97, 96
    assert [p.serious for p in judge_overview(server.overview(), {}, {}, 1e9, {})] == [True, True]
    assert not Problem("x", "y").serious


# ---------- new versions ----------
NEWS = ["Portfolio runs 1.0.0. New: 1.2.0, out for 9 days and the newest since then. A big step is there, too: 2.0.0.",
        "Passwords runs 2.5.1. New: 2.5.2, out for 8 days and the newest since then.",
        "Imagio runs v1.3.3. New: v1.4.0, out for 70 days and the newest since then."]


def test_friday_decides_about_all_new_versions_at_once_and_can_put_them_into_one_plan(week):   # noqa: F811
    async def go(w):
        w.desk.arrived("friday")
        assert await w.rounds(900) == [] and len(w.jobs()) == 1 and not w.questions()
        job, mine = turn(w)
        assert all(line in job["text"] for line in NEWS) and job["topic"] == "updates" and "plan" not in job["actions"]
        steps = [{"action": "update", "details": {"app": a, "version": v}} for a, v in (("vault", "2.5.2"), ("site", "1.2.0"))]
        await w.desk.ask(mine, "plan", {"steps": steps}, "Both close a security hole.")
        await w.rounds(HOUR)
        assert w.open() == [w.last()["title"]] and len(w.jobs()) == 1
        w.server.apps["vault"]["version"] = "2.5.2"   # the user did one of them: the rest is still worth it
        await w.rounds(900)
        assert w.last()["state"] == "waiting"
        w.server.apps["site"]["version"] = "1.2.0"
        await w.rounds(900)
        assert w.last()["state"] == "over" and await w.rounds(3 * DAY) == [] and len(w.jobs()) == 1
    week(go)


def test_friday_can_keep_quiet_and_reads_the_reason_next_week(week):   # noqa: F811
    async def go(w):
        w.desk.arrived("friday")
        await w.rounds(900)
        w.desk.keep_quiet(turn(w)[1], "Only small repairs.")
        assert await w.rounds(3 * DAY) == [] and len(w.jobs()) == 1 and not w.jobs()[0]["owed"] and not w.questions()
        await w.rounds(4 * DAY)
        job, mine = turn(w)
        assert "you kept quiet: Only small repairs." in job["text"] and "2.0.0" not in job["text"]   # the big step comes up once
        w.desk.finish(mine, "Imagio 3 is a big step. Say the word if you want it.")
        assert w.jobs()[1]["owed"] == 1 and not w.questions()
        with pytest.raises(Refused):
            w.desk.add_job("k", "Hello", "friday")
            w.desk.keep_quiet(turn(w)[1], "I don't want to.")   # only for what nobody asked for
    week(go)


@pytest.mark.parametrize("why", ["it is gone", "Claude can't be reached", "it never takes the job"])
def test_if_friday_cant_decide_the_desk_asks_by_itself(week, why):   # noqa: F811
    async def go(w):
        if why != "it is gone":
            w.desk.arrived("friday")
        said = await w.rounds(900)
        if why == "Claude can't be reached":
            w.desk.finish(turn(w)[1], "", failed=True)
        said += await w.rounds(HOUR)
        assert w.questions() == [SITE] and len(said) == 1 and "2.0.0" in said[0]
    week(go)


@pytest.mark.parametrize("whole_plan", [False, True])
def test_a_no_is_remembered_and_a_young_version_is_named_with_its_age(week, whole_plan):   # noqa: F811
    async def go(w):
        w.desk.arrived("friday")
        w.server.apps = {k: w.server.apps[k] for k in ("site", "vault")}
        await w.rounds(900)
        job, mine = turn(w)
        assert "Passwords runs 2.5.1. New: 2.5.2, out for 2 days." in job["text"]
        update = {"app": "site", "version": "1.2.0"}
        steps = [{"action": "update", "details": update}, {"action": "restart", "details": {"app": "vault"}}]
        await w.desk.ask(mine, *(("plan", {"steps": steps}) if whole_plan else ("update", update)), "x")
        w.press("no")
        await w.done()
        await w.rounds(7 * DAY)
        assert "Portfolio" not in w.jobs()[-1]["text"] and "Passwords" in w.jobs()[-1]["text"]
    week(go, made=MADE | {"you/vault:2.5.2": ago(2)})


# ---------- what comes once a week, when the user wants it ----------
def keep(w, **regular):
    job = w.desk.add_job(f"k{w.now}", "x", "friday", {"said": "from now on please"})
    w.desk.memory.remember((job["id"], turn(w)[0]["turn"]), "like", f"You want it {regular}.", "from now on", regular=regular)
    w.desk.stop_job(job["id"])


def test_the_user_can_move_the_look_for_updates_or_leave_it_out(week):   # noqa: F811
    async def go(w):
        keep(w, what="updates", day="Monday", hour=18)
        await w.rounds(2 * DAY + 5 * HOUR)   # Monday, 16:50
        assert not w.questions()
        await w.rounds(HOUR + 20 * MINUTE)
        assert w.questions() == [SITE]
        w.press("no")
        await w.done()
        keep(w, what="updates", day="never")
        await w.rounds(15 * DAY)
        assert w.questions() == [SITE]
        w.desk.memory.undo(w.store.one("SELECT token FROM memories ORDER BY id DESC LIMIT 1")["token"])
        assert w.desk.memory.when("friday", "updates", (5, 12))[:2] == (0, 18)
    week(go)


@pytest.mark.parametrize("new", [False, True])
def test_the_user_can_move_the_report(play, new):   # noqa: F811
    """Also if they say so before the watch of a new desk began."""
    async def go(w):
        def weekly():
            return [j["key"] for j in w.jobs() if j["key"].startswith("weekly")]
        if not new:
            w.watch.report()
        keep(w, what="report", day="friday", hour=20)
        w.watch.report()
        for day, hour, many in ((1, 19, 0), (1, 21, 1), (3, 10, 1)):   # Friday the 1st at 20:00, and not on Sunday the 3rd
            w.now = datetime(2027, 1, day, hour).timestamp()
            w.watch.report()
            assert len(weekly()) == many
    play(go)


@pytest.mark.parametrize("said", [{"what": "backup", "day": "monday"}, {"what": "report", "day": "tomorrow"}, {"what": "report", "day": "monday", "hour": 25},
                                  {"what": "report", "day": "monday", "hour": "late"}])
def test_a_time_that_makes_no_sense_isnt_kept(play, said):   # noqa: F811
    async def go(w):
        with pytest.raises(Refused):
            keep(w, **said)
        assert not w.desk.memory.lines("friday")
    play(go)


# ---------- the user's images ----------
@pytest.mark.parametrize("numbers, begins, has, hasnt", [
    ([3], "🐳 Friday: Nobody notices when it hangs.\n\n1. ", ("health", "For Claude: “"), ("megabytes",)),
    ([2, 3], "🐳 Friday: Nobody notices when it hangs.\n\n1. ", ("health", "administrator", "2. "), ("3. ", "900"))])
def test_friday_picks_what_is_worth_telling_about_the_images(world, numbers, begins, has, hasnt):   # noqa: F811
    async def go(w):
        w.app("you/site", check=None, user="", mb=900)
        w.desk.arrived("friday")
        assert await w.round(SUNDAY + 900) == []
        job, mine = turn(w)
        assert job["topic"] == "images" and "1. " in job["text"] and "2. " in job["text"] and not job["actions"]
        w.desk.pick(mine, numbers, "Nobody notices when it hangs.")
        (said,) = await w.round(SUNDAY + 1800)
        assert said.startswith(begins) and all(x in said for x in has) and not any(x in said for x in hasnt), said
        assert not w.store.one("SELECT owed FROM jobs")["owed"] and await w.round(SUNDAY + 3 * DAY) == []
    world(go)


def test_a_password_is_told_even_if_friday_leaves_it_out_and_otherwise_it_may_say_nothing(world):   # noqa: F811
    async def go(w):
        w.app("you/site", check=None)
        w.desk.arrived("friday")
        await w.round(SUNDAY + 900)
        w.desk.pick(turn(w)[1], [], "It works without.")
        assert await w.round(SUNDAY + DAY) == [] and w.store.one("SELECT quiet FROM jobs")["quiet"]
        w.app("you/site", check=None, env=("DB_PASSWORD=abc123",))
        await w.round(SUNDAY + 7 * DAY + 900)
        w.desk.pick(turn(w)[1], [], "Nothing.")
        (said,) = await w.round(SUNDAY + 7 * DAY + 1800)
        assert "DB_PASSWORD" in said and "abc123" not in said and "Nothing." not in said
    world(go)


@pytest.mark.parametrize("how", ["finished", "failed", "late"])
def test_without_a_choice_the_user_gets_all_of_it(world, how):   # noqa: F811
    async def go(w):
        w.app("you/site", check=None)
        w.desk.arrived("friday")
        await w.round(SUNDAY + 900)
        _, mine = turn(w)
        if how == "late":
            w.now += 31 * MINUTE
            await w.desk.step()
        else:
            w.desk.finish(mine, "Something.", failed=how == "failed")
        (said,) = await w.round(w.now + 1)
        assert said.startswith("🐳 Friday: 2 things about your Docker images.") and "health" in said
        assert not w.store.one("SELECT owed FROM jobs")["owed"]
    world(go)


# ---------- what the makers write ----------
def releases(*rows):
    return [{"tag_name": tag, "body": body, "published_at": "2026-12-20T10:00:00Z", "draft": False, "prerelease": tag.endswith("rc1")} for tag, body in rows]


class App:
    def __init__(self, news="https://github.com/them/app/releases/tag/v{version}"):
        self.news = news

    async def app(self, name):
        return name, {"name": "App", "version": "1.4.0", "news": self.news}


def read(answer, news=None, **params):
    asked = []

    def there(request):
        asked.append(str(request.url))
        return answer(request) if callable(answer) else httpx2.Response(200, json=answer)
    look = News(App(news) if news is not None else App(), httpx2.MockTransport(there)).look({"name": "app", **params})
    try:
        return asyncio.run(look), asked
    except Refused as e:
        return str(e), asked


def test_what_the_makers_write_about_the_versions_after_the_one_that_runs():
    rows = releases(("v1.6.0", "## New\r\n\r\n\r\n* A **map** [#12](https://x.test/12) ![x](https://x.test/p.png)<!-- hidden -->"), ("v2.0.0-rc1", "no"), ("v1.5.0", "Closes a security hole."),
                    ("v1.4.0", "old"), ("cli-v9.9", "another program"))
    said, asked = read(rows)
    assert "## v1.6.0, from 2026-12-20\n## New\n" in said and "map #12" in said and "x.test" not in said and "hidden" not in said
    assert said.index("v1.6.0") < said.index("v1.5.0") and "security hole" in said and not any(x in said for x in ("rc1", "old", "another"))
    assert asked == ["https://api.github.com/repos/them/app/releases?per_page=40"]
    assert "security hole" in read(rows, text="1.5.0")[0] and "map" not in read(rows, text="v1.5.0")[0]
    assert read(rows, text="1.7.0")[0] == "The makers of App write nothing about this version."


def test_long_news_are_cut_and_nothing_else_is_asked():
    said, _ = read(releases(*((f"v1.{n}.0", "x " * 9000) for n in range(5, 30))))
    assert len(said) < 15_000 and "and 13 older ones" in said
    for news in ("", "https://elsewhere.test/{version}", "http://github.com/them/app/releases/tag/{version}", "https://github.com.evil.test/a/b/releases/tag/{version}"):
        said, asked = read([], news=news)
        assert "don't know where" in said and asked == []


@pytest.mark.parametrize("answer", [lambda r: httpx2.Response(403), lambda r: httpx2.Response(200, text="<html>"), lambda r: httpx2.Response(302, headers={"location": "http://192.168.1.2/x"}),
                                    lambda r: httpx2.Response(200, content=b"[" + b" " * 5_000_000), lambda r: (_ for _ in ()).throw(httpx2.ConnectError("away"))])
def test_if_github_cant_tell_friday_says_so(answer):
    said, asked = read(answer)
    assert said == "GitHub can't tell what is new right now." and len(asked) == 1


def test_a_project_that_moved_is_found():
    def there(request):
        return httpx2.Response(301, headers={"location": "https://api.github.com/repositories/7/releases"}) if "repos/" in str(request.url) else httpx2.Response(200, json=releases(("v1.5.0", "Hello")))
    assert "Hello" in read(there)[0]


def test_big_steps_come_last():
    said, _ = read(releases(("v2.1.0", "big"), ("v1.9.0", "small"), ("v1.5.0", "old")))
    assert said.index("v1.9.0") < said.index("v1.5.0") < said.index("v2.1.0")


def test_plain_text():
    assert plain("**Bold** and `code`, see [here](https://a.test/b) and [[GHSA-1]](https://a.test/c), SET_THIS\n\n\nhttps://a.test") == "Bold and code, see here and [GHSA-1], SET_THIS"
