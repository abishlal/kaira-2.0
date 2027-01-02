"""Plans: several changes behind one Yes. What the user reads, that exactly this happens in this order, and where it stops."""

import asyncio
import json
import time
from datetime import datetime

import pytest

import cards
import core
from actions import Refused
from test_acting import world  # noqa: F401


def step(action="restart_app", app="photos", **more):
    details = {"app": app, **({"version": more.pop("version")} if "version" in more else {})}
    return {"action": action, "details": details, **more}


THREE = [step(), step("publish_app", "notes", version="3.1"), step(app="notes")]


def later(at):
    return [{**THREE[0], "at": at}, *THREE[1:]]


async def plan(bench, steps=None, press=True, why="They hang.", **more):
    job = bench.job(f"Do it. {why}", why)
    answer = await bench.desk.ask(bench.turn(), "plan", {"steps": steps or THREE}, why, **more)
    assert answer["state"] == "waiting"
    ask = bench.open_ask()
    if press:
        assert bench.press("yes", ask) in ("Doing it now.", "I'll do it then.")
    return job, ask


def states(bench, ask):
    return [s["state"] for s in bench.desk.plans.steps(ask["id"])]


def test_one_yes_does_all_steps_in_their_order(bench):
    async def go():
        job, ask = await plan(bench, press=False)
        assert ask["title"] == "restart photos, then publish notes 3.1, then restart notes" and not ask["risky"]
        assert ask["details"].splitlines()[1] == "2. Publish notes 3.1. It replaces version 2.3.0. If it goes wrong: I put 2.3.0 back by myself."
        await bench.settle()
        assert bench.server.read()["done"] == []   # nothing before the Yes
        bench.press("yes", ask)
        await bench.settle()
        assert bench.server.read()["done"] == [f"ask-{ask['id']}-{n}" for n in (1, 2, 3)]
        again = bench.desk.next_job("pretend")
        assert again["id"] == job and again["history"][0]["state"] == "done" and "notes 3.1 is running." in again["history"][0]["result"]
        assert again["history"][0]["steps"][2] == "3. restart notes: done. notes was restarted and is running."
    asyncio.run(go())


def test_a_step_that_fails_ends_the_plan_and_the_agent_can_ask_for_more(bench):
    async def go():
        job, ask = await plan(bench, [step(), step("publish_app", "notes", version="9.9.9"), step(app="notes")])
        await bench.settle()
        assert states(bench, ask) == ["done", "failed", "stopped"] and bench.restarts("notes") == 0
        last = bench.desk.next_job("pretend")["history"][-1]
        assert last["state"] == "failed" and last["result"].endswith("Step 3 was not begun.") and "didn't start" in last["result"]
        mine = (job, bench.store.one("SELECT turn FROM jobs WHERE id=?", job)["turn"])
        assert (await bench.desk.ask(mine, "restart_app", {"app": "notes"}, "It may help."))["state"] == "waiting"
        bench.press("yes", bench.open_ask())
        await bench.settle()
        assert bench.restarts("notes") == 1
    asyncio.run(go())


def test_what_changes_before_a_steps_turn_stops_it(bench):
    async def go():
        _, ask = await plan(bench, [step(), step("publish_app", "notes", version="3.1", wait_minutes=5)])
        await bench.settle()
        assert states(bench, ask) == ["done", "todo"]   # it waits
        state = bench.server.read()
        state["apps"]["notes"]["version"] = "2.9"   # somebody else was there
        bench.server.write(state)
        bench.clock.now += 301
        await bench.settle()
        assert states(bench, ask) == ["done", "failed"] and bench.server.app("notes")["version"] == "2.9"
        assert "was 2.3.0, now 2.9" in bench.ask(ask["id"])["result"]
    asyncio.run(go())


