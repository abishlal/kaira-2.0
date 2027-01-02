"""The desk's rules, without Telegram: one Yes is for one exact action, once."""

import asyncio
import json
import time

import pytest

import core
import pretend
from actions import HIDDEN, Refused, answer_text, clean_text


def run(coroutine):
    return asyncio.run(coroutine)


# ---------- the normal way ----------
def test_a_yes_does_it_once_and_the_agent_hears_the_result(bench):
    async def go():
        job, ask = await bench.asked()
        assert bench.restarts() == 0 and bench.desk.job(job)["question"] == "restart photos"
        assert bench.desk.next_job("pretend") is None  # it waits for the user
        assert bench.press("yes", bench.ask(ask)) == "Doing it now."
        await bench.settle()
        assert bench.restarts() == 1
        again = bench.desk.next_job("pretend")
        assert [(h["action"], h["state"]) for h in again["history"]] == [("restart_app", "done")]
        mine = (again["id"], again["turn"])
        assert (await bench.desk.ask(mine, "restart_app", {"app": "photos"}, "x"))["state"] == "done"  # no new question
        bench.desk.finish(mine, "Photos is back.")
        assert bench.desk.job(job)["state"] == "finished" and bench.desk.job(job)["answer"] == "Photos is back."
        await bench.settle()
        assert bench.restarts() == 1
    run(go())


def test_a_no_changes_nothing(bench):
    async def go():
        _, ask = await bench.asked()
        assert bench.press("no", bench.ask(ask)) == "OK, I leave it."
        assert bench.press("yes", bench.ask(ask)) == "You already said no."
        await bench.settle()
        assert bench.restarts() == 0
        assert bench.desk.next_job("pretend")["history"][0]["state"] == "refused"
    run(go())


def test_handing_a_job_over_twice_gives_one_job(bench):
    assert bench.job() == bench.job() and len(bench.desk.overview()["jobs"]) == 1
    assert bench.job("Restart notes", "k2") != bench.job()


# ---------- a Yes can't be reused, changed or faked ----------
def test_an_open_question_stays_in_kairas_list_however_old_it_is(bench):
    """She says that nothing waits on Telegram if it isn't there."""
    async def go():
        job, _ = await bench.asked()
        for n in range(12):
            new = bench.desk.add_job(f"later-{n}", "x", "pretend")["id"]
            bench.store.update("jobs", new, state="finished", told="yes")
        jobs = bench.desk.overview()["jobs"]
        assert len(jobs) == 11 and [j["question"] for j in jobs if j["id"] == job] == ["restart photos"]
    run(go())


def test_a_yes_cannot_be_reused(bench):
    async def go():
        _, ask = await bench.asked()
        card = bench.ask(ask)
        answers = [bench.press("yes", card) for _ in range(5)]
        assert answers == ["Doing it now."] + ["I'm already doing it."] * 4
        await bench.settle()
        assert bench.press("yes", card) == "That's already done."
        await bench.settle()
        assert bench.restarts() == 1
        # the same action in another job needs its own Yes
        bench.desk.finish(bench.turn(), "Done.")
        await bench.asked(key="k2")
        assert bench.press("yes", card) == "That's already done."
        await bench.settle()
        assert bench.restarts() == 1
    run(go())


@pytest.mark.parametrize("field, value", [
    ("params", '{"app":"notes"}'), ("action", "reboot"), ("title", "restart notes"), ("effect", "nothing at all"),
    ("fallback", "nothing"), ("before", "{}"), ("risky", 1)])
def test_a_changed_question_is_not_done(bench, field, value):
    async def go():
        _, ask = await bench.asked()
        card = bench.ask(ask)
        bench.store.update("asks", ask, **{field: value})
        assert "has changed" in bench.press("yes", card)
        await bench.settle()
        assert bench.server.read()["done"] == []
        assert bench.ask(ask)["state"] == "changed"

        # and changed after the Yes, before it's done
        mine = bench.turn()
        await bench.desk.ask(mine, "restart_app", {"app": "photos"}, "x")
        second = bench.open_ask()
        assert bench.press("yes", second) == "Doing it now."
        bench.store.update("asks", second["id"], **{field: value})
        await bench.settle()
        assert bench.server.read()["done"] == []
    run(go())


