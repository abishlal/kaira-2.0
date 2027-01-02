"""The Telegram side, against a pretend Telegram with a real connection."""

import asyncio
import json
from contextlib import asynccontextmanager

import pytest

import bot
import connect
from pretend_telegram import OWNER, TOKEN, Telegram

STRANGER = 666


def run(coroutine):
    return asyncio.run(coroutine)


@asynccontextmanager
async def chat(bench, monkeypatch, login=True):
    telegram = Telegram()
    monkeypatch.setenv("TELEGRAM_API", await telegram.start())
    file = bench.folder / "telegram.json"
    if login:
        file.write_text(json.dumps({"token": TOKEN, "owner": OWNER}))
    tasks = [asyncio.create_task(bot.TelegramDesk(bench.desk, file).run()), asyncio.create_task(bench.desk.run())]
    try:
        yield telegram
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await telegram.stop()


async def handled(telegram):
    """Until the desk has dealt with everything that was sent to it."""
    await telegram.until(lambda: not telegram.updates, "the desk to catch up")


def test_the_card_and_a_yes(bench, monkeypatch):
    async def go():
        async with chat(bench, monkeypatch) as t:
            await bench.asked()
            card = await t.until_text("restart photos")
            assert card.splitlines()[0] == "The pretend agent wants to restart photos"
            for line in ("Effect: it is away for about 15 seconds", "If it goes wrong: I tell you at once",
                         "The pretend agent says why: Because.", "Open until"):
                assert line in card
            assert set(t.buttons()) == {"Yes", "No", "Change it or ask"}
            old = t.buttons()["Yes"]
            await t.press("Yes")
            await t.until_text("✅ photos was restarted")
            assert t.buttons() == {} and t.sent == 1
            for _ in range(3):
                t.press_data(*old)  # a phone that still shows the old card
            await handled(t)
            assert bench.restarts() == 1 and t.answers == ["Doing it now."] + ["That's already done."] * 3
    run(go())


def test_what_an_agent_keeps_in_mind_can_be_taken_back(bench, monkeypatch):
    async def go():
        async with chat(bench, monkeypatch) as t:
            bench.desk.add_job("k", "x", follow={"said": "I never want notes"})
            mine, keep = bench.turn(), bench.desk.memory.remember
            keep(mine, "lesson", "Photos <b>needs</b> 4 minutes.")
            await t.until_text("📝 The pretend agent has learned: Photos <b>needs</b> 4 minutes.")
            keep(mine, "like", "You never want notes.", "I never want notes", instead_of=[1])
            card = await t.until_text("keeps in mind: You never want notes.")
            await t.until_text("There's a newer line")   # and its button is gone
            assert "Instead of: Photos" in card and set(t.buttons()) == {"Undo"}
            undo = t.buttons()["Undo"]
            await t.press("Undo")
            await t.until_text("I've forgotten that.")
            await t.until(lambda: t.buttons() and t.buttons()["Undo"] != undo)   # the older line has its button again
            assert [m["id"] for m in bench.desk.memory.lines("pretend")] == [1]
            t.press_data(*undo)
            await handled(t)
            assert t.answers == ["Forgotten.", "This is closed."]
            bench.desk.memory.forget(mine, [1])
            await t.until_text("has forgotten: Photos")
            await t.press("Undo")
            await t.until_text("has learned: Photos")
    run(go())


def test_nobody_else_can_answer(bench, monkeypatch):
    async def go():
        async with chat(bench, monkeypatch) as t:
            _, ask = await bench.asked()
            await t.until_text("restart photos")
            yes = t.buttons()["Yes"]
            group = {"id": -100, "type": "group", "title": "x"}
            t.press_data(*yes, sender=STRANGER)
            t.press_data(*yes, sender=STRANGER, chat={"id": OWNER, "type": "private"})
            t.press_data(*yes, sender=OWNER, chat=group)
            for text in ("/stop", "/start", "/jobs", "yes"):
                t.write(text, sender=STRANGER)
            t.write("/stop", chat=group)
            await handled(t)
            assert bench.ask(ask)["state"] == "waiting" and not bench.desk.hold and bench.restarts() == 0
            assert t.answers == [] and t.sent == 1 and bench.desk.letters() == []  # and they get no answer at all
            t.write("yes", reply_to=yes[1])  # only a button counts, also from the user
            await t.until_text("The question stays open")
            assert bench.restarts() == 0
    run(go())


