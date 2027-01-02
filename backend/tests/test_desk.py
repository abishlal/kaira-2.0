"""Kaira's side of the desk, against a pretend desk on a real Unix socket. The desk itself is tested in desk/tests."""

import asyncio
import json
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace

import desk
import main
import tools
from brain import Brain
from desk import NO_QUESTION, NOTHING_OPEN, WHOLE, Desk, report_prompt
from mood import Mood
from session import ASKING_FRIDAY, Session
from tools import TurnState, build_tools


class PretendDesk:
    """Answers like the real one. `end` is what becomes of a new job, after `delay` seconds."""

    def __init__(self, path):
        self.path, self.jobs, self.keys, self.requests = str(path), {}, {}, []
        self.end, self.delay, self.telegram, self.hang_up = {"state": "finished", "answer": "Photos runs."}, 0.0, "connected", 0
        self.friday, self.troubles = {"id": "friday", "name": "Friday", "here": True, "acts": True}, []
        self.follows = True   # she kept the user posted there about her jobs
        self.letters, self.said = [], []   # what the user wrote on Telegram, and what Kaira sent there

    async def start(self):
        self.server = await asyncio.start_unix_server(self._connection, self.path)

    async def stop(self):
        self.server.close()

    def add(self, **more):
        job = {"id": len(self.jobs) + 1, "agent": "Friday", "text": "A job", "state": "running", "answer": None, "told": False,
               "question": None, "created": 1.0, "changed": 1.0, **more}
        self.jobs[job["id"]] = job
        return job

    def write(self, text, **more):
        letter = {"id": len(self.letters) + 1, "text": text, "quoted": "", "forwarded": 0, "created": time.time(), **more}
        self.letters.append({**letter, "state": "new"})
        return letter

    async def _connection(self, reader, writer):
        r = json.loads(await reader.readline())
        self.requests.append(r)
        answer = await self._answer(r)
        if self.hang_up:
            self.hang_up -= 1  # the desk did it, but Kaira never hears back
        else:
            writer.write(json.dumps(answer).encode() + b"\n")
        writer.close()

    async def _answer(self, r):
        match r["do"]:
            case "overview":
                return {"jobs": sorted(self.jobs.values(), key=lambda j: -j["id"]), "hold": False, "telegram": self.telegram,
                        "agents": [self.friday] if self.friday else [], "troubles": self.troubles}
            case "links":
                return {"text": desk.LINK.sub("[link 1: example.com, a.mkv]", r["text"])}
            case "letters":
                until = asyncio.get_running_loop().time() + r["seconds"]
                while not (new := [x for x in self.letters if x["state"] == "new"]) and asyncio.get_running_loop().time() < until:
                    await asyncio.sleep(0.01)
                return {"letters": new}
            case "take":
                mine = [x for x in self.letters if x["id"] in r["ids"] and x["state"] == "new"]
                for letter in mine:
                    letter["state"] = "taken"
                return {"mine": [x["id"] for x in mine]}
            case "say":
                if self.telegram == "not connected":
                    return {"error": "Telegram: not connected."}
                if r["key"] not in [s["key"] for s in self.said] and (self.follows or not r["followed"]):
                    self.said.append(r)
                for i in r["jobs"]:
                    self.jobs[i]["told"] = True
                return {}
            case "add_job":
                if r["text"] == "refuse":
                    return {"error": "All agents are stopped."}
                if r["key"] not in self.keys:
                    self.keys[r["key"]] = self.add(text=r["text"])
                    asyncio.get_running_loop().call_later(self.delay, self.keys[r["key"]].update, self.end)
                return {"job": self.keys[r["key"]]}
            case "wait":
                until = asyncio.get_running_loop().time() + r["seconds"]
                job = self.jobs[r["id"]]
                while job["state"] == "running" and asyncio.get_running_loop().time() < until:
                    await asyncio.sleep(0.01)
                return {"job": job}
            case "told":
                if not r.get("begun"):
                    self.jobs[r["id"]]["told"] = True
                return {}
            case "stop_job":
                self.jobs[r["id"]].update(state="stopped", answer="Stopped by the user.", told=True)
                return {"job": self.jobs[r["id"]]}