def test_something_changed_between_the_question_and_the_yes(bench):
    async def go():
        _, ask = await plan(bench, press=False)
        state = bench.server.read()
        state["apps"]["notes"]["version"] = "2.9"
        bench.server.write(state)
        bench.press("yes", ask)
        await bench.settle()
        new = bench.open_ask()
        assert bench.server.read()["done"] == [] and new["id"] != ask["id"]
        assert new["note"] == "Something changed since you said yes, so I ask again. Step 2: version: was 2.3.0, now 2.9."
    asyncio.run(go())


@pytest.mark.parametrize("go_on", [True, False, None])
def test_a_step_that_only_the_agent_can_judge(bench, go_on):
    async def go():
        job, ask = await plan(bench, [step(), step("publish_app", "notes", version="3.1", only_if="only if photos is still slow.")])
        assert "2. Only if photos is still slow: publish notes 3.1." in ask["details"]
        await bench.settle()
        handed = bench.desk.next_job("pretend")
        mine = (job, handed["turn"])
        assert handed["decide"] == {"step": "publish notes 3.1", "only_if": "only if photos is still slow"}
        with pytest.raises(Refused):   # it can't slip in something else now
            await bench.desk.ask(mine, "restart_app", {"app": "notes"}, "x")
        assert bench.desk.course(job).now == "The pretend agent looks whether this is needed: publish notes 3.1."
        if go_on is None:
            bench.desk.finish(mine, "It's fast again.")   # no clear word means no
        else:
            bench.desk.decide(mine, go_on, "It's fast again." if not go_on else "It's still slow.")
        await bench.settle()
        assert states(bench, ask) == ["done", "done" if go_on else "skipped"]
        assert bench.server.app("notes")["version"] == ("3.1" if go_on else "2.3.0") and bench.ask(ask["id"])["state"] == "done"
        assert (("⏭ 2." in cards.ask_card(bench.ask(ask["id"]), "Friday", [], bench.desk.plans.steps(ask["id"]))[0]) is not bool(go_on))
    asyncio.run(go())


def test_if_the_agent_never_judges_it_the_step_is_left_out(bench):
    async def go():
        job, ask = await plan(bench, [step(), step(app="notes", only_if="photos is slow")])
        await bench.settle()
        for _ in range(3):
            bench.desk.dropped(bench.turn())
        await bench.settle()
        assert states(bench, ask) == ["done", "skipped"]
        assert bench.desk.next_job("pretend")["history"][-1]["state"] == "done"   # the job itself isn't lost by that
    asyncio.run(go())


def test_a_slow_agent_in_the_middle_leaves_the_step_out(bench):
    async def go():
        _, ask = await plan(bench, [step(), step(app="notes", only_if="photos is slow")])
        await bench.settle()
        assert bench.turn()
        bench.clock.now += 121
        await bench.settle()
        assert states(bench, ask) == ["done", "skipped"] and bench.ask(ask["id"])["state"] == "done"
    asyncio.run(go())


def test_later_begins_then_and_the_yes_can_be_taken_back(bench):
    bench.clock.now = datetime(2027, 1, 5, 20, 0).timestamp()

    async def go():
        job, ask = await plan(bench, later("23:00"))
        assert ask["effect"] == "it begins on Tuesday, 05 January, at 23:00" and ask["expires"] == ask["begins"]
        await bench.settle()
        assert bench.ask(ask["id"])["state"] == "approved" and not bench.server.read()["done"]
        assert bench.desk.course(job).now.startswith("You said yes, and it begins on Tuesday")
        bench.start()   # a power cut before it has begun changes nothing
        bench.clock.now += 3 * 3600 + 5
        await bench.settle()
        assert len(bench.server.read()["done"]) == 3
        bench.desk.finish(bench.turn(), "x")
        bench.clock.now += 60
        _, ask = await plan(bench, later("2027-01-06 04:00"), why="again")
        assert bench.press("no", ask) == "OK, I leave it."
        bench.clock.now += 6 * 3600
        await bench.settle()
        assert len(bench.server.read()["done"]) == 3 and bench.ask(ask["id"])["state"] == "refused"
    asyncio.run(go())