def test_a_changed_button_does_nothing(bench, monkeypatch):
    async def go():
        async with chat(bench, monkeypatch) as t:
            await bench.asked()
            await t.until_text("restart photos")
            data, message = t.buttons()["Yes"]
            verb, token, shown = data.split(":")
            for fake in ("", ":", "yes", f"yes:{token}", f"yes:{token[::-1]}:{shown}", f"sure:{token}:{shown}",
                         f"yes:{token}:{shown}:x"[:10], "x" * 64):
                t.press_data(fake, message)
            await handled(t)
            await bench.settle()
            assert bench.server.read()["done"] == []
    run(go())


def test_a_risky_one_and_a_question(bench, monkeypatch):
    async def go():
        async with chat(bench, monkeypatch) as t:
            await bench.asked("reboot", {}, "Reboot")
            await t.press("Change it or ask")
            await t.until_text("What should be different, or what do you want to know?")
            t.write("Is <b>anyone</b> using it?")
            await t.until_text("I'll look into it")
            got = await t.until(lambda: bench.desk.next_job("pretend"), "the agent's turn")
            assert got["question"]["text"] == "Is <b>anyone</b> using it?"
            await t.until_text("I am looking into it")
            bench.desk.answer((got["id"], got["turn"]), "No, nobody & nothing.")
            card = await t.until_text("The pretend agent: No, nobody & nothing.")
            assert "You asked: Is <b>anyone</b> using it?" in card  # shown as it was written
            assert "Answered below" in t.texts()[0]
            await t.press("Yes")
            await t.until_text("Really do it?")
            assert set(t.buttons()) == {"Yes, really do it", "No"} and bench.server.read()["reboots"] == 0
            await t.press("Yes, really do it")
            await t.until_text("✅ The server was rebooted")
            assert bench.server.read()["reboots"] == 1
    run(go())


def test_running_out_and_asking_again(bench, monkeypatch):
    async def go():
        async with chat(bench, monkeypatch) as t:
            job, _ = await bench.asked()
            await t.until_text("restart photos")
            old = t.buttons()["Yes"]
            bench.clock.now += 31 * 60
            await t.until_text("This ran out")
            t.press_data(*old)
            await t.press("Ask me again")
            await t.until(lambda: bench.desk.job(job)["state"] == "queued", "the job to be back")
            await bench.desk.ask(bench.turn(), "restart_app", {"app": "photos"}, "x")
            await t.press("Yes")
            await t.until_text("✅ photos was restarted")
            assert bench.restarts() == 1
    run(go())


def test_commands(bench, monkeypatch):
    async def go():
        async with chat(bench, monkeypatch) as t:
            await bench.asked()
            t.write("/jobs")
            await t.until_text("waiting for your answer")
            t.write("/stop")
            await t.until_text("🛑 Stopped. 1 open job was ended")
            await t.until_text("🛑 Stopped. Nothing was changed.")
            assert t.buttons() == {} and bench.desk.hold
            t.write("/go")
            await t.until_text("can work again")
            assert not bench.desk.hold
            t.write("/start")
            await t.until_text("Just write to me here")
            t.write("restart photos")
            await t.until(lambda: [x["text"] for x in bench.desk.letters()] == ["restart photos"], "the letter to Kaira")
    run(go())


def test_telegram_is_down_for_a_while(bench, monkeypatch):
    async def go():
        async with chat(bench, monkeypatch) as t:
            t.down = True
            _, ask = await bench.asked()
            await asyncio.sleep(1.5)
            assert bench.restarts() == 0 and bench.ask(ask)["state"] == "waiting"
            await t.until(lambda: bench.store.get("telegram") == "can't be reached", "the state")
            t.down = False
            await t.press("Yes")
            t.down = True
            await asyncio.sleep(0.3)
            t.down = False
            await t.until_text("✅ photos was restarted", 40)
            assert bench.restarts() == 1
    run(go())


def test_the_end_of_a_job_is_told_once(bench, monkeypatch):
    async def go():
        async with chat(bench, monkeypatch) as t:
            spoken, silent = bench.job(), bench.job("Look at notes", "k2")
            bench.desk.finish(bench.turn(), "All good.")
            bench.desk.told(spoken, "voice")
            bench.desk.finish(bench.turn(), "Notes is <stopped>.")
            await asyncio.sleep(0.3)
            assert t.sent == 0  # Kaira gets a minute to say it
            bench.clock.now += bot.TELL_AFTER_S
            await t.until_text("Notes is <stopped>.")
            await asyncio.sleep(1.2)
            assert t.sent == 1 and bench.desk.job(silent)["told"]
    run(go())