@asynccontextmanager
async def setup(db, recorder, tmp_path):
    pretend = PretendDesk(tmp_path / "d.sock")
    await pretend.start()
    turn, d = TurnState(), Desk(pretend.path)
    try:
        yield pretend, turn, d, build_tools(db, recorder, turn, d)
    finally:
        await pretend.stop()


async def call(toolset, name, args=None):
    result = await toolset.tools[name].handler(args or {})
    text = result["content"][0]["text"]
    try:
        return json.loads(text), result.get("is_error", False)
    except ValueError:
        return text, result.get("is_error", False)


def test_no_desk_means_no_tools_for_friday(db, recorder):
    assert not any("friday" in n for n in build_tools(db, recorder, TurnState()).names)


def test_kaira_knows_of_a_no_that_was_pressed_on_telegram(tmp_path):
    """Nobody tells her of its end, because the user saw it there. Without this she still says that it waits for a Yes."""
    d, now = Desk(str(tmp_path / "none.sock")), time.time()
    job = {"text": "Restart photos", "question": None, "answer": None, "told": True, "changed": now}
    def knows(*jobs):
        d.overview = {"telegram": "connected", "hold": False, "troubles": [], "jobs": list(jobs), "agents": [{"id": "friday", "here": True, "acts": True}]}
        return d.now
    no = "Not done, because the user didn't want it any more: number 7, they said no: Restart photos"
    assert knows({**job, "id": 7, "state": "running", "refused": True}) == [NOTHING_OPEN, no]   # Friday is still writing its last words
    assert knows({**job, "id": 7, "state": "finished", "refused": True}) == [NOTHING_OPEN, no]
    assert knows({**job, "id": 7, "state": "stopped", "refused": False}) == [NOTHING_OPEN, no.replace("they said no", "stopped")]
    assert knows({**job, "id": 7, "state": "finished", "refused": True, "changed": now - 3600}) == [NOTHING_OPEN]
    # 1 January 2027: with nothing said here, she still told the user that a question waited, half a minute after its end
    assert knows({**job, "id": 7, "state": "finished", "refused": False}) == [NOTHING_OPEN] and "no question waits" in NOTHING_OPEN


def test_after_a_yes_she_does_not_say_that_it_still_waits_for_one(tmp_path):
    """The desk says "waiting" until the change is done, which can take minutes. The question is gone with the Yes."""
    d, job = Desk(str(tmp_path / "none.sock")), {"id": 4, "text": "Update photos", "state": "waiting", "answer": None}
    def knows(**more):
        d.overview = {"jobs": [{**job, **more}], "agents": [{"id": "friday", "here": True, "acts": True}]}
        return d.now
    assert knows(question="update photos") == ["Friday's jobs under way: number 4, waits for the user on Telegram: Update photos"]
    assert knows(question=None) == ["Friday's jobs under way: number 4, they said yes and it's being done: Update photos", NO_QUESTION]
    # the change is over, and Friday writes its last words. Asked for the same again then, she said that the old question still waited
    assert knows(question=None, state="running") == ["Friday's jobs under way: number 4, being worked on: Update photos", NO_QUESTION]


def test_a_stop_that_came_too_late_is_not_called_not_done(tmp_path):
    d = Desk(str(tmp_path / "none.sock"))
    d.overview = {"jobs": [{"id": 4, "text": "Update photos", "state": "stopped", "question": None, "changed": time.time(), "begun": True,
                            "answer": "Stopped by the user. This had begun already and still finishes: update photos."}],
                  "agents": [{"id": "friday", "here": True, "acts": True}]}
    assert d.now == [NOTHING_OPEN, "Stopped by the user, but only after the change had begun, so that isn't undone: number 4: Update photos"]


