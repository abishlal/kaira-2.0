"""Kaira on Telegram, against a pretend desk. The connection to Telegram itself is tested in desk/tests."""

import asyncio
import json
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace

import numpy as np
import pytest

import main
from chat import TelegramChat, as_prompt, plain, wants_all
from desk import Desk, report_prompt
from mood import Mood
from session import Session
from test_brain import HANG, delta, make_brain, result
from test_desk import PretendDesk, Socket, Speech, call, setup
from tools import TurnState, build_tools


class Script:
    """A brain that answers with these events."""

    def __init__(self, *events):
        self.events, self.asked, self.seen = events, [], []

    async def ask(self, text, **seen):
        self.asked.append(text)
        self.seen.append(seen)
        for event in self.events:
            yield event

    async def interrupt(self):
        pass


def text(said):
    return {"type": "text", "text": said}


@asynccontextmanager
async def world(db, tmp_path, *events):
    pretend = PretendDesk(tmp_path / "d.sock")
    await pretend.start()
    shown = []

    class Screen(Socket):
        async def send_json(self, msg):
            shown.append(msg)

    ctx = SimpleNamespace(db=db, speech=Speech(), brain=Script(*events), desk=Desk(pretend.path), widget=lambda _name: None, shown=shown,
                          mood=Mood(), turn=TurnState())
    ctx.chat, ctx.hub = TelegramChat(ctx), main.Hub(ctx)
    ctx.page = Session(Screen(), ctx)
    try:
        yield pretend, ctx
    finally:
        await pretend.stop()


def test_an_answer_goes_to_telegram_and_into_the_same_conversation(db, tmp_path):
    async def run():
        async with world(db, tmp_path, text("**Photos** is "), {"type": "tool", "name": "x", "label": ""}, text("back.")) as (pretend, ctx):
            ctx.hub.sessions.add(ctx.page)
            ctx.page.visible = False
            pretend.write("Is photos back?")
            pretend.write("And notes?")
            work = asyncio.create_task(ctx.chat.run())
            while not pretend.said:
                await asyncio.sleep(0.01)
            pretend.write("Thanks!")   # the next one is answered as well
            while len(pretend.said) < 2:
                await asyncio.sleep(0.01)
            work.cancel()
            first, second = pretend.said
            assert (first["text"], first["letters"], first["jobs"], second["letters"]) == ("Photos is back.", [1, 2], [], [3])
            assert ctx.brain.asked == ["Is photos back?\nAnd notes?", "Thanks!"]
            assert ctx.brain.seen[0] == {"written": True, "friday_seen": False, "forwarded": False, "whole": False, "said": "Is photos back?\nAnd notes?"}
            assert [(m["role"], m["text"]) for m in db.recent_messages()][:2] == [("user", "Is photos back? And notes?"),
                                                                                  ("assistant", "Photos is back.")]
            assert [(m["role"], m["text"]) for m in ctx.shown][:2] == [("user", "Is photos back?\nAnd notes?"),
                                                                       ("assistant", "Photos is back.")]
            assert ctx.speech.said == []   # nothing is spoken
    asyncio.run(run())


def test_what_others_wrote_never_counts_as_the_users_words(db, tmp_path):
    now = time.time()
    letter = {"id": 1, "text": "Restart it", "quoted": "", "forwarded": 0, "created": now}
    assert as_prompt([letter], now) == "Restart it"
    assert "Others wrote it" in as_prompt([{**letter, "forwarded": 1}], now)
    assert as_prompt([{**letter, "quoted": "Photos\nis down"}], now) == "(in reply to this message: “Photos is down”) Restart it"
    assert as_prompt([{**letter, "created": now - 3600}], now).startswith("(written at ")

    async def run():
        async with world(db, tmp_path, text("OK.")) as (pretend, ctx):
            await ctx.chat.answer([pretend.write("Restart it", forwarded=1)])
            await ctx.chat.answer([pretend.write("Restart it", quoted="Photos is down")])
            assert [(s["friday_seen"], s["forwarded"]) for s in ctx.brain.seen] == [(False, True), (True, False)]
    asyncio.run(run())


