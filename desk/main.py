"""Kaira's desk: the service. It opens one socket file for Kaira and one for each agent, and talks to Telegram.

There is no port. An agent is known by the socket file it can reach, so it can't claim to be another one. Neither Kaira
nor an agent can say yes: no request for that exists.
"""

import asyncio
import json
import logging
import os
from dataclasses import replace
from pathlib import Path

from acting import Hands
from actions import Refused
from bot import TelegramDesk
from core import Desk, load_agents
from images import Images, read_login
from movies import Movies
from second import Second
from server import Eyes
from sites import Sites
from store import Store
from updates import Updates
from versions import Newest, Versions
from watch import Watch

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(name)s %(levelname)s %(message)s")
logging.getLogger("httpx2").setLevel(logging.WARNING)   # otherwise a line for each website, every 15 minutes
log = logging.getLogger("desk")

LINE_LIMIT = 2 ** 20


class Service:
    def __init__(self, desk: Desk):
        self.desk = desk

    # ---------- Kaira ----------
    async def for_kaira(self, r: dict) -> dict:
        self.desk.kaira_seen = self.desk.clock()
        match r.get("do"):
            case "overview":
                return self.desk.overview()
            case "add_job":
                return {"job": self.desk.add_job(str(r["key"]), r["text"], r.get("agent"), r.get("follow"), r.get("after"))}
            case "wait":  # until the job has ended or needs the user, but not longer than asked
                loop = asyncio.get_running_loop()
                until = loop.time() + min(float(r["seconds"]), 60)
                while (job := self.desk.job(int(r["id"])))["state"] in ("queued", "running", "waiting") \
                        and not job["question"] and (left := until - loop.time()) > 0:
                    await self.desk.signal.wait(min(left, 5))
                return {"job": job}
            case "told":   # `begun`: she is only about to say it
                if r.get("begun"):
                    self.desk.begin_to_tell(int(r["id"]))
                else:
                    self.desk.told(int(r["id"]), "voice")
                return {}
            case "letters":  # until the user has written something, but not longer than asked
                loop = asyncio.get_running_loop()
                until = loop.time() + min(float(r["seconds"]), 60)
                while not (letters := self.desk.letters()) and (left := until - loop.time()) > 0:
                    await self.desk.signal.wait(min(left, 5))
                return {"letters": letters}
            case "take":
                return {"mine": self.desk.take([int(i) for i in r["ids"]])}
            case "say":
                self.desk.say(str(r["key"]), str(r["text"]), [int(i) for i in r.get("letters") or []],
                              [int(i) for i in r.get("jobs") or []], r.get("followed") is True)
                return {}
            case "links":   # what the user typed to her, before she or anybody else reads it
                return {"text": self.desk.without_links(str(r["text"])[:8000])}
            case "stop_job":
                return {"job": self.desk.stop_job(int(r["id"]))}
        raise Refused("I don't know this request.")

    async def kaira(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        while (request := await _read(reader)) is not None:
            await _write(writer, await _answer(self.for_kaira(request)))

    # ---------- agents ----------
    def agent(self, agent_id: str):
        async def connection(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            mine: tuple[int, int] | None = None  # the job and turn this connection is working on
            self.desk.arrived(agent_id)
            try:
                while (r := await _read(reader)) is not None:
                    if r.get("do") == "next":
                        if mine:  # it neither asked nor finished
                            self.desk.dropped(mine)
                        while not (job := self.desk.next_job(agent_id)):
                            await self.desk.signal.wait(5)
                            if reader.at_eof():
                                return
                        mine = (job["id"], job["turn"])
                        await _write(writer, {"job": job})
                        continue
                    if not mine:
                        await _write(writer, {"error": "Get a job with 'next' first."})
                        continue
                    answer = await _answer(self.for_agent(agent_id, mine, r))
                    if r.get("do") in ("finish", "answer", "decide", "keep_quiet", "pick") or answer.get("state") == "waiting":
                        mine = None if "error" not in answer else mine
                    await _write(writer, answer)
            finally:
                self.desk.left(agent_id)
                if mine:
                    self.desk.dropped(mine)
        return connection

    async def for_agent(self, agent: str, mine: tuple[int, int], r: dict) -> dict:
        match r.get("do"):
            case "look":
                return {"result": await self.desk.look(mine, str(r["what"]), dict(r.get("params") or {}))}
            case "ask":
                return await self.desk.ask(mine, str(r["action"]), dict(r.get("params") or {}), r.get("why", ""),
                                           bool(r.get("urgent")), bool(r.get("again")), bool(r.get("think")),
                                           [int(n) for n in r.get("because") or []])
            case "remember":
                return self.desk.memory.remember(mine, str(r["kind"]), str(r["text"]), str(r.get("words") or ""),
                                                 [int(n) for n in r.get("instead_of") or []], r.get("regular"))
            case "forget":
                return self.desk.memory.forget(mine, [int(n) for n in r["numbers"]])
            case "decide":   # in the middle of a plan
                self.desk.decide(mine, r["go"] is True, str(r.get("why") or ""))
                return {}
            case "keep_quiet":
                self.desk.keep_quiet(mine, str(r.get("why") or ""))
                return {}
            case "pick":
                self.desk.pick(mine, [int(n) for n in r.get("numbers") or []], str(r.get("words") or ""))
                return {}
            case "answer":
                self.desk.answer(mine, r["text"])
                return {}
            case "finish":
                self.desk.finish(mine, r["answer"], bool(r.get("failed")))
                return {}
        raise Refused("I don't know this request.")


async def _read(reader: asyncio.StreamReader) -> dict | None:
    try:
        line = await reader.readline()
        return (r if isinstance(r := json.loads(line), dict) else {}) if line.strip() else None
    except ValueError:  # not JSON, or too long
        return None


async def _write(writer: asyncio.StreamWriter, answer: dict) -> None:
    writer.write(json.dumps(answer).encode() + b"\n")
    await writer.drain()


async def _answer(work) -> dict:
    try:
        return await work
    except Refused as e:
        return {"error": str(e)}
    except (KeyError, TypeError, ValueError) as e:
        return {"error": f"The request is incomplete or wrong ({type(e).__name__})."}
    except TimeoutError:
        return {"error": "That took too long."}
    except Exception:
        log.exception("a request failed")
        return {"error": "Something went wrong at the desk."}


async def listen(path: Path, handler) -> asyncio.Server:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)

    async def connection(reader, writer):
        try:
            await handler(reader, writer)
        except ConnectionError:
            pass
        finally:
            writer.close()

    server = await asyncio.start_unix_server(connection, path, limit=LINE_LIMIT)
    path.chmod(0o600)
    return server


def build(data: Path, agents_folder: Path) -> Desk:
    actions, looks, agents, watch = [], {}, load_agents(agents_folder), None
    store = Store(data / "desk.db")
    if eyes := os.environ.get("DESK_EYES"):   # the socket file of the script that looks at the user's server
        eyes = Eyes(eyes)
    hands, versions = None, Versions(login=lambda: read_login(data / "hub.json"))
    if there := os.environ.get("DESK_HANDS"):   # the same for the program that changes something there
        hands = Hands(there, store, versions, eyes or None)
        looks, actions = looks | hands.looks, [*actions, *hands.actions]
    if eyes:
        sites = Sites(hands)
        watch = Watch(eyes, sites)
        watch.names = hands and hands.names
        watch.updates, watch.images = hands and Updates(hands, versions), Images(eyes, hands, versions, store)
        looks, actions = looks | watch.images.looks, [*actions, *watch.images.actions]
        looks |= {**eyes.looks, **sites.looks, "week": watch.week, "history": watch.history}
        looks["versions"] = Newest(versions, eyes.look, hands.containers if hands else None).look
    second = movies = None
    if there := os.environ.get("DESK_SECOND"):   # the same for the way to their second server
        second = Second(there)
        movies = Movies(second)
        looks, actions = looks | second.looks | movies.looks, [*actions, *second.actions, *movies.actions]
    for part, have in (("acting", hands), ("second", second)):
        for agent in [a for a in agents.values() if getattr(a, part)]:
            more = getattr(agent, part) if have else {"about": getattr(agent, part)["without"]}
            agents[agent.id] = replace(agent, about=f"{agent.about}. {more['about']}", looks=(*agent.looks, *more.get("looks", ())),
                                       actions=(*agent.actions, *more.get("actions", ())), acts=agent.acts or bool(have))
    for agent in [a for a in agents.values() if set(a.looks) - set(looks)]:
        log.info("%s isn't here, because this desk can't look at what they need", agent.name)
        del agents[agent.id]
    desk = Desk(store, actions, looks, agents)
    desk.watch, desk.movies = watch, movies
    if movies:
        movies.belongs_to(desk)
    return desk


async def main() -> None:
    data = Path(os.environ.get("DESK_DATA", "/data"))
    sockets = Path(os.environ.get("DESK_SOCKETS", "/run/desk"))
    desk = build(data, Path(os.environ.get("DESK_AGENTS", "/app/agents")))
    service = Service(desk)
    desk.recover()
    await listen(sockets / "kaira" / "desk.sock", service.kaira)
    for agent in desk.agents:
        await listen(sockets / agent / "desk.sock", service.agent(agent))
    log.info("the desk is open, with these agents: %s", ", ".join(desk.agents) or "none")
    await asyncio.gather(desk.run(), TelegramDesk(desk, data / "telegram.json").run(),
                         *([desk.watch.run(desk)] if desk.watch else []), *([desk.movies.run()] if desk.movies else []))


if __name__ == "__main__":
    asyncio.run(main())