def test_kaira_and_the_page_know_how_friday_is_doing(tmp_path):
    d = Desk(str(tmp_path / "none.sock"))
    nobody = {"here": False, "acts": False, "telegram": "", "stopped": False, "troubles": [], "jobs": []}
    assert d.now == ["Friday isn't here right now"] and d.widget() == nobody
    job = {"text": "Restart photos", "question": None, "answer": None, "told": False}
    d.overview = {"telegram": "connected", "hold": False, "troubles": ["Photos keeps restarting."], "jobs": [
        {**job, "id": 5, "state": "running"}, {**job, "id": 4, "state": "waiting", "question": "restart photos"},
        {**job, "id": 3, "state": "finished", "answer": "Done."}], "agents": [{"id": "friday", "here": True, "acts": False}]}
    assert d.now == ["Friday can only look so far, and not change anything",
                     "Friday's jobs under way: number 5, being worked on: Restart photos / "
                     "number 4, waits for the user on Telegram: Restart photos"]
    assert d.unreported == [3]
    shown = d.widget()
    assert (shown["here"], shown["acts"], shown["troubles"]) == (True, False, ["Photos keeps restarting."])
    assert shown["jobs"][2] == {"id": 3, "text": "Restart photos", "state": "finished", "answer": "Done.", "question": None}
    d.overview["agents"][0]["acts"], d.overview["jobs"] = True, []
    assert d.now == [NOTHING_OPEN]


def test_a_button_pressed_just_before_a_question_is_known(db, recorder, tmp_path, monkeypatch):
    """They press No on Telegram and talk to her at once. Her own look every five seconds is too late for that."""
    asked = []

    class Client:
        async def query(self, prompt):
            asked.append(prompt)

    async def run():
        async with setup(db, recorder, tmp_path) as (pretend, turn, d, ts):
            brain = Brain(ts, db, turn)
            brain._client = Client()
            job = pretend.add(state="waiting", question="turn it off", text="Turn it off")
            await d.refresh()
            job |= {"state": "finished", "question": None, "refused": True, "changed": time.time()}
            assert await brain._send("Turn it off", asyncio.Queue())
            assert "number 1, waits" not in asked[0] and "they said no: Turn it off" in asked[0]

            async def slow(r):
                await asyncio.sleep(5)
            pretend._answer = slow   # then she answers with what she knows
            monkeypatch.setattr(desk, "NEWEST_S", 0.05)
            assert await brain._send("And now?", asyncio.Queue()) and "they said no: Turn it off" in asked[1]
    asyncio.run(run())


def test_a_link_gets_a_number_before_anybody_reads_it(db, recorder, tmp_path):
    async def run():
        async with setup(db, recorder, tmp_path) as (pretend, _, d, _tools):
            text = await d.without_links("Load Night Train https://example.com/a.mkv?token=hunter2 please")
            assert text == "Load Night Train [link 1: example.com, a.mkv] please" and "hunter2" in pretend.requests[-1]["text"]
        text = await d.without_links("Load https://example.com/a.mkv?token=hunter2 please")   # the desk is off now
        assert "hunter2" not in text and "couldn't keep" in text and text.startswith("Load [") and text.endswith("] please")
    asyncio.run(run())


def test_quick_job_is_answered_in_the_same_turn(db, recorder, tmp_path):
    async def run():
        async with setup(db, recorder, tmp_path) as (pretend, turn, d, ts):
            out, err = await call(ts, "ask_friday", {"job": "Is photos running?"})
            assert not err and out == {"number": 1, "job": "Is photos running?", "status": "finished", "answer": "Photos runs."}
            assert turn.heard == [1] and not pretend.jobs[1]["told"]   # that comes once her words are complete
            assert turn.friday_seen and turn.answers == ["Photos runs."]
            assert await d.told(turn.heard) and pretend.jobs[1]["told"] and d.unreported == []
    asyncio.run(run())