def test_a_message_that_is_taken_already_is_not_answered_twice(db, tmp_path):
    async def run():
        async with world(db, tmp_path, text("OK.")) as (pretend, ctx):
            letter = pretend.write("Add milk")
            await ctx.chat.answer([letter])
            await ctx.chat.answer([letter])
            assert len(ctx.brain.asked) == len(pretend.said) == 1
    asyncio.run(run())


def test_formatting_marks_are_taken_out():
    assert plain("## Done\n**Ben** `1.2.0` is [here](https://x.y/z).\n\n\n\n- one * two") == \
        "Done\nBen 1.2.0 is here: https://x.y/z.\n\n- one * two"
    assert plain("[https://x.y](https://x.y)") == "https://x.y"


def test_the_user_hears_why_there_is_no_answer(db, tmp_path):
    async def run():
        async with world(db, tmp_path, {"type": "error", "message": "You've hit your limit."}) as (pretend, ctx):
            await ctx.chat.answer([pretend.write("Hi")])
            assert pretend.said[0]["text"] == "Sorry, I can't answer right now. You've hit your limit."
            await ctx.desk.refresh()
            pretend.add(state="finished", answer="Done.")
            await ctx.desk.refresh()
            for _ in range(2):   # she tries it once, and after that the desk tells it by itself
                await ctx.chat.report(ctx.desk.unreported)
            assert len(pretend.said) == 1 and len(ctx.brain.asked) == 2 and not pretend.jobs[1]["told"]
    asyncio.run(run())


@pytest.mark.parametrize("said, all_of_it", [
    ("Give me the full report here", True), ("list all apps", True), ("What are the details?", True), ("Send me the weekly report", True),
    ("Is Imagio running?", False), ("Is the disk full?", False), ("Restart photos", False), ("Listen to this", False)])
def test_when_the_user_wants_to_read_the_whole_text(said, all_of_it):
    assert wants_all(said) is all_of_it


class AsksFriday(Script):
    """Hands everything to Friday with the real tool, and then says something short, as the real Claude does."""

    def __init__(self, ctx, said):
        super().__init__()
        self.ctx, self.said, self.heard = ctx, said, []
        self.tools = build_tools(ctx.db, ctx.hub.broadcast_widget, ctx.turn, ctx.desk)

    async def ask(self, text, **read):
        self.ctx.turn.reset(**read)
        done = read.get("about")
        self.heard.append(await call(self.tools, *(("friday_jobs", {"number": done[0]["id"]}) if done else ("ask_friday", {"job": text}))))
        yield {"type": "text", "text": self.said}


REPORT = "All 12 apps run.\n" + "\n".join(f"- app {i}: fine, no restarts" for i in range(120))


def test_who_asks_for_the_report_on_telegram_gets_all_of_it(db, tmp_path):
    async def run():
        async with world(db, tmp_path) as (pretend, ctx):
            ctx.brain = AsksFriday(ctx, "Here it is.")
            pretend.end = {"state": "finished", "answer": REPORT}
            await ctx.chat.answer([pretend.write("Give me the full report here")])
            assert pretend.said[0]["text"] == f"Here it is.\n\n{REPORT}"
            assert "by itself" in ctx.brain.heard[0][0]["next"]
            await ctx.chat.answer([pretend.write("Is everything fine?")])   # then only her short version
            assert pretend.said[1]["text"] == "Here it is." and "next" not in ctx.brain.heard[1][0]
    asyncio.run(run())


def test_a_report_that_takes_longer_still_comes_whole(db, tmp_path, monkeypatch):
    monkeypatch.setattr("tools.FRIDAY_WAIT_S", 0.05)

    async def run():
        async with world(db, tmp_path) as (pretend, ctx):
            ctx.brain = AsksFriday(ctx, "Friday is done.")
            pretend.end, pretend.delay = {"state": "finished", "answer": REPORT, "chat": True}, 0.2
            await ctx.chat.answer([pretend.write("The full report, please")])
            assert pretend.said[0]["text"] == "Friday is done."
            await asyncio.sleep(0.3)
            await ctx.hub.check_desk()
            await ctx.hub._report_task
            assert pretend.said[1]["text"] == f"Friday is done.\n\n{REPORT}" and pretend.said[1]["jobs"] == [1]
    asyncio.run(run())


