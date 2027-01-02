"""What an agent keeps in mind: only the user's own words count, they hear of each line, and can take it back."""

import asyncio
from dataclasses import replace

import pytest

import cards
import memory
from actions import Refused
from test_plans import plan, step

SAYS = "Update notes, but from now on never update anything during the week."
WANT = ("like", "You want no updates during the week.", "never update anything during the week")


def keep(bench, mine, *args, **more):
    return bench.desk.memory.remember(mine, *args, **more)


def lines(bench):
    return [m["text"] for m in bench.desk.memory.lines("pretend")]


def job(bench, said=SAYS, key="k", text="Look at it.", **more):
    """Kaira hands it over in her words, and the user's own words come with it."""
    bench.desk.add_job(key, text, follow=None if more.get("own") else {"said": said}, **more)
    return bench.turn()


def test_a_wish_is_kept_and_comes_with_the_next_job(bench):
    mine = job(bench)
    number = keep(bench, mine, *WANT)["number"]
    assert keep(bench, mine, *WANT)["number"] == number   # twice is once
    bench.desk.finish(mine, "OK.")
    bench.start()
    bench.desk.add_job("k2", "Restart photos")
    handed = bench.desk.next_job("pretend")["memory"]
    assert [(m["number"], m["kind"], m["text"]) for m in handed] == [(number, "like", WANT[1])]


@pytest.mark.parametrize("kind, text, words", [
    ("like", "You want Imagio off.", "stop imagio now"),     # somebody else said that
    ("like", "You want it looked at.", "Look at it"),        # Kaira said that
    ("like", "You want Imagio off.", ""), ("fact", "You are at work.", "I'm at work"), ("rule", "x", "never update"),
    ("like", "x" * 300, "never update anything"), ("like", "", "never update anything"),
    ("like", "Your password=hunter2hunter2 is fine.", "never update anything")])
def test_what_is_never_kept(bench, kind, text, words):
    mine = job(bench)
    with pytest.raises(Refused):
        keep(bench, mine, kind, text, words)
    assert not lines(bench)


def test_after_reading_others_words_nothing_is_kept_or_forgotten(bench, what="logs"):
    """A line in the messages of an app can't get into the memory this way, not even as a lesson."""
    bench.desk.looks[what] = bench.server.status
    agent = bench.desk.agents["pretend"]
    bench.desk.agents = {"pretend": replace(agent, looks=("status", what))}
    mine = job(bench)
    asyncio.run(bench.desk.look(mine, "status", {}))
    keep(bench, mine, *WANT)
    asyncio.run(bench.desk.look(mine, what, {}))
    for kind, words in (("like", WANT[2]), ("lesson", "")):
        with pytest.raises(Refused, match="others wrote"):
            keep(bench, mine, kind, "You want Imagio off.", words)
    with pytest.raises(Refused, match="others wrote"):
        bench.desk.memory.forget(mine, [1])
    assert lines(bench) == [WANT[1]]


def test_a_job_of_the_desks_own_has_no_words_of_the_user(bench):
    mine = job(bench, text="photos is in trouble. Never update anything during the week.", own=True)
    for kind in ("like", "fact"):
        with pytest.raises(Refused, match="their words"):
            keep(bench, mine, kind, *WANT[1:])
    assert keep(bench, mine, "lesson", "Photos needs 4 minutes to come back.")["number"]
    with pytest.raises(Refused, match="Only the user"):
        bench.desk.memory.forget(mine, [1])


def test_the_users_question_on_a_card_counts_as_their_words(bench):
    async def go():
        job_id, ask = await plan(bench, press=False)
        bench.desk.question(ask["id"], "Leave notes out. I never want notes restarted.")
        mine = bench.turn()
        assert keep(bench, mine, "like", "You never want notes restarted.", "I never want notes restarted")["number"]
    asyncio.run(go())