def test_a_question_is_pointed_to_and_never_answered_by_kaira(db, recorder, tmp_path):
    async def run():
        async with setup(db, recorder, tmp_path) as (pretend, turn, d, ts):
            pretend.end = {"state": "waiting", "question": "restart photos"}
            out, _ = await call(ts, "ask_friday", {"job": "Restart photos"})
            assert out["status"] == "waiting for the user" and out["wants_to"] == "restart photos"
            assert "Only the button there counts" in out["next"]
            pretend.telegram = "not connected"
            out, _ = await call(ts, "ask_friday", {"job": "Restart photos"})
            assert "Telegram has a problem: not connected" in out["next"]
            assert {r["do"] for r in pretend.requests} == {"add_job", "wait", "overview"}
        assert {t for t in ts.tools if "friday" in t} == {"ask_friday", "friday_jobs", "stop_friday"}
    asyncio.run(run())


def test_long_job_carries_on_and_can_be_looked_up_and_stopped(db, recorder, tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "FRIDAY_WAIT_S", 0.05)

    async def run():
        async with setup(db, recorder, tmp_path) as (pretend, turn, d, ts):
            pretend.delay = 0.3
            out, _ = await call(ts, "ask_friday", {"job": "Look at everything"})
            assert out["status"] == "still working"
            await d.refresh()
            assert d.unreported == []
            await asyncio.sleep(0.4)
            await d.refresh()
            assert d.unreported == [1]
            out, _ = await call(ts, "friday_jobs")
            assert out["jobs"][0]["answer"] == "Photos runs." and out["jobs"][0]["new_for_the_user"]
            assert turn.heard == [1] and not pretend.jobs[1]["told"]
            assert not (await call(ts, "friday_jobs"))[0]["jobs"][0]["new_for_the_user"]
            pretend.add()
            out, _ = await call(ts, "stop_friday", {"number": 2})
            assert out["status"] == "stopped"
    asyncio.run(run())


def test_an_older_result_the_user_has_not_heard_is_not_left_out(db, recorder, tmp_path):
    async def run():
        async with setup(db, recorder, tmp_path) as (pretend, turn, d, ts):
            pretend.add(state="failed", answer="No.")
            for _ in range(9):
                pretend.add(state="finished", answer="Yes.", told=True)
            out, _ = await call(ts, "friday_jobs")
            assert [j["number"] for j in out["jobs"]] == [10, 9, 8, 7, 6, 5, 1] and out["jobs"][-1]["new_for_the_user"]
    asyncio.run(run())


def test_a_broken_connection_never_makes_two_jobs(db, recorder, tmp_path, monkeypatch):
    real = asyncio.sleep
    monkeypatch.setattr(desk.asyncio, "sleep", lambda s: real(min(s, 0.01)))

    async def run():
        async with setup(db, recorder, tmp_path) as (pretend, turn, d, ts):
            pretend.hang_up = 2
            out, err = await call(ts, "ask_friday", {"job": "Restart photos"})
            assert not err and out["status"] == "finished" and len(pretend.jobs) == 1
            assert sum(r["do"] == "add_job" for r in pretend.requests) == 3
    asyncio.run(run())


def test_the_desk_is_off(db, recorder, tmp_path, monkeypatch):
    real = asyncio.sleep
    monkeypatch.setattr(desk.asyncio, "sleep", lambda s: real(min(s, 0.01)))

    async def run():
        d = Desk(str(tmp_path / "nothing.sock"))
        ts = build_tools(db, recorder, TurnState(), d)
        for name, args in (("ask_friday", {"job": "x"}), ("friday_jobs", {}), ("stop_friday", {"number": 1})):
            out, err = await call(ts, name, args)
            assert err and "can't be reached" in out
        await d.refresh()
        assert d.overview is None and d.unreported == [] and not await d.told([1])
    asyncio.run(run())