def test_only_urgent_questions_make_a_sound_at_night(bench, monkeypatch):
    class Night(bot.dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 29, hour)

    monkeypatch.setattr(bot.dt, "datetime", Night)
    hour = 3

    async def go():
        nonlocal hour
        async with chat(bench, monkeypatch) as t:
            await bench.asked(urgent=True)  # this agent may not wake the user
            await t.until(lambda: t.sent == 1 and bench.open_ask()["message"])
            assert t.silent == [True]
            bench.store.update("asks", bench.open_ask()["id"], urgent=1, message=None)
            await t.until(lambda: t.sent == 2 and bench.open_ask()["message"])
            hour = 9
            bench.store.update("asks", bench.open_ask()["id"], urgent=0, message=None)
            await t.until(lambda: t.sent == 3 and bench.open_ask()["message"])
            assert t.silent == [True, False, False]
    run(go())


@pytest.mark.parametrize("hour, silent", [(5, True), (8, False)])
def test_news_makes_no_sound_at_night(bench, monkeypatch, hour, silent):
    class Now(bot.dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 29, hour)
    monkeypatch.setattr(bot.dt, "datetime", Now)

    async def go():
        async with chat(bench, monkeypatch) as t:
            bench.store.notice("⚠️ Friday: photos isn't running any more.")
            bench.desk.signal.fire()
            await t.until(lambda: t.sent == 1)
            assert t.silent == [silent]
    run(go())


def test_everything_can_be_read_whole_before_the_yes(bench, monkeypatch):
    """What fits is on the card, uncut. What doesn't fit comes first, in messages of its own, and only then the buttons."""
    words, reason = " ".join(f"word{i}" for i in range(700)), " ".join(f"because{i}" for i in range(150))
    async def go():
        async with chat(bench, monkeypatch) as t:
            job = bench.job("x")
            await bench.desk.ask(bench.turn(), "restart_app", {"app": "photos"}, reason)
            await t.until(lambda: "Yes" in t.buttons(), "the card")
            assert len(t.texts()) == 1 and reason in t.texts()[0] and "…" not in t.texts()[0]   # it fits

            bench.store.update("asks", bench.open_ask()["id"], details="plan " * 480)   # now there's no room for the reason
            bench.desk.question(bench.open_ask()["id"], "How exactly?")
            bench.desk.answer(bench.turn(), words)
            await t.until(lambda: "in a message above" in t.texts()[-1] and "Yes" in t.buttons(), "the new card")
            card, before = t.texts()[-1], t.texts()[1:-1]
            assert card.count("plan ") >= 479 and "see the message above" in card and "…" not in card
            assert reason in before[0] and "How exactly?" in before[1]
            assert " ".join(before[1:]).partition("”:")[2].split() == words.split() and "…" not in "".join(before)

            await t.press("No")
            bench.desk.finish(await t.until(bench.turn), words + " end")
            bench.clock.now += bot.TELL_AFTER_S
            await t.until(lambda: t.texts()[-1].endswith(" end"), "the end")
            assert "word0 word1" in t.texts()[-2] and len(t.texts()) == len(before) + 4   # nothing came twice
            assert bench.desk.job(job)["state"] == "finished"
    run(go())


def test_a_card_never_points_to_a_message_that_was_not_sent(bench, monkeypatch):
    """The agent can answer in the moment between sending a card and hearing from Telegram that it's there."""
    async def go():
        async with chat(bench, monkeypatch) as t:
            bench.job("x")
            await bench.desk.ask(bench.turn(), "restart_app", {"app": "photos"}, "because " * 100)
            card = await t.until(lambda: bench.open_ask()["message"], "the card")
            bench.desk.question(bench.open_ask()["id"], "How exactly?")
            bench.desk.answer(bench.turn(), "like this " * 400)
            bench.store.update("asks", bench.open_ask()["id"], old_message=None, message=card)   # as if it had just come back
            await t.until(lambda: "in a message above" in t.texts()[-1] and "Yes" in t.buttons(), "the new card")
            assert len(t.texts()) >= 3 and "like this like this" in t.texts()[-2]
    run(go())


def test_long_texts_still_fit(bench, monkeypatch):
    async def go():
        async with chat(bench, monkeypatch) as t:
            mine = None
            job = bench.job("<&>" * 900)
            mine = bench.turn()
            await bench.desk.ask(mine, "restart_app", {"app": "photos"}, "<&>" * 900)
            for i in range(3):
                bench.desk.question(bench.open_ask()["id"], f"{i}" + "<&>" * 900)
                bench.desk.answer(bench.turn(), f"{i}" + "<&>" * 900)
            await t.until(lambda: "Yes" in t.buttons() and "in a message above" in t.texts()[-1], "the card")
            for i in range(3):
                assert any(x.endswith(f"”:\n{i}" + "<&>" * 900) for x in t.texts())
            await t.press("No")
            bench.desk.finish(await t.until(bench.turn), "<&>" * 1500)
            bench.clock.now += bot.TELL_AFTER_S
            await t.until(lambda: bench.desk.job(job)["told"], "the end")
    run(go())


