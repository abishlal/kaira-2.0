"""The real desk and agent programs, killed at every point. The job must still end, and nothing may happen twice."""

import asyncio
import json
import os
import random
import sqlite3
import sys
from pathlib import Path

import pytest

import core
import pretend
import store
from pretend_telegram import OWNER, TOKEN, Telegram

HERE = Path(__file__).resolve().parent
POINTS = ["job saved", "job handed out", "question saved", "card sent", "yes saved", "press handled", "before the action",
          "after the action", "result saved", "job finished"]


class World:
    """A desk and an agent as real programs, with Kaira's side and the user's phone."""

    def __init__(self, folder: Path):
        self.folder, self.telegram, self.programs = folder, Telegram(), {}

    async def __aenter__(self):
        (self.folder / "data").mkdir(parents=True)
        (self.folder / "data" / "telegram.json").write_text(json.dumps({"token": TOKEN, "owner": OWNER}))
        self.env = {**os.environ, "DESK_DATA": str(self.folder / "data"),
                    "DESK_SOCKETS": str(self.folder / "run"), "PRETEND_SECONDS": "0.05",
                    "DESK_SOCKET": str(self.folder / "run" / "pretend" / "desk.sock"),
                    "TELEGRAM_API": await self.telegram.start()}
        return self

    async def __aexit__(self, *_):
        for name in list(self.programs):
            await self.kill(name)
        await self.telegram.stop()

    async def start(self, name: str, **env) -> None:
        file = HERE / ("crashing_desk.py" if name == "desk" else "pretend_agent.py")
        self.programs[name] = await asyncio.create_subprocess_exec(
            sys.executable, str(file), env={**self.env, **env}, stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL)

    async def kill(self, name: str) -> None:
        program = self.programs.pop(name)
        if program.returncode is None:
            program.kill()
        await program.wait()

    async def kaira(self, **request) -> dict:
        """Kaira asks again until she gets an answer, so the desk may well see the same request twice."""
        for _ in range(1200):   # a minute: on a busy computer, the desk alone needs 10 seconds to start
            try:
                reader, writer = await asyncio.open_unix_connection(self.folder / "run" / "kaira" / "desk.sock")
                writer.write(json.dumps(request).encode() + b"\n")
                line = await reader.readline()
                writer.close()
                if line:
                    return json.loads(line)
            except OSError:
                pass
            await asyncio.sleep(0.05)
        raise AssertionError("the desk doesn't answer")

    async def press_yes_until(self, done) -> int:
        """The user says yes to every question, once per question. Returns how many there were. After a power cut, a card can be
        there twice, so all of them are looked at, not only the newest."""
        pressed = set()
        for _ in range(4500):   # a minute and a half at least: on a busy computer, everything takes longer
            for data, message in self.telegram.every("Yes"):
                if data not in pressed:
                    pressed.add(data)
                    self.telegram.press_data(data, message)
            if await done():
                return len(pressed)
            await asyncio.sleep(0.02)
        raise AssertionError(f"the job never ended; the chat shows: {self.telegram.texts()}")

    def server(self) -> dict:
        return pretend.Server(self.folder / "data" / "pretend-server.json").read()

    def rows(self, sql: str) -> list[tuple]:
        db = sqlite3.connect(self.folder / "data" / "desk.db")
        try:
            return db.execute(sql).fetchall()
        finally:
            db.close()

    def asks(self) -> list[tuple]:
        return self.rows("SELECT id, state FROM asks ORDER BY id")

    def done(self) -> list[str]:
        """What the desk says was done, one change each, as the server calls it."""
        return [k for k, in self.rows("SELECT 'ask-' || id FROM asks WHERE state='done' AND action!='plan' UNION ALL "
                                      "SELECT 'ask-' || ask || '-' || n FROM steps WHERE state='done'")]