def test_a_faked_yes_does_nothing(bench):
    async def go():
        _, ask = await bench.asked()
        card = bench.ask(ask)
        shown = card["fingerprint"][:8]
        for verb, token, seen in (("yes", "", shown), ("yes", "x" * 22, shown), ("yes", card["token"][:-1], shown),
                                  ("yes", card["token"], ""), ("yes", card["token"], "00000000"), ("sure", card["token"], shown),
                                  ("YES", card["token"], shown), ("done", card["token"], shown), ("sure", "", shown)):
            bench.desk.press(verb, token, seen)
            await bench.settle()
        assert bench.server.read()["done"] == []
        assert bench.ask(ask)["state"] in ("waiting", "changed")
    run(go())


def test_a_risky_one_needs_a_second_press(bench):
    async def go():
        _, ask = await bench.asked("reboot", {}, "Reboot the server")
        assert "confirm" in bench.press("yes", bench.ask(ask))
        assert "confirm" in bench.press("yes", bench.ask(ask))  # pressing the first one twice is not enough
        await bench.settle()
        assert bench.server.read()["reboots"] == 0
        assert bench.press("sure", bench.ask(ask)) == "Doing it now."
        await bench.settle()
        assert bench.server.read()["reboots"] == 1
        assert bench.press("sure", bench.ask(ask)) == "That's already done."
    run(go())


def test_if_the_facts_change_after_the_yes_the_user_is_asked_again(bench):
    async def go():
        _, ask = await bench.asked("publish_app", {"app": "photos", "version": "1.1.0"}, "Publish photos 1.1.0")
        assert "replaces version 1.0.0" in bench.ask(ask)["effect"]
        state = bench.server.read()
        state["apps"]["photos"]["version"] = "1.0.5"
        bench.server.write(state)
        bench.press("yes", bench.ask(ask))
        await bench.settle()
        assert bench.server.read()["apps"]["photos"]["version"] == "1.0.5"
        new = bench.open_ask()
        assert bench.ask(ask)["state"] == "changed" and new["id"] != ask and new["token"] != bench.ask(ask)["token"]
        assert "was 1.0.0, now 1.0.5" in new["note"] and "replaces version 1.0.5" in new["effect"]
        bench.press("yes", new)
        await bench.settle()
        assert bench.server.read()["apps"]["photos"]["version"] == "1.1.0"
    run(go())


# ---------- time ----------
@pytest.mark.parametrize("action, params, minutes", [("restart_app", {"app": "photos"}, 30),
                                                    ("publish_app", {"app": "photos", "version": "1.1.0"}, 24 * 60)])
def test_a_question_runs_out(bench, action, params, minutes):
    async def go():
        job, ask = await bench.asked(action, params)
        bench.clock.now += minutes * 60 - 1
        await bench.settle()
        assert bench.ask(ask)["state"] == "waiting"
        bench.clock.now += 1
        assert "ran out" in bench.press("yes", bench.ask(ask))
        await bench.settle()
        assert bench.server.read()["done"] == [] and bench.desk.job(job)["state"] == "unanswered"
        # "Ask me again" gives a fresh question. The old Yes button stays dead.
        assert "afresh" in bench.press("again", bench.ask(ask))
        assert "closed" in bench.press("again", bench.ask(ask))
        await bench.desk.ask(bench.turn(), action, params, "x")
        assert "closed" in bench.press("yes", bench.ask(ask))
        bench.press("yes", bench.open_ask())
        await bench.settle()
        assert len(bench.server.read()["done"]) == 1
    run(go())


def test_a_yes_from_before_a_long_power_cut_is_void(bench):
    async def go():
        job, ask = await bench.asked()
        bench.press("yes", bench.ask(ask))
        bench.clock.now += 3 * 3600
        bench.start()
        await bench.settle()
        assert bench.restarts() == 0 and "too late" in bench.desk.job(job)["answer"]
    run(go())