def test_a_step_in_the_middle_waits_for_its_time(bench):
    bench.clock.now = datetime(2027, 1, 5, 20, 0).timestamp()

    async def go():
        job, ask = await plan(bench, [step(at="23:00"), step(app="notes", at="08:00"), step()])
        assert ask["details"].splitlines()[1].startswith("2. On Wednesday, 06 January, at 08:00: restart notes.")
        bench.clock.now += 3 * 3600 + 5
        await bench.settle()
        assert states(bench, ask) == ["done", "todo", "todo"]
        assert bench.desk.course(job).now == "You said yes, and the next step comes on Wednesday, 06 January, at 08:00: restart notes."
        bench.clock.now += 9 * 3600
        await bench.settle()
        assert states(bench, ask) == ["done"] * 3
    asyncio.run(go())


def test_a_plan_for_later_that_nobody_could_begin_is_void(bench):
    bench.clock.now = datetime(2027, 1, 5, 20, 0).timestamp()

    async def go():
        job, ask = await plan(bench, later("23:00"))
        bench.clock.now += 3 * 3600 + 3700   # the server was off until after midnight
        await bench.settle()
        assert not bench.server.read()["done"] and bench.desk.job(job)["state"] == "unanswered"
    asyncio.run(go())


@pytest.mark.parametrize("params, said", [
    ({"steps": []}, "needs 'steps'"), ({"steps": [step()] * 9}, "8 steps at most"), ({"steps": [step("plan")]}, "not on your list"),
    ({"steps": [step("rm")]}, "not on your list"), ({"steps": [step(), step(app="nothing")]}, "Step 2: There is no app called nothing"),
    ({"steps": ["x"]}, "not on your list"), ({"steps": [step(wait_minutes=999)]}, "30 at most"), ({"steps": [step(at="soon")]}, "like 23:00"),
    ({"steps": [step(at="2031-01-01 10:00")]}, "next 7 days"), ({"steps": [step(at="2020-01-01 10:00")]}, "next 7 days")])
def test_what_is_no_plan(bench, params, said):
    async def go():
        bench.job()
        with pytest.raises(Refused, match=said):
            await bench.desk.ask(bench.turn(), "plan", params, "x")
        assert not bench.open_ask()
    asyncio.run(go())


def test_a_job_about_one_thing_cant_get_a_plan_about_another(bench):
    async def go():
        bench.desk.add_job("k", "photos is in trouble", only={"actions": ["restart_app"], "app": "photos"})
        mine = bench.turn()
        for steps in ([step(), step(app="notes")], [step(), step("publish_app", version="2.0")]):
            with pytest.raises(Refused):
                await bench.desk.ask(mine, "plan", {"steps": steps}, "x")
        assert (await bench.desk.ask(mine, "plan", {"steps": [step(wait_minutes=1)]}, "x"))["state"] == "waiting"
    asyncio.run(go())


def test_one_risky_step_makes_the_whole_plan_need_two_presses(bench):
    async def go():
        _, ask = await plan(bench, [step(), {"action": "reboot"}], press=False)
        assert ask["risky"] and bench.press("yes", ask) == "This one is risky. Please confirm."
        await bench.settle()
        assert not bench.server.read()["done"]
        assert bench.press("sure", bench.open_ask()) == "Doing it now."
        await bench.settle()
        assert bench.server.read()["reboots"] == 1
    asyncio.run(go())


def test_stop_ends_a_plan_after_the_step_that_runs(bench):
    async def go():
        job, ask = await plan(bench, [step(), step(app="notes", wait_minutes=5)])
        await bench.settle()
        bench.desk.stop_all()
        bench.clock.now += 400
        await bench.settle()
        assert states(bench, ask) == ["done", "stopped"] and bench.restarts("notes") == 0
        assert bench.desk.job(job)["answer"] == "Stopped by the user. This was done already: restart photos."
    asyncio.run(go())


