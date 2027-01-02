"""Kaira's program: one conversation over a WebSocket and on Telegram, her small memory, her mood, and her page."""

import asyncio
import datetime as dt
import json
import logging
import os
import time
from collections import Counter
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles

import config
from brain import Brain
from chat import TelegramChat
from config import BACKUP_DIR, DATA_DIR, DESK_SOCKET, MODELS_URL, STATIC_DIR, get_settings, update_settings
from db import DB
from desk import Desk
from mood import Mood
from security import OriginGuard, origin_allowed
from session import Session
from speech import SpeechClient
from tools import MAX_FACTS, TurnState, build_tools

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("kaira")

BACKUP_KEEP = 3
MOOD_S = 1
MAX_TRIES = 2   # she begins to tell how a job went this often; after that the desk tells it on Telegram


class Hub:
    """Knows the open pages and other clients, and brings them what's new."""

    def __init__(self, ctx: "Context"):
        self.ctx = ctx
        self.sessions: set[Session] = set()
        self.tries: Counter[int] = Counter()   # ended jobs that she began to tell on a page
        self._report_task: asyncio.Task | None = None
        self._shown: dict | None = None        # what the clients saw last about Friday
        self.left: asyncio.Task | None = None  # an answer that goes on although its client lost the connection

    async def broadcast(self, msg: dict, but: Session | None = None) -> None:
        """Doesn't wait long for a phone whose connection hangs. That one gets it later, if it comes back."""
        if sending := [asyncio.create_task(s.send(msg)) for s in self.sessions if s is not but]:
            await asyncio.wait(sending, timeout=1)

    async def drop_left(self) -> None:
        """The user is back and asks something else, which needn't wait for that answer."""
        if self.left is asyncio.current_task():   # it's the question itself, which was still being understood
            return
        left, self.left = self.left, None
        if left and not left.done():
            left.cancel()
            await self.ctx.brain.interrupt()

    async def broadcast_widget(self, name: str) -> None:
        await self.broadcast({"type": "widget", "name": name, "data": self.ctx.widget(name)})

    async def broadcast_claude(self) -> None:
        await self.broadcast({"type": "claude", **self.ctx.claude_status()})

    # ---------- speech ----------
    async def loop_speech(self) -> None:
        """Notice when the speech service goes away or comes back, so that dashboards can offer Talk or only typing."""
        await self.ctx.speech.check()
        while True:
            await asyncio.sleep(10)
            if self.sessions and all(s.state == "idle" for s in self.sessions):
                await self.check_speech()

    async def check_speech(self) -> None:
        before = bool(self.ctx.speech.ok)
        if await self.ctx.speech.check() != before:
            await self.broadcast(self.ctx.speech_status())
            self.ctx.speech.warm_soon()

    # ---------- her mood, and whether Claude is there ----------
    async def watch_mood(self, session: Session) -> None:
        """Only runs while this client is there."""
        claude = self.ctx.claude_status()
        while not session.closed:
            await session.show_mood()
            if (now := self.ctx.claude_status()) != claude:   # it's also back when nobody says so
                claude = now
                await session.send({"type": "claude", **now})
            await asyncio.sleep(MOOD_S)

    # ---------- Friday's jobs ----------
    def _newest_session(self) -> Session | None:
        """Of the dashboards that the user can see. One in a hidden tab, or on a locked phone, doesn't count."""
        seen = [s for s in self.sessions if not s.closed and s.visible]
        return max(seen, key=lambda s: s.connected_at) if seen else None

    @property
    def untold(self) -> list[int]:
        """Jobs that ended without the user having heard of it, and that Kaira should still tell."""
        return [i for i in self.ctx.desk.unreported if i not in self.ctx.turn.heard and self.tries[i] < MAX_TRIES]

    async def loop_desk(self) -> None:
        while self.ctx.desk:
            try:
                await self.check_desk()
            except Exception:
                log.exception("desk check failed")
            await asyncio.sleep(5)

    async def check_desk(self) -> None:
        """Show how Friday is doing, and tell the user how ended jobs went: in the newest dashboard that they see, or else on
        Telegram. If Kaira can't, the desk does it after a minute."""
        await self.ctx.desk.refresh()
        self.ctx.mood.look(self.ctx.desk.overview)
        if (now := self.ctx.widget("friday")) != self._shown:   # not every news comes from here: she also asks while she answers
            self._shown = now
            await self.broadcast_widget("friday")
        target = self._newest_session()
        ids = self.untold
        if not ids or self._report_task and not self._report_task.done():
            return
        if target:
            self._report_task = asyncio.create_task(target.report_job())
        elif self.ctx.desk.overview["telegram"] == "connected":
            self._report_task = asyncio.create_task(self.ctx.chat.report(ids))

    # ---------- the daily copy of her database ----------
    async def loop_backups(self) -> None:
        await asyncio.sleep(30)
        while True:
            try:
                await asyncio.to_thread(self.ctx.backup_now)
            except Exception:
                log.exception("backup failed")
            tomorrow = dt.datetime.combine(dt.date.today() + dt.timedelta(days=1), dt.time(0, 5))
            await asyncio.sleep(max(60.0, tomorrow.timestamp() - time.time()))