@pytest.mark.parametrize("point", POINTS)
def test_a_job_survives_a_power_cut(tmp_path, point):
    async def go():
        async with World(tmp_path) as w:
            await w.start("desk", CRASH_AT=point)
            await w.start("agent")
            job_id = None

            async def ended():
                nonlocal job_id
                if w.programs["desk"].returncode is not None and not restarted:
                    restarted.append(w.programs["desk"].returncode)
                    await w.start("desk")
                if job_id is None or adding:
                    if not adding[0].done():
                        return False
                    job_id = adding.pop().result()["job"]["id"]
                if asking and not asking[0].done():
                    return False
                state = asking.pop().result()["job"]["state"] if asking else None
                if state in ("finished", "failed", "unanswered", "stopped"):
                    return state
                asking.append(asyncio.create_task(w.kaira(do="wait", id=job_id, seconds=0.2)))
                return False

            restarted, asking = [], []
            adding = [asyncio.create_task(w.kaira(do="add_job", key="same", text="Restart photos"))]
            yes = await w.press_yes_until(ended)
            if not restarted:  # the very last point can come right after Kaira got her answer
                await asyncio.wait_for(w.programs["desk"].wait(), 5)
                await w.start("desk")
            jobs = (await w.kaira(do="overview"))["jobs"]
            assert restarted in ([-9], []), "the desk was never stopped"
            assert [j["state"] for j in jobs] == ["finished"]
            assert jobs[0]["answer"] == "photos was restarted and is running." or "it was done" in jobs[0]["answer"]
            assert w.server()["apps"]["photos"]["restarts"] == 1
            assert yes == (2 if point == "before the action" else 1)  # only if nothing was done yet, it asks again
    asyncio.run(go())


@pytest.mark.parametrize("nth", range(3))
@pytest.mark.parametrize("point", ["before a step", "after a step", "step saved"])
def test_a_plan_survives_a_power_cut(tmp_path, point, nth):
    """Cut off at each of its three steps. Nothing is done twice, and what hadn't begun doesn't begin."""
    async def go():
        async with World(tmp_path) as w:
            await w.start("desk", CRASH_AT=point, CRASH_NTH=str(nth))
            await w.start("agent")
            job = (await w.kaira(do="add_job", key="k", text="plan: restart photos, publish notes 3.1, restart notes"))["job"]["id"]

            async def restart():
                cut = await w.programs["desk"].wait()
                await w.start("desk")
                return cut

            async def ended():
                found = (await w.kaira(do="wait", id=job, seconds=0))["job"]
                return again.done() and found["state"] in ("finished", "failed") and states.append(found) is None
            again, states = asyncio.create_task(restart()), []
            assert await w.press_yes_until(ended) == 1 and again.result() == -9   # one Yes is for all of it, also after the cut
            done = nth + (point != "before a step")
            apps = w.server()["apps"]
            assert w.server()["done"] == [f"ask-1-{n}" for n in range(1, done + 1)]
            assert (apps["photos"]["restarts"], apps["notes"]["version"], apps["notes"]["restarts"]) == (
                int(done > 0), "3.1" if done > 1 else "2.3.0", int(done > 2))
            said = states[0]["answer"]
            assert ("not done" in said) == (point == "before a step") and ("not begun" in said) == (nth < 2), states
    asyncio.run(go())


@pytest.mark.parametrize("seed", range(3))
def test_random_power_cuts(tmp_path, seed):
    """Many jobs, while the desk and the agent are killed at random moments."""
    async def go():
        luck = random.Random(seed)
        async with World(tmp_path) as w:
            await w.start("desk")
            await w.start("agent")
            ids = [(await w.kaira(do="add_job", key=f"k{i}", text=f"{'plan: ' * (i % 2)}Restart photos and publish notes 3.{i}"))["job"]["id"]
                   for i in range(5)]
            stop = asyncio.Event()

            async def trouble():
                while not stop.is_set():
                    await asyncio.sleep(luck.uniform(0.6, 1.8))
                    name = luck.choice(["desk", "desk", "agent"])
                    await w.kill(name)
                    await asyncio.sleep(luck.uniform(0, 0.3))
                    await w.start(name)

            async def ended():
                if len(states) < len(ids):
                    job = (await w.kaira(do="wait", id=ids[len(states)], seconds=0))["job"]
                    if job["state"] in ("finished", "failed", "unanswered", "stopped"):
                        states.append(job)
                return len(states) == len(ids)

            states: list[dict] = []
            troubles = asyncio.create_task(trouble())
            asyncio.get_running_loop().call_later(14, stop.set)
            yes = await w.press_yes_until(ended)
            stop.set()
            await troubles
            server = w.server()
            assert len(server["done"]) == len(set(server["done"])) and len(w.asks()) >= yes
            assert sorted(server["done"]) == sorted(w.done())
            assert all(s["state"] == "finished" or "stopped in the middle" in s["answer"] for s in states), states
            # a step that was cut off before it began isn't done later, and the user is told so: then there was no restart
            restarted = sum(s["state"] == "finished" and "it was not done" not in s["answer"] for s in states)
            assert restarted <= server["apps"]["photos"]["restarts"] <= len(ids), states
    asyncio.run(go())