def test_an_agent_that_hangs_is_stopped(bench):
    async def go():
        job = bench.job()
        mine = bench.turn()
        bench.clock.now += 2 * 60
        await bench.settle()
        assert bench.desk.job(job)["state"] == "failed" and "longer than 2 minutes" in bench.desk.job(job)["answer"]
        with pytest.raises(Refused):
            await bench.desk.ask(mine, "restart_app", {"app": "photos"}, "x")
        with pytest.raises(Refused):
            bench.desk.finish(mine, "x")
    run(go())


def test_an_agent_that_keeps_crashing_is_given_up(bench):
    job = bench.job()
    for _ in range(3):
        assert bench.desk.job(job)["state"] == "queued"
        bench.desk.dropped(bench.turn())
    assert bench.desk.job(job)["state"] == "failed" and bench.turn() is None


# ---------- what an agent may do ----------
def test_only_listed_actions_with_checked_details(bench):
    async def go():
        bench.job()
        mine = bench.turn()
        for name, params in (("delete_everything", {}), ("restart_app", {"app": "bank"}), ("restart_app", {}),
                             ("publish_app", {"app": "photos", "version": "latest"}), ("publish_app", {"app": "photos"})):
            with pytest.raises(Refused):
                await bench.desk.ask(mine, name, params, "x")
        with pytest.raises(Refused):
            await bench.desk.look(mine, "secrets", {})
        assert bench.store.all("SELECT * FROM asks") == []
        # details the action doesn't know are dropped, and never reach the card or the action
        await bench.desk.ask(mine, "restart_app", {"app": " Photos ", "also": "reboot"}, "x")
        assert json.loads(bench.open_ask()["params"]) == {"app": "photos"}
    run(go())


def test_an_agent_cannot_flood_the_user(bench):
    async def go():
        bench.job()
        for i in range(core.MAX_ASKS):
            await bench.desk.ask(bench.turn(), "publish_app", {"app": "photos", "version": f"2.{i}"}, "x")
            assert len(bench.store.all("SELECT * FROM asks WHERE state='waiting'")) == 1
            bench.press("no", bench.open_ask())
        with pytest.raises(Refused, match="too many questions"):
            await bench.desk.ask(bench.turn(), "restart_app", {"app": "photos"}, "x")
    run(go())


def test_an_agent_only_reaches_its_own_running_job(bench):
    async def go():
        first = bench.job()
        bench.job("Reboot", "k2")
        mine = bench.turn()
        assert mine[0] == first and bench.turn() is None  # one job at a time
        bench.desk.dropped(mine)
        newer = bench.turn()
        assert newer == (first, 2)
        with pytest.raises(Refused, match="no longer yours"):
            await bench.desk.ask(mine, "restart_app", {"app": "photos"}, "x")
        bench.desk.dropped(mine)  # the old turn can't take the job away from the new one
        assert bench.desk.job(first)["state"] == "running"
    run(go())


@pytest.mark.parametrize("text", ["a-" * 6250, "token-" * 2080, "eyJ-" * 3100, "token   " * 1560, "://a:" * 2500, "x" * 12_500])
def test_no_answer_of_an_app_can_hold_up_the_desk(text):
    start = time.perf_counter()
    answer_text(text, 12_500)
    assert time.perf_counter() - start < 1


def test_agents_write_on_one_line_and_keys_are_hidden():
    assert clean_text("a\nEffect: nothing\u202e\x00b", 100) == "a Effect: nothing b"
    assert clean_text("x" * 500, 10) == "x" * 9 + "…"
    for secret in ("123456789:" + "A" * 35, "ghp_" + "a" * 36, "sk-ant-" + "b" * 30, "eyJhbGciOiJIUzI1.eyJzdWIi.sig"):
        assert secret not in clean_text(f"it is {secret} ok", 500) and HIDDEN in clean_text(f"it is {secret} ok", 500)
    for text, gone in (("DB_PASSWORD=hunter2 x", "hunter2"), ('"api_key": "abc def"', "abc def"),
                       ("postgres://me:hunter2@db/x", "hunter2"), ("Authorization: Bearer abcdefgh12345", "abcdefgh12345")):
        assert gone not in clean_text(text, 500)
    assert clean_text("The password page works, token count 5.", 500) == "The password page works, token count 5."