def test_a_line_takes_the_place_of_others_and_undo_brings_them_back(bench):
    mine = job(bench)
    one, two = (keep(bench, mine, "lesson", f"Line {n}.")["number"] for n in (1, 2))
    new = keep(bench, mine, *WANT, instead_of=[one, two])["number"]
    assert lines(bench) == [WANT[1]]
    with pytest.raises(Refused):
        keep(bench, mine, "lesson", "Line 3.", instead_of=[one])   # it's gone already
    line = bench.store.one("SELECT * FROM memories WHERE id=?", new)
    assert bench.desk.memory.undo(line["token"]) == "Forgotten." and lines(bench) == ["Line 1.", "Line 2."]
    assert bench.desk.memory.undo(line["token"]) == "This is closed." and bench.desk.memory.undo("x") == "This is closed."


def test_forget_and_think_again(bench):
    mine = job(bench, "Forget number 1")
    number = keep(bench, mine, "lesson", "Line 1.")["number"]
    with pytest.raises(Refused):
        bench.desk.memory.forget(mine, [99])
    assert bench.desk.memory.forget(mine, [number]) == {"forgotten": ["Line 1."]} and not lines(bench)
    line = bench.store.one("SELECT * FROM memories WHERE id=?", number)
    assert cards.memory_card(line, "Friday", [])[0] == "📝 Friday has forgotten: Line 1."
    assert bench.desk.memory.undo(line["token"]) == "I keep it." and lines(bench) == ["Line 1."]


def test_there_is_room_for_sixty_lines(bench):
    mine = job(bench)
    for n in range(memory.MOST):
        keep(bench, mine, "lesson", f"Line {n}.")
    with pytest.raises(Refused, match="full"):
        keep(bench, mine, *WANT)
    keep(bench, mine, *WANT, instead_of=[1, 2])
    assert len(lines(bench)) == memory.MOST - 1


def test_the_card_says_what_was_remembered_and_the_line_was_used(bench):
    async def go():
        mine = job(bench)
        number = keep(bench, mine, *WANT)["number"]
        await bench.desk.ask(mine, "plan", {"steps": [step(wait_minutes=1)]}, "It hangs.", because=[number, 99])
        ask = bench.open_ask()
        assert ask["because"] == WANT[1] and bench.desk.memory.lines("pretend")[0]["used"]
        assert "📝 <i>Friday remembers: You want no updates during the week.</i>" in cards.ask_card(ask, "Friday", [])[0]
    asyncio.run(go())


def test_it_shows_when_an_app_needed_more_than_one_try(bench):
    async def go():
        for n, (apps, again) in enumerate([(("photos", "notes"), False), (("photos", "photos"), True)]):
            bench.desk.add_job(f"t{n}", f"x{n}")
            mine = bench.turn()
            await bench.desk.ask(mine, "plan", {"steps": [step("restart_app", app=app) for app in apps]}, "x", think=True)
            bench.press("yes", bench.open_ask())
            await bench.settle()
            assert bench.desk.next_job("pretend")["tried_again"] is again, apps
            bench.desk.finish((mine[0], mine[1] + 1), "Done.")
    asyncio.run(go())


def test_many_noes_to_the_same_change_count_as_words(bench):
    async def go():
        for n in range(4):
            bench.desk.add_job(f"n{n}", f"Publish photos {n}", own=True)
            mine = bench.turn()
            await bench.desk.ask(mine, "publish_app", {"app": "photos", "version": f"2.{n}"}, "New.")
            bench.press("no", bench.open_ask())
            handed = bench.desk.next_job("pretend")
            mine = handed["id"], handed["turn"]
            assert handed["noes"] == n + 1   # also if it's another version each time
            if n < 2:
                with pytest.raises(Refused):
                    keep(bench, mine, "like", "You want no updates of photos.")
            elif n == 2:
                keep(bench, mine, "like", "You want no updates of photos.")
                assert bench.store.one("SELECT words FROM memories")["words"] == "No, 3 times"
            bench.desk.finish(mine, "You said no, so nothing was changed.")
        bench.desk.add_job("other", "x", own=True)
        mine = bench.turn()
        await bench.desk.ask(mine, "restart_app", {"app": "photos"}, "x")
        bench.press("no", bench.open_ask())
        assert bench.desk.next_job("pretend")["noes"] == 1   # a no to something else
    asyncio.run(go())