def test_without_an_open_page_she_tells_the_end_of_a_job_on_telegram(db, tmp_path):
    async def run():
        async with world(db, tmp_path, text("Photos runs again.")) as (pretend, ctx):
            pretend.telegram = "can't be reached"
            pretend.add(state="finished", answer="Online.", may_go_on=True)
            await ctx.hub.check_desk()
            assert ctx.hub._report_task is None   # she couldn't tell anyone
            pretend.telegram = "connected"
            for _ in range(2):
                await ctx.hub.check_desk()
                await ctx.hub._report_task
            assert [(s["text"], s["jobs"], s["followed"]) for s in pretend.said] == [("Photos runs again.", [1], False)]
            assert ctx.brain.asked == [report_prompt([pretend.jobs[1]])] and ctx.brain.seen[0]["about"][0]["id"] == 1
            assert ctx.brain.seen[0]["written"] and ctx.brain.seen[0]["friday_seen"]
            assert [m["role"] for m in db.recent_messages()] == ["assistant"]
    asyncio.run(run())


def test_what_she_says_on_her_page_also_goes_to_telegram(db, tmp_path):
    async def run():
        async with world(db, tmp_path, text("Photos is back.")) as (pretend, ctx):
            ctx.hub.sessions.add(ctx.page)
            pretend.add(state="finished", answer="Online.")
            await ctx.hub.check_desk()
            await ctx.hub._report_task
            await ctx.page._task
            assert ctx.speech.said == ["Photos is back."]
            assert [(s["text"], s["jobs"], s["followed"]) for s in pretend.said] == [("Photos is back.", [1], True)]
    asyncio.run(run())


class Slow(Script):
    """Thinks until it's told to go on."""

    def __init__(self, *events):
        super().__init__(*events)
        self.go = asyncio.Event()

    async def ask(self, text, **seen):
        self.asked.append(text)
        await self.go.wait()
        for event in self.events:
            yield event


@pytest.mark.parametrize("moment", ["before she begins", "while she thinks", "after her first sentence", "while she speaks", "after it all"])
@pytest.mark.parametrize("followed", [True, False])
def test_the_page_closes_and_the_result_still_arrives_exactly_once(db, tmp_path, moment, followed):
    """Issue 23: it used to count as told before she had said anything."""
    async def run():
        async with world(db, tmp_path) as (pretend, ctx):
            first, rest = text("Photos is back. "), text("It runs well.")
            ctx.brain, voice = Slow(first, rest), asyncio.Event()
            if moment == "after her first sentence":
                class Halfway(Slow):
                    async def ask(self, asked, **seen):
                        self.asked.append(asked)
                        yield first
                        await self.go.wait()
                        yield rest
                ctx.brain = Halfway()
            page = ctx.page
            ctx.hub.sessions.add(page)
            pretend.follows = followed
            pretend.add(state="finished", answer="It runs.")
            if moment == "before she begins":
                page.state = "speaking"
            if moment == "while she speaks":
                async def tts(*_):
                    voice.set()
                    return b"\0\0" * 24000 * 3
                ctx.speech.tts = tts
            await ctx.hub.check_desk()
            await asyncio.sleep(0.05)
            if moment != "before she begins":
                await ctx.hub._report_task
                await asyncio.sleep(0.05)
                assert len(ctx.brain.asked) == 1 and not pretend.jobs[1]["told"]
            if moment in ("while she speaks", "after it all"):
                ctx.brain.go.set()
                await asyncio.wait_for(voice.wait() if moment == "while she speaks" else page._task, 5)
                for _ in range(40):   # she speaks for 3 seconds, and a busy computer needs a moment until the desk knows it
                    await asyncio.sleep(0.05)
                    if pretend.jobs[1]["told"]:
                        break
            ctx.hub.sessions.discard(page)
            await page.close()
            heard_on_page = pretend.jobs[1]["told"]
            assert heard_on_page is (moment in ("while she speaks", "after it all"))   # her words were complete
            ctx.brain.go.set()
            for _ in range(3):   # the next rounds
                if ctx.hub._report_task:
                    await asyncio.wait_for(ctx.hub._report_task, 5)
                await ctx.hub.check_desk()
                await asyncio.sleep(0.02)
            said = [x["text"] for x in pretend.said]
            assert said == (["Photos is back. It runs well."] if followed or not heard_on_page else []) and pretend.jobs[1]["told"]
    asyncio.run(run())