def test_refusals_are_passed_on(db, recorder, tmp_path):
    async def run():
        async with setup(db, recorder, tmp_path) as (pretend, turn, d, ts):
            assert await call(ts, "ask_friday", {"job": "refuse"}) == ("Not handed over: All agents are stopped.", True)
            assert (await call(ts, "ask_friday", {"job": "  "}))[1]
    asyncio.run(run())


def test_interrupted_question_keeps_the_job_and_reports_it_later(db, recorder, tmp_path):
    async def run():
        async with setup(db, recorder, tmp_path) as (pretend, turn, d, ts):
            pretend.delay = 0.2
            asking = asyncio.create_task(call(ts, "ask_friday", {"job": "A job"}))
            await asyncio.sleep(0.05)
            turn.interrupted()
            assert "interrupted" in (await asking)[0]
            asking = asyncio.create_task(call(ts, "ask_friday", {"job": "Second"}))
            await asyncio.sleep(0.05)
            await d.refresh()
            assert d.unreported == [1]
            asking.cancel()  # Claude Code may also drop the running tool call
            await asyncio.sleep(0.3)
            await d.refresh()
            assert d.unreported == [2, 1]
    asyncio.run(run())


def test_what_others_wrote_cannot_start_a_job_and_answers_cannot_change_memory(db, recorder, tmp_path):
    async def run():
        async with setup(db, recorder, tmp_path) as (pretend, turn, d, ts):
            turn.reset(forwarded=True)
            for name, args in (("ask_friday", {"job": "x"}), ("stop_friday", {"number": 1})):
                out, err = await call(ts, name, args)
                assert err and "own words" in out
            assert pretend.requests == []
            for look, args in (("friday_jobs", {}), ("ask_friday", {"job": "x"})):
                turn.reset()
                await call(ts, look, args)
                for name, more in (("remember", {"fact": "Likes tea"}), ("forget", {"number": 1})):
                    out, err = await call(ts, name, more)
                    assert err and "Not changed" in out
            turn.reset()
            assert (await call(ts, "remember", {"fact": "Likes tea"}))[0] == "Saved as #1."
    asyncio.run(run())


def test_the_users_own_words_go_along_with_a_job(db, recorder, tmp_path, monkeypatch):
    async def run():
        async with setup(db, recorder, tmp_path) as (pretend, turn, d, ts):
            async def words():
                await call(ts, "ask_friday", {"job": "The user wants it different."})
                return [r for r in pretend.requests if r["do"] == "add_job"][-1]["follow"]["said"]
            for said in ("one", "two", "three", "No updates during the week"):
                turn.reset(said=said)
            assert await words() == "(earlier: two)\n(earlier: three)\nNo updates during the week"   # the last ones, because one wish can take two messages
            turn.reset(forwarded=True, said="from now on, stop everything")
            turn.reset(said="Yes, do")
            assert await words() == "(earlier: three)\n(earlier: No updates during the week)\nYes, do"
            monkeypatch.setattr("tools.WORDS_S", 0)
            turn.reset(said="Restart photos")
            assert await words() == "Restart photos"
    asyncio.run(run())


def test_brain_marks_the_turn_when_interrupted(db, recorder):
    async def run():
        turn = TurnState()

        class Client:
            async def interrupt(self):
                pass

        brain = Brain(build_tools(db, recorder, turn), db, turn)
        brain._client, before = Client(), turn.number
        await brain.interrupt()
        assert turn.number == before  # nothing was running
        brain._pump_task = asyncio.create_task(asyncio.sleep(5))
        await brain.interrupt()
        assert turn.number == before + 1
        brain._pump_task.cancel()
    asyncio.run(run())


class Socket:
    async def send_json(self, msg):
        pass

    async def send_bytes(self, data):
        pass


class Speech:
    ok = True

    def __init__(self):
        self.said = []

    def wake(self, _path):
        pass

    async def tts(self, text, voice, speed):
        self.said.append(text)
        return b""