# ---------- connecting the bot ----------
def test_connect(bench, monkeypatch):
    async def go():
        telegram, said = Telegram(), []
        monkeypatch.setenv("TELEGRAM_API", await telegram.start())
        monkeypatch.setattr(connect, "FILE", file := bench.folder / "login" / "telegram.json")
        file.parent.mkdir()
        say = lambda text: said.append(text)  # noqa: E731

        assert not await connect.connect(lambda _: "nonsense", say) and "doesn't look like" in said[-1]
        assert not await connect.connect(lambda _: "42:" + "y" * 35, say) and "doesn't know this key" in said[-1]
        assert not file.exists()

        telegram.write("I was here first", sender=STRANGER)
        work = asyncio.create_task(connect.connect(lambda _: f" {TOKEN}\n", say, 20))
        shown = await telegram.until(lambda: next((s for s in said if "send it this number" in s), None))
        code = shown.split()[-1]
        assert "@kaira_test_bot" in shown and len(code) == 6
        telegram.write("/start", sender=STRANGER)
        telegram.write("000000", sender=STRANGER)
        telegram.write(code, chat={"id": -5, "type": "group", "title": "x"})
        telegram.write("/start")
        telegram.write(code)
        assert await work
        assert json.loads(file.read_text()) == {"token": TOKEN, "owner": OWNER}
        assert file.stat().st_mode & 0o777 == 0o600
        assert TOKEN not in "".join(said) and "Connected" in telegram.texts()[-1]
        assert await connect.connect(lambda _: TOKEN, say) and "already connected" in said[-1]
        await telegram.stop()
    run(go())


def test_connect_gives_up_after_wrong_numbers(bench, monkeypatch):
    async def go():
        telegram, said = Telegram(), []
        monkeypatch.setenv("TELEGRAM_API", await telegram.start())
        monkeypatch.setattr(connect, "FILE", bench.folder / "none.json")
        work = asyncio.create_task(connect.connect(lambda _: TOKEN, said.append, 20))
        await telegram.until(lambda: any("send it this number" in s for s in said))
        for i in range(5):
            telegram.write(f"guess {i}", sender=STRANGER)
        assert not await work and not (bench.folder / "none.json").exists()
        await telegram.stop()
    run(go())


def test_a_new_login_is_picked_up_without_a_restart(bench, monkeypatch):
    async def go():
        async with chat(bench, monkeypatch, login=False) as t:
            await bench.asked()
            await t.until(lambda: bench.store.get("telegram") == "not connected")
            (bench.folder / "telegram.json").write_text(json.dumps({"token": TOKEN, "owner": OWNER}))
            await t.press("Yes")
            await t.until_text("✅ photos was restarted")
            assert bench.store.get("telegram") == "connected"
    run(go())


def test_a_wrong_key_is_shown_as_such(bench, monkeypatch):
    async def go():
        async with chat(bench, monkeypatch, login=False) as t:
            (bench.folder / "telegram.json").write_text(json.dumps({"token": "42:" + "z" * 35, "owner": OWNER}))
            await t.until(lambda: bench.store.get("telegram") == "the bot's key was refused")
    run(go())


@pytest.mark.parametrize("by_voice", [False, True])
def test_who_decided_on_telegram_hears_the_end_there(bench, monkeypatch, by_voice):
    """Also if Kaira's page is open and she says it there. What the card says already doesn't come twice."""
    async def go():
        async with chat(bench, monkeypatch) as t:
            job, _ = await bench.asked()
            await t.until_text("restart photos")
            await t.press("Yes")
            await t.until_text("photos was restarted")
            result = bench.store.one("SELECT result FROM asks")["result"]
            bench.desk.finish(await t.until(bench.turn), result)
            if by_voice:
                bench.desk.told(job, "voice")
            bench.clock.now += bot.TELL_AFTER_S
            await asyncio.sleep(1.2)
            assert t.sent == 1   # only the card

            job, _ = await bench.asked(key="k2", text="Look after photos", params={"app": "notes"})
            await t.until_text("restart notes")
            await t.press("Yes")
            await t.until_text("notes was restarted")
            bench.desk.finish(await t.until(bench.turn), "Photos and notes are fine again.")
            if by_voice:
                bench.desk.told(job, "voice")
            await t.until_text("Photos and notes are fine again.")
            bench.clock.now += bot.TELL_AFTER_S
            await asyncio.sleep(1.2)
            assert t.sent == 3
    run(go())