def test_after_an_interruption_nothing_new_begins(bench):
    async def go():
        job, ask = await plan(bench, [step(), step(app="notes", wait_minutes=5), step()])
        await bench.settle()
        bench.start()
        bench.clock.now += 400
        await bench.settle()
        assert states(bench, ask) == ["done", "stopped", "stopped"] and bench.restarts("notes") == 0
        assert bench.ask(ask["id"])["result"] == ("photos was restarted and is running. I was interrupted in the middle. "
                                                  "Steps 2 and 3 were not begun.")
        assert bench.desk.next_job("pretend")["id"] == job
    asyncio.run(go())


def test_another_change_can_happen_while_a_plan_waits(bench):
    async def go():
        _, ask = await plan(bench, [step(), step(app="photos", wait_minutes=20)])
        await bench.settle()
        bench.desk.add_job("k2", "Restart notes")
        mine = bench.turn()
        await bench.desk.ask(mine, "restart_app", {"app": "notes"}, "x")
        bench.press("yes", bench.open_ask())
        await bench.settle()
        assert bench.restarts("notes") == 1 and states(bench, ask) == ["done", "todo"]
    asyncio.run(go())


def test_changing_the_plan_replaces_the_question(bench):
    async def go():
        job, ask = await plan(bench, press=False)
        assert bench.desk.question(ask["id"], "Leave notes out")
        handed = bench.desk.next_job("pretend")
        assert handed["question"]["text"] == "Leave notes out" and len(handed["history"][-1]["params"]["steps"]) == 3
        await bench.desk.ask((job, handed["turn"]), "plan", {"steps": [step(wait_minutes=1)]}, "As you like.")
        new = bench.open_ask()
        assert bench.ask(ask["id"])["state"] == "replaced" and bench.press("yes", ask) == "This is closed."
        assert new["title"] == "restart photos"
    asyncio.run(go())


def test_a_plan_that_is_too_long_for_the_card_is_refused(bench):
    async def go():
        bench.job()
        with pytest.raises(Refused, match="too long for one message"):
            await bench.desk.ask(bench.turn(), "plan", {"steps": [step("publish_app", version=f"{n}" * 39, only_if="x" * 119) for n in range(1, 9)]}, "x")
    core_long, plans_long = core.plans.LONG, 400
    core.plans.LONG = plans_long
    try:
        asyncio.run(go())
    finally:
        core.plans.LONG = core_long


# ---------- with the real actions ----------
def test_steps_know_what_the_ones_before_them_change(world):  # noqa: F811
    async def go(w):
        w.desk.add_job("k", "Do it")
        job = w.desk.next_job("friday")
        mine = (job["id"], job["turn"])
        steps = [{"action": "stop", "details": {"app": "Imagio"}}, {"action": "restart", "details": {"app": "Portfolio"}},
                 {"action": "start", "details": {"app": "Imagio"}}, {"action": "update", "details": {"app": "Imagio", "version": "v1.4.0"}}]
        await w.desk.ask(mine, "plan", {"steps": steps}, "x")
        w.yes()
        await w.settle()
        assert [(r["do"], r["app"]) for r in w.server.changes()] == [("stop", "photos"), ("restart", "site"), ("start", "photos"), ("update", "photos")]
        assert w.last()["state"] == "done", w.last()["result"]
    world(go)


def on(action, app="Imagio", **more):
    return {"action": action, "details": {"app": app, **({"version": more.pop("version")} if "version" in more else {})}, **more}


async def ask_server(w, *steps):
    w.desk.add_job("k", "Do it")
    job = w.desk.next_job("friday")
    await w.desk.ask((job["id"], job["turn"]), "plan", {"steps": list(steps)}, "x")
    return w.last()