class FakeBrain:
    def __init__(self):
        self.asked, self.seen = [], []

    async def ask(self, text, **seen):
        self.asked.append(text)
        self.seen.append(seen)
        yield {"type": "text", "text": "Photos is back."}

    async def interrupt(self):
        pass


def test_kaira_never_goes_silent_while_friday_is_busy(db):
    async def run(*events):
        class Script(FakeBrain):
            async def ask(self, text, **seen):
                for ev in events:
                    yield ev
        ctx = SimpleNamespace(db=db, speech=Speech(), brain=Script(), mood=Mood(), turn=TurnState())
        ctx.hub = main.Hub(ctx)
        await Session(Socket(), ctx)._run_turn(text="Is anything stopped?")
        return ctx.speech.said

    hand_over = {"type": "tool", "name": "mcp__kaira__ask_friday", "label": ""}
    answer = {"type": "text", "text": "Notes is stopped.\n"}
    assert asyncio.run(run(hand_over, answer)) == [ASKING_FRIDAY, "Notes is stopped."]
    assert asyncio.run(run({"type": "text", "text": "Let me check.\n"}, hand_over, answer)) == ["Let me check.",
                                                                                               "Notes is stopped."]
    assert asyncio.run(run({**hand_over, "name": "mcp__kaira__remember"}, answer)) == ["Notes is stopped."]


def test_ended_job_is_reported_once_and_shown_in_an_open_dashboard(db, tmp_path):
    async def run():
        pretend = PretendDesk(tmp_path / "d.sock")
        await pretend.start()
        d = Desk(pretend.path)
        shown = []

        class Screen(Socket):
            async def send_json(self, msg):
                shown.append(msg)

        ctx = SimpleNamespace(db=db, speech=Speech(), brain=FakeBrain(), desk=d, widget=lambda name: d.widget(), mood=Mood(),
                              turn=TurnState())
        hub = ctx.hub = main.Hub(ctx)
        pretend.add(state="finished", answer="Done.")
        pretend.telegram = "not connected"
        await hub.check_desk()
        assert hub._report_task is None and d.unreported == [1]  # nobody would hear it

        session = Session(Screen(), ctx)
        hub.sessions.add(session)
        session.state = "speaking"
        await hub.check_desk()
        await hub.check_desk()
        await asyncio.sleep(0.1)
        assert ctx.brain.asked == []  # waits until Kaira is free
        assert not any(m.get("name") == "friday" for m in shown)  # nothing changed since the dashboard opened
        session.state = "idle"
        await hub._report_task
        await session._task
        await hub.check_desk()
        await asyncio.sleep(0.05)
        assert ctx.brain.asked == [report_prompt([pretend.jobs[1]])] and pretend.jobs[1]["told"]
        assert ctx.brain.seen == [{"friday_seen": True, "about": [pretend.jobs[1]]}]
        assert [m["role"] for m in db.recent_messages()] == ["assistant"]  # not saved as something the user said

        pretend.add(state="failed", answer="No.")
        session.state = "speaking"
        await hub.check_desk()
        assert any(m.get("name") == "friday" for m in shown)
        await d.told([2])  # the user asked for it in the meantime
        session.state = "idle"
        await hub._report_task
        assert len(ctx.brain.asked) == 1

        shown.clear()
        pretend.add(state="waiting", question="Restart it?")
        await d.refresh()   # she looks while she answers, so the page has to hear of it, too
        await hub.check_desk()
        assert [m["data"]["jobs"][0]["state"] for m in shown if m.get("name") == "friday"] == ["waiting"]
        await hub.check_desk()
        assert len([m for m in shown if m.get("name") == "friday"]) == 1
        await pretend.stop()
    asyncio.run(run())


def test_the_whole_text_is_announced_so_that_she_does_not_repeat_it(tmp_path):
    d, job = Desk(str(tmp_path / "none.sock")), {"id": 5, "text": "The report", "state": "finished", "answer": "Long.", "question": None}
    assert d.describe(job, written=True, whole=True)["next"] == WHOLE and "next" not in d.describe(job, written=True)