def test_a_quick_answer_is_not_lost_either_if_the_page_closes(db, tmp_path):
    """The same for a job that ended while she was asked: she knows how it went, but hasn't said it yet."""
    async def run():
        for where in ("page", "telegram"):
            (tmp_path / where).mkdir()
            async with world(db, tmp_path / where) as (pretend, ctx):
                pretend.end = {"state": "finished", "answer": "Photos runs."}
                thinks = asyncio.Event()

                class Brain(AsksFriday):
                    async def ask(self, asked, **read):
                        async for event in super().ask(asked, **read):
                            thinks.set()
                            if not read.get("about"):
                                await asyncio.sleep(60 if where == "page" else 0)
                            yield event

                    async def interrupt(self):
                        ctx.turn.interrupted()
                ctx.brain = Brain(ctx, "It runs.")
                if where == "page":
                    ctx.hub.sessions.add(ctx.page)
                    await ctx.page.on_message({"type": "text", "text": "Is photos running?"})
                    await asyncio.wait_for(thinks.wait(), 5)
                    await ctx.desk.refresh()
                    assert ctx.hub.untold == [] and not pretend.jobs[1]["told"]   # she is at it
                    ctx.hub.sessions.discard(ctx.page)
                    await ctx.page.close()
                    await ctx.hub.check_desk()
                    await ctx.hub._report_task
                else:
                    await ctx.chat.answer([pretend.write("Is photos running?")])
                await ctx.hub.check_desk()
                assert [x["text"] for x in pretend.said] == ["It runs."] and pretend.jobs[1]["told"] and ctx.hub.untold == []
    asyncio.run(run())


def test_talking_over_the_news_does_not_lose_it_and_does_not_repeat_it_for_ever(db, tmp_path):
    async def run():
        async with world(db, tmp_path) as (pretend, ctx):
            ctx.brain = Slow(text("Photos is back."))
            ctx.hub.sessions.add(ctx.page)
            pretend.add(state="finished", answer="It runs.")
            for _ in range(3):
                await ctx.hub.check_desk()
                await ctx.hub._report_task
                await asyncio.sleep(0.05)
                await ctx.page.barge_in(listen=False)   # the user does something else
            assert len(ctx.brain.asked) == 2 and not pretend.jobs[1]["told"] and pretend.said == []   # now the desk tells it
    asyncio.run(run())


# ---------- a phone that loses its network ----------
def another_page(ctx):
    """The same phone, back again."""
    shown = []

    class Screen(Socket):
        async def send_json(self, msg):
            shown.append(msg)
    page = Session(Screen(), ctx)
    ctx.hub.sessions.add(page)
    return page, shown


@pytest.mark.parametrize("noticed", [True, False])
@pytest.mark.parametrize("spoken", [True, False])
def test_an_answer_is_not_lost_with_the_connection(db, tmp_path, spoken, noticed):
    """It used to end with "…" when the connection broke, and nobody ever got the rest. `noticed`: her program knows that the
    connection is gone. That can take 40 seconds, and the phone is often back sooner."""
    async def run():
        async with world(db, tmp_path) as (pretend, ctx):
            ctx.brain, understood = Slow(text("It rains. "), text("Take a coat.")), asyncio.Event()

            async def stt(_audio):
                await understood.wait()
                return "Do I need a coat?", 5
            ctx.speech.stt, old = stt, ctx.page
            ctx.hub.sessions.add(old)
            if spoken:
                old._task = asyncio.create_task(old._run_turn(audio=np.zeros(16000, np.int16)))
            else:
                await old.on_message({"type": "text", "text": "Do I need a coat?"})
            await asyncio.sleep(0.02)
            if noticed:
                ctx.hub.sessions.discard(old)
                await old.close()
            _, shown = another_page(ctx)
            understood.set()
            await asyncio.sleep(0.02)
            ctx.brain.go.set()
            await asyncio.wait_for(asyncio.wait({old._task}), 5)
            assert [(m["role"], m["text"]) for m in db.recent_messages()] == [("user", "Do I need a coat?"), ("assistant", "It rains. Take a coat.")]
            lines = [(m["role"], m["text"]) for m in shown if m["type"] == "transcript" and m["final"]]
            assert lines[-1] == ("assistant", "It rains. Take a coat.") and len(lines) == (2 if spoken else 1)
    asyncio.run(run())