def test_what_was_done_and_didnt_help_isnt_asked_for_again(bench):
    async def go():
        bench.job("x", "x")
        await bench.desk.ask(bench.turn(), "restart_app", {"app": "photos"}, "It hangs.", think=True)
        bench.press("yes", bench.open_ask())
        await bench.settle()
        mine = bench.turn()
        with pytest.raises(Refused, match="didn't help"):
            await bench.desk.ask(mine, "restart_app", {"app": "photos"}, "It still hangs.", again=True)
        await bench.desk.ask(mine, "restart_app", {"app": "notes"}, "Or is it that one?", again=True)
        assert bench.open_ask()["title"] == "restart notes"
    asyncio.run(go())


def test_two_changes_of_a_version_dont_go_together(world):  # noqa: F811
    async def go(w):
        w.server.updated("photos", "v1.3.2", time.time())
        with pytest.raises(Refused, match="Step 2"):
            await ask_server(w, on("update", version="v1.4.0"), on("go_back"))
    world(go)


def test_a_step_that_changes_nothing_any_more_isnt_on_the_card(world):  # noqa: F811
    async def go(w):
        w.server.updated("photos", "v1.3.2", time.time())
        w.server.apps["photos"]["containers"] = {"imagio_server": "exited"}
        ask = await ask_server(w, on("go_back"), on("start"), on("stop", "Portfolio"), on("stop", "Portfolio"), on("start", "Portfolio", wait_minutes=5))
        assert [s["action"] for s in json.loads(ask["params"])["steps"]] == ["go_back", "stop", "start"]
    world(go)


@pytest.mark.parametrize("crashes", [True, False])
def test_it_starts_it_and_goes_back_if_it_crashes_again(world, crashes):  # noqa: F811
    """With one Yes: that the app is off again after the first step is just what the second one is for."""
    async def go(w):
        w.server.updated("photos", "v1.3.2", time.time())
        off = {"imagio_server": "exited", "imagio_ml": "exited"}
        w.server.apps["photos"]["containers"] = off
        await ask_server(w, on("start"), on("go_back", only_if="it crashed again"), on("start", only_if="it's still off"))
        w.yes()
        for n in range(2):
            await w.settle(0.3)
            if crashes and not n:
                w.server.apps["photos"]["containers"] = off
            for _ in range(20):   # the PC can be slow
                if job := w.desk.next_job("friday"):
                    break
                await w.settle(0.3)
            assert job and job["decide"], w.last()
            w.desk.decide((job["id"], job["turn"]), crashes or n == 1, "I looked.")   # the last one isn't needed in any case
        assert (await w.settle())["state"] == "done", w.last()["result"]
        assert [r["do"] for r in w.server.changes()] == ["start", *(["go_back"] if crashes else [])]
        assert [s["state"] for s in w.desk.plans.steps(w.last()["id"])] == ["done", "done" if crashes else "skipped", "skipped"]
    world(go)


def test_the_card_of_a_plan(bench):
    async def go():
        _, ask = await plan(bench, press=False, why="Its memory has grown.")
        text, buttons = cards.ask_card(ask, "Friday", [])
        assert text.startswith("<b>Friday's plan</b>\n\n1. Restart photos. It is away for about 15 seconds.\n2. ")
        assert "Its memory has grown." in text and "If a step goes wrong:</b> the steps after it don&#x27;t begin" in text
        assert [b[0] for row in buttons for b in row] == ["Yes", "No", "Change it or ask"]
        bench.press("yes", ask)
        await bench.settle()
        text, buttons = cards.ask_card(bench.ask(ask["id"]), "Friday", [], bench.desk.plans.steps(ask["id"]))
        assert "✅ 1. Restart photos\n    <i>photos was restarted and is running.</i>" in text and "✅ The plan is done." in text and not buttons
        assert json.loads(ask["params"])["steps"][0]["details"] == {"app": "photos"}
    asyncio.run(go())