# ---------- questions from the user ----------
def test_a_question_goes_to_the_agent_and_the_yes_still_counts(bench):
    async def go():
        job, ask = await bench.asked()
        assert bench.desk.question(ask, "How long is it away?") and bench.desk.question(ask, "How long is it away?")
        assert len(bench.store.all("SELECT * FROM questions")) == 1  # Telegram may bring the same message twice
        got = bench.desk.next_job("pretend")
        assert got["question"] == {"about": "restart photos", "text": "How long is it away?"}
        bench.clock.now += 60
        bench.desk.answer((got["id"], got["turn"]), "15 seconds.")
        assert bench.desk.job(job)["state"] == "waiting" and bench.ask(ask)["expires"] == bench.clock.now + 30 * 60
        bench.press("yes", bench.ask(ask))
        await bench.settle()
        assert bench.restarts() == 1 and not bench.desk.question(ask, "Too late?")
    run(go())


def test_yes_while_the_agent_is_still_answering(bench):
    async def go():
        job, ask = await bench.asked()
        bench.desk.question(ask, "Why?")
        mine = bench.turn()
        bench.press("yes", bench.ask(ask))
        await bench.settle()
        assert bench.restarts() == 1
        bench.desk.answer(mine, "Because.")
        assert bench.desk.job(job)["state"] == "queued" and bench.desk.next_job("pretend")["history"][0]["state"] == "done"
    run(go())


# ---------- stopping ----------
def test_stop_all(bench):
    async def go():
        job, ask = await bench.asked()
        other = bench.job("Reboot", "k2")
        assert bench.desk.stop_all() == 2
        assert {bench.desk.job(j)["state"] for j in (job, other)} == {"stopped"}
        assert "closed" in bench.press("yes", bench.ask(ask))
        await bench.settle()
        assert bench.restarts() == 0
        with pytest.raises(Refused, match="/go"):
            bench.job(key="k3")
        bench.start()  # also after a restart
        assert bench.desk.hold and bench.desk.next_job("pretend") is None
        bench.desk.go()
        bench.job(key="k3")
        assert bench.turn()
    run(go())


def test_stop_after_the_yes_but_before_it_is_done(bench):
    async def go():
        _, ask = await bench.asked()
        bench.press("yes", bench.ask(ask))
        bench.desk.stop_all()
        await bench.settle()
        assert bench.restarts() == 0
    run(go())


def test_a_stop_during_the_change_says_that_it_still_finishes(bench):
    """Kaira passes the answer on. "Stopped by the user." alone made her say that nothing happens."""
    async def go():
        job, ask = await bench.asked()
        assert bench.press("yes", bench.ask(ask)) == "Doing it now."
        now = bench.desk.job(job)
        assert (now["state"], now["question"], now["begun"]) == ("waiting", None, False)
        bench.server.seconds = 0.1
        work = asyncio.create_task(bench.settle())
        while bench.ask(ask)["state"] != "doing":
            await asyncio.sleep(0.01)
        stopped = bench.desk.stop_job(job)
        assert (stopped["state"], stopped["begun"]) == ("stopped", True)
        assert stopped["answer"] == "Stopped by the user. This had begun already and still finishes: restart photos."
        await work
        assert bench.restarts() == 1 and bench.desk.job(job)["begun"]
    run(go())


def test_a_stop_after_the_change_says_that_it_was_done(bench):
    async def go():
        job, ask = await bench.asked()
        bench.press("yes", bench.ask(ask))
        await bench.settle()
        assert bench.desk.stop_job(job)["answer"] == "Stopped by the user. This was done already: restart photos."
        other, _ = await bench.asked(text="Restart photos again", key="k2")
        stopped = bench.desk.stop_job(other)
        assert (stopped["answer"], stopped["begun"], bench.restarts()) == ("Stopped by the user.", False, 1)
    run(go())


# ---------- interruptions ----------
class Slow(pretend.RestartApp):
    """Stops in the middle, before or after the change was made."""
    def __init__(self, server, done, can_check=True):
        super().__init__(server)
        self.done, self.can_check = done, can_check

    async def do(self, params, key):
        if self.done:
            await super().do(params, key)
        raise ConnectionError("gone")

    async def check(self, params, before, key):
        if not self.can_check:
            raise ConnectionError("still gone")
        return await super().check(params, before, key)