def test_a_new_question_need_not_wait_for_an_answer_that_the_lost_connection_left(db, tmp_path):
    """Claude answers one at a time. A question to Friday can take 20 s, and then she only said that she isn't done yet."""
    async def run():
        async with world(db, tmp_path) as (pretend, ctx):
            ctx.brain, cut = Slow(text("All is well.")), []

            async def interrupt():
                cut.append(True)
            ctx.brain.interrupt, old = interrupt, ctx.page
            ctx.hub.sessions.add(old)
            await old.on_message({"type": "text", "text": "How is the server?"})
            await asyncio.sleep(0.02)
            ctx.hub.sessions.discard(old)
            await old.close()
            assert not old._task.done() and not cut   # it goes on, as long as nobody asks anything else
            page, shown = another_page(ctx)
            await page.on_message({"type": "text", "text": "Are you there?"})
            await asyncio.sleep(0.02)
            assert old._task.cancelled() and cut == [True]
            ctx.brain.go.set()
            await asyncio.wait_for(asyncio.wait({page._task}), 5)
            assert [m["text"] for m in db.recent_messages()] == ["How is the server?", "Are you there?", "All is well."]
    asyncio.run(run())


def test_what_friday_found_after_the_connection_broke_is_told_once(db, tmp_path):
    async def run():
        async with world(db, tmp_path) as (pretend, ctx):
            pretend.delay, ctx.brain = 0.1, AsksFriday(ctx, "It runs.")
            ctx.hub.sessions.add(old := ctx.page)
            await old.on_message({"type": "text", "text": "Is photos running?"})
            await asyncio.sleep(0.03)
            ctx.hub.sessions.discard(old)
            await old.close()   # while Friday looks
            await asyncio.wait({old._task or asyncio.create_task(asyncio.sleep(0.2))})
            for _ in range(2):
                await ctx.hub.check_desk()
                if ctx.hub._report_task:
                    await ctx.hub._report_task
            assert [x["text"] for x in pretend.said] == ["It runs."] and pretend.jobs[1]["told"]
            assert [m["text"] for m in db.recent_messages()] == ["Is photos running?", "It runs."]
    asyncio.run(run())


def test_a_phone_that_hangs_holds_up_nobody_else(db, tmp_path):
    """Until its connection counts as gone, sending to it can wait for long. Her answers on Telegram waited, too."""
    async def run():
        async with world(db, tmp_path, text("Hi.")) as (pretend, ctx):
            async def hangs(_msg):
                await asyncio.sleep(3600)
            ctx.page.ws.send_json = hangs
            ctx.hub.sessions.add(ctx.page)
            _, shown = another_page(ctx)
            await asyncio.wait_for(ctx.chat.answer([pretend.write("Hello")]), 5)
            assert pretend.said[0]["text"] == "Hi." and [m["text"] for m in shown] == ["Hello", "Hi."]
    asyncio.run(run())


# ---------- her tools ----------
def test_the_desk_learns_whom_to_keep_posted_and_where_they_asked(db, recorder, tmp_path):
    async def run():
        async with setup(db, recorder, tmp_path) as (pretend, turn, d, ts):
            main.update_settings({"user_name": "Abhi"})
            await call(ts, "ask_friday", {"job": "Look at photos"})
            turn.reset(written=True)
            await call(ts, "ask_friday", {"job": "Look at notes"})
            added = [r for r in pretend.requests if r["do"] == "add_job"]
            assert [r["follow"] for r in added] == [{"name": "Abhi", "chat": False, "said": ""}, {"name": "Abhi", "chat": True, "said": ""}]
            assert [r["after"] for r in added] == [None, None]
            main.update_settings({"user_name": ""})
    asyncio.run(run())