def test_kaira_sees_if_friday_is_here_and_an_agent_cannot_ask_as_kaira(tmp_path):
    async def go():
        async with World(tmp_path) as w:
            await w.start("desk")

            async def agent():
                return (await w.kaira(do="overview"))["agents"][0]
            assert await agent() == {"id": "pretend", "name": "The pretend agent", "about": pretend.AGENT.about, "acts": False, "here": False}
            reader, writer = await asyncio.open_unix_connection(w.folder / "run" / "pretend" / "desk.sock")
            job = (await w.kaira(do="add_job", key="k", text="Look"))["job"]["id"]
            answers = []
            for request in ({"do": "next"}, {"do": "add_job", "key": "x", "text": "x"}, {"do": "told", "id": job}, {"do": "overview"}):
                writer.write(json.dumps(request).encode() + b"\n")
                answers.append(json.loads(await asyncio.wait_for(reader.readline(), 20)))
            assert answers[0]["job"]["id"] == job and answers[1:] == [{"error": "I don't know this request."}] * 3
            assert (await agent())["here"]
            for gone in ("tell_user", "use_app", "find_tools", "apps", "add_app"):
                assert await w.kaira(do=gone, key="x", text="x") == {"error": "I don't know this request."}
            writer.close()
    asyncio.run(go())


def test_a_database_with_apps_and_builds_opens_and_keeps_them(tmp_path):
    """The way back: the older program still finds everything."""
    db = sqlite3.connect(tmp_path / "desk.db")
    db.executescript(store.SCHEMA + """
        ALTER TABLE jobs ADD COLUMN seen TEXT NOT NULL DEFAULT '[]'; ALTER TABLE jobs ADD COLUMN old_live INTEGER;
        ALTER TABLE asks ADD COLUMN pictures TEXT NOT NULL DEFAULT '[]'; ALTER TABLE asks ADD COLUMN progress TEXT NOT NULL DEFAULT '{}';
        ALTER TABLE notices ADD COLUMN loud INTEGER NOT NULL DEFAULT 0;
        CREATE TABLE mcps (id INTEGER PRIMARY KEY, slug TEXT, name TEXT); INSERT INTO mcps (slug, name) VALUES ('shop', 'Shop');
        INSERT INTO jobs (key, agent, text, state, seen, created, changed) VALUES ('k', 'kaira', 'Use Shop', 'waiting', '["shop"]', 1, 1);
        """)
    db.close()
    s = store.Store(tmp_path / "desk.db")
    desk = core.Desk(s, [], {}, {})
    desk.recover()
    assert s.one("SELECT name FROM mcps") == {"name": "Shop"}
    old = s.one("SELECT * FROM jobs")
    assert (old["state"], old["seen"], old["old_live"]) == ("failed", '["shop"]', None)
    assert desk.overview()["jobs"][0]["agent"] == "Kaira"


def test_a_much_older_desk_still_opens(tmp_path):
    db = sqlite3.connect(tmp_path / "desk.db")
    db.executescript(store.SCHEMA.split("CREATE TABLE IF NOT EXISTS notices")[0])
    db.execute("INSERT INTO jobs (key, agent, text, created, changed) VALUES ('k', 'pretend', 'Old job', 1, 1)")
    db.execute("CREATE TABLE notices (id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT NOT NULL, created REAL NOT NULL, "
               "sent INTEGER NOT NULL DEFAULT 0)")
    db.execute("INSERT INTO notices (text, created) VALUES ('Old news', 1)")
    db.commit()
    db.close()
    for _ in range(2):
        s = store.Store(tmp_path / "desk.db")
    assert s.one("SELECT * FROM jobs")["follow"] == 0
    assert [(n["text"], n["key"]) for n in s.all("SELECT * FROM notices")] == [("Old news", None)]