class Context:
    def __init__(self):
        self.db = DB(DATA_DIR / "kaira.db")
        config.init(self.db)
        self.speech = SpeechClient(MODELS_URL)
        self.speech.names = lambda: ["Kaira", "Friday", "Telegram"]
        self.hub = Hub(self)
        self.turn = TurnState()
        self.desk = Desk(DESK_SOCKET) if DESK_SOCKET else None
        self.tools = build_tools(self.db, self.hub.broadcast_widget, self.turn, self.desk)
        self.brain = Brain(self.tools, self.db, self.turn)
        self.mood = Mood(unwell=lambda: bool(self.brain.error) and not self.brain.ready)
        self.chat = TelegramChat(self)

    def speech_status(self) -> dict:
        return {"type": "speech", "ok": bool(self.speech.ok), "voices": self.speech.voices}

    def claude_status(self) -> dict:
        return {"ready": self.brain.ready, "error": self.brain.error, "model": self.brain.model}

    def backup_now(self) -> str | None:
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        dest = BACKUP_DIR / f"kaira-{dt.date.today().isoformat()}.db"
        if dest.exists():
            return None
        tmp = dest.with_suffix(".db.tmp")
        self.db.backup_to(tmp)
        tmp.replace(dest)  # never leave a half-written backup under the real name
        for old in sorted(BACKUP_DIR.glob("kaira-*.db"))[:-BACKUP_KEEP]:
            old.unlink()
        log.info("backup written: %s", dest.name)
        return dest.name

    def widget(self, name: str):
        if name == "memory":
            return {"facts": self.db.list_facts(), "most": MAX_FACTS}
        return self.desk and self.desk.widget()   # "friday". None = this Kaira was set up without Friday


ctx: Context


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global ctx
    ctx = Context()
    tasks = [asyncio.create_task(work) for work in (ctx.brain.start(), ctx.hub.loop_speech(), ctx.hub.loop_desk(), ctx.chat.run(),
                                                    ctx.hub.loop_backups())]
    yield
    for t in tasks:
        t.cancel()


app = FastAPI(title="kaira", lifespan=lifespan)
app.add_middleware(OriginGuard)


@app.get("/api/health")
async def health():
    return {"ok": True, "models": await ctx.speech.check(limit=2), "claude": ctx.claude_status(),
            "recoveries": ctx.brain.recoveries}


# ---------- settings ----------
@app.get("/api/settings")
async def read_settings():
    return get_settings()


@app.patch("/api/settings")
async def write_settings(patch: dict):
    after = update_settings(patch)
    await ctx.hub.broadcast({"type": "settings", "settings": after})
    return after


# ---------- her memory: the user can look at it and delete. To add or change something, they tell her ----------
@app.get("/api/memory")
async def list_memory():
    return ctx.widget("memory")


@app.delete("/api/memory/{number}")
async def delete_memory(number: int):
    if not ctx.db.delete_fact(number):
        raise HTTPException(404, "There is no such line.")
    await ctx.hub.broadcast_widget("memory")
    return {"ok": True}


@app.delete("/api/memory")
async def forget_everything():
    ctx.db.clear_facts()
    await ctx.hub.broadcast_widget("memory")
    return {"ok": True}


# ---------- the conversation. The README describes the messages under "Another client" ----------
@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    if not origin_allowed(ws.headers.get("origin")):
        log.warning("rejected WebSocket from origin %s", ws.headers.get("origin"))
        await ws.close(code=1008)  # policy violation; before accept this is an HTTP 403
        return
    await ws.accept()
    ctx.speech.warm_soon()  # right away: the first question may come before the dashboard has finished loading
    ctx.mood.active()
    session, tasks = Session(ws, ctx), []
    try:
        await session.send({
            "type": "hello",
            "settings": get_settings(),
            "history": ctx.db.recent_messages(),
            "claude": ctx.claude_status(),
            "audio_rate": 24000,
        })
        await session.send(ctx.speech_status())  # as last seen: asking now would hold up the page while speech is away
        for name in ("memory", "friday"):
            await session.send({"type": "widget", "name": name, "data": ctx.widget(name)})
        ctx.hub.sessions.add(session)  # only after hello, so broadcasts never arrive first
        tasks = [asyncio.create_task(ctx.hub.watch_mood(session)),
                 asyncio.create_task(ctx.hub.check_speech())]  # it may have changed while no dashboard was open
        while True:
            message = await ws.receive()
            if message["type"] == "websocket.disconnect":
                break
            if message.get("bytes") is not None:
                await session.on_audio(message["bytes"])
            elif message.get("text") is not None:
                try:
                    await session.on_message(json.loads(message["text"]))
                except ValueError:
                    pass
    except WebSocketDisconnect:
        pass
    finally:
        ctx.hub.sessions.discard(session)
        for task in tasks[:1]:
            task.cancel()
        await session.close()


if STATIC_DIR.exists():
    app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="dashboard")