def test_by_herself_she_adds_one_job_at_most_and_only_if_it_makes_sense(db, recorder, tmp_path):
    async def run():
        async with setup(db, recorder, tmp_path) as (pretend, turn, d, ts):
            ended = {"id": 7, "state": "failed"}
            for allowed in ({}, {"may_go_on": False}):
                turn.reset(friday_seen=True, about=[{**ended, **allowed}])
                out, err = await call(ts, "ask_friday", {"job": "Again"})
                assert err and "Not handed over" in out and pretend.requests == []
            turn.reset(friday_seen=True, about=[{**ended, "may_go_on": True}])
            assert not (await call(ts, "ask_friday", {"job": "Again, with photos"}))[1]
            assert (await call(ts, "ask_friday", {"job": "And more"}))[1]
            assert [r["after"] for r in pretend.requests if r["do"] == "add_job"] == [7]
            turn.reset()
            assert not (await call(ts, "ask_friday", {"job": "And more"}))[1]   # the user asked for that one
    asyncio.run(run())
    go_on, only_tell = ({"id": 7, "state": "failed", "may_go_on": m} for m in (True, False))
    assert "hand it over once more" in report_prompt([go_on]) and "hand it over" not in report_prompt([only_tell])
    assert "hand it over" not in report_prompt([go_on, only_tell])


def test_what_she_hears_about_a_job_fits_the_place(tmp_path):
    d = Desk(str(tmp_path / "none.sock"))
    d.overview = {"telegram": "connected", "jobs": []}
    job = {"id": 5, "text": "Restart photos", "question": None, "answer": None, "state": "running",
           "so_far": ["22:22 You said yes: restart photos", "now: Friday is on it."]}
    assert d.describe(job)["so_far"][-1] == "now: Friday is on it." and "Friday is on it" in d.describe(job)["next"]
    assert "this chat" in d.describe(job, written=True)["next"]
    asks = {**job, "state": "waiting", "question": "restart photos"}
    assert "on their Telegram" in d.describe(asks)["next"] and "right here in the chat" in d.describe(asks, written=True)["next"]


# ---------- one Claude for both places ----------
def test_the_page_does_not_break_off_an_answer_for_telegram(db, recorder):
    brain, clients, turn = make_brain(db, recorder, [[delta("Let me look."), HANG, result()]], idle_timeout=0.6, turn_timeout=0.6)

    async def run():
        got = []

        async def telegram():
            async for ev in brain.ask("How is the server?", written=True):
                got.append((ev["type"], turn.written))

        await brain._connect(include_recent=False)
        writing = asyncio.create_task(telegram())
        await asyncio.sleep(0.1)
        number = turn.number
        await brain.interrupt()   # the user presses Talk on the page
        assert turn.number == number and not clients[0].interrupted
        brain.lock_timeout = 0.05   # too short for the page, if it weren't more patient now
        clients_before = len(clients)
        page = asyncio.create_task(anext(brain.ask("Hello")))
        await asyncio.sleep(0.2)
        assert not page.done() and len(clients) == clients_before
        page.cancel()
        await writing
        assert got[0] == ("text", True) and not brain._writing
        assert "; on Telegram" in clients[0].prompts[0] and clients[0].prompts[0].endswith("] How is the server?")
    make = brain._client_factory
    brain._client_factory = lambda options: make(options) if not clients else clients[0]
    asyncio.run(run())


def test_the_desk_remembers_what_was_sent_even_if_the_answer_is_lost(db, tmp_path, monkeypatch):
    async def run():
        async with world(db, tmp_path, text("OK.")) as (pretend, ctx):
            letter = pretend.write("Hi")
            real, tries = asyncio.sleep, []
            monkeypatch.setattr("desk.asyncio.sleep", lambda s: tries.append(s) or real(0))
            assert await ctx.desk.take([letter["id"]]) == [1]
            pretend.hang_up = 1
            await ctx.desk.say("k", "OK.", letters=[1])
            assert len([r for r in pretend.requests if r["do"] == "say"]) == 2 and len(pretend.said) == 1
            assert json.dumps(pretend.said[0]["letters"]) == "[1]"
    asyncio.run(run())