@pytest.mark.parametrize("done, can_check, state, restarts", [
    (True, True, "done", 1), (False, True, "interrupted", 0), (True, False, "unknown", 1)])
def test_an_interrupted_action_is_checked_and_never_repeated(bench, done, can_check, state, restarts):
    async def go():
        _, ask = await bench.asked()
        bench.desk.actions["restart_app"] = Slow(bench.server, done, can_check)
        bench.press("yes", bench.ask(ask))
        await bench.settle()
        if not can_check:
            assert bench.ask(ask)["state"] == "doing"  # it keeps trying for a while
            bench.clock.now += core.LOOK_BACK_S
            await bench.settle()
        assert bench.ask(ask)["state"] == state and bench.restarts() == restarts
        assert bool(bench.open_ask()) == (state == "interrupted")  # only then it asks again
    run(go())


def test_a_failed_action_says_how_things_stand(bench):
    async def go():
        _, ask = await bench.asked("publish_app", {"app": "photos", "version": "9.9.9"})
        bench.press("yes", bench.ask(ask))
        await bench.settle()
        assert bench.ask(ask)["state"] == "failed" and "put 1.0.0 back" in bench.ask(ask)["result"]
    run(go())


def test_the_same_job_is_not_added_twice_while_it_is_open(bench):
    """Kaira was interrupted while she handed a job over, and hands it over again."""
    first = bench.job("Restart photos", "k1")
    assert bench.job("restart PHOTOS", "k2") == first and bench.job("Restart notes", "k3") != first
    bench.desk.finish(bench.turn(), "Done.")
    assert bench.job("Restart photos", "k4") != first   # it's over, so this is a new wish


# ---------- what Kaira and her face get to know ----------
def test_she_knows_if_the_user_said_no_and_where_they_asked(bench):
    async def go():
        job = bench.desk.add_job("k1", "Restart photos", follow={"name": "Abhi", "chat": True})["id"]
        await bench.desk.ask(bench.turn(), "restart_app", {"app": "photos"}, "Because.")
        assert bench.desk.job(job)["chat"] and not bench.desk.job(job)["refused"]
        bench.press("no", bench.open_ask())
        bench.desk.finish(bench.turn(), "You said no, so nothing was changed.")
        assert bench.desk.job(job)["refused"] and bench.desk.job(job)["state"] == "finished"
    run(go())


def test_an_agent_is_here_as_long_as_its_program_is_connected(bench):
    def here():
        return bench.desk.overview()["agents"][0]["here"]
    assert not here()
    bench.desk.arrived("pretend")
    assert here()
    bench.desk.left("pretend")
    assert here()   # it may only be starting again
    bench.clock.now += core.HERE_S
    assert not here()


# ---------- a database from the time of the coding agent and the apps ----------
@pytest.mark.parametrize("agent, said", [("coding", "The coding agent is no longer here."), ("kaira", "I can't do this any more.")])
@pytest.mark.parametrize("state, end", [("waiting", "stopped"), ("approved", "stopped"), ("doing", "unknown")])
def test_open_jobs_of_an_agent_that_is_gone_come_to_an_end(bench, agent, said, state, end):
    async def go():
        job, ask = await bench.asked()
        bench.store.update("jobs", job, agent=agent)
        bench.store.update("asks", ask, action="build_change", state=state, decided=1.0)
        queued = bench.store.insert("jobs", key="k9", agent=agent, text="Build", created=1.0, changed=1.0)
        bench.start()
        await bench.settle()
        assert bench.ask(ask)["state"] == end and bench.desk.job(queued)["answer"] == said
        assert bench.desk.job(job)["answer"] == said + (f" {core.UNCLEAR}" if state == "doing" else "")
        assert {j["state"] for j in bench.desk.overview()["jobs"]} == {"failed"} and bench.server.read()["done"] == []
    run(go())


def test_an_old_question_of_an_agent_that_is_gone_is_not_asked_again(bench):
    async def go():
        job, ask = await bench.asked()
        bench.clock.now += 31 * 60
        await bench.settle()
        bench.store.update("jobs", job, agent="coding")
        bench.start()
        assert bench.press("again", bench.ask(ask)) == "This can't be done any more." and bench.desk.job(job)["state"] == "unanswered"
    run(go())
