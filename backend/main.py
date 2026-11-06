"""Kaira backend: WebSocket voice pipeline, REST settings, dashboard widgets, static dashboard."""

import asyncio
import datetime as dt
import json
import logging
import os
from contextlib import asynccontextmanager

from fastapi import Body, FastAPI, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles

import system_stats
import weather
from brain import Brain
from config import DATA_DIR, MODELS_URL, STATIC_DIR, WAKE_WORD, get_settings, update_settings
from db import DB
from listening import WakeWord
from session import Session
from speech import SpeechClient
from tools import build_tools

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("kaira")


class Hub:
    """Tracks connected dashboards and pushes widget updates to all of them."""

    def __init__(self, ctx: "Context"):
        self.ctx = ctx
        self.sessions: set[Session] = set()

    async def broadcast(self, msg: dict) -> None:
        await asyncio.gather(*(s.send(msg) for s in list(self.sessions)), return_exceptions=True)

    async def broadcast_widget(self, name: str) -> None:
        await self.broadcast({"type": "widget", "name": name, "data": await self.ctx.widget(name)})

    async def broadcast_claude(self) -> None:
        await self.broadcast({"type": "claude", **self.ctx.claude_status()})

    async def loop_system(self) -> None:
        while True:
            await asyncio.sleep(3)
            if self.sessions:
                await self.broadcast({"type": "widget", "name": "system", "data": system_stats.snapshot()})

    async def loop_reminders(self) -> None:
        """Every 10 s: announce reminders that came due. Waits until a dashboard is open, so none are lost."""
        while True:
            await asyncio.sleep(10)
            try:
                await self._check_reminders()
            except Exception:
                log.exception("reminder check failed")

    async def _check_reminders(self) -> None:
        live = [s for s in self.sessions if not s.closed]
        if not live:
            return
        now = dt.datetime.now()
        for r in self.ctx.db.due_reminders(now.isoformat(timespec="minutes")):
            due = dt.datetime.fromisoformat(r["due"])
            self.ctx.db.mark_notified(r["id"])
            if now - due > dt.timedelta(hours=12):
                continue  # too stale to announce; it stays in the list
            late = now - due > dt.timedelta(minutes=2)
            spoken = (f"Reminder from {due.strftime('%I:%M %p').lstrip('0')}: {r['text']}." if late
                      else f"Reminder: {r['text']}.")
            await self.broadcast({"type": "alert", "id": r["id"], "text": r["text"], "due": r["due"], "late": late})
            target = max(live, key=lambda s: s.connected_at)  # speak in the newest dashboard only
            asyncio.create_task(target.announce(spoken))
            log.info("announced reminder %s", r["id"])

    async def loop_weather(self) -> None:
        while True:
            await asyncio.sleep(900)
            if self.sessions:
                await self.broadcast_widget("weather")


class Context:
    def __init__(self):
        self.db = DB(DATA_DIR / "kaira.db")
        self.speech = SpeechClient(MODELS_URL)
        self.hub = Hub(self)
        server, names, labels = build_tools(self.db, self.hub.broadcast_widget)
        self.brain = Brain(server, names, labels)
        self.wake_error: str | None = None

    def make_wake_word(self) -> WakeWord | None:
        try:
            return WakeWord(WAKE_WORD)
        except Exception as e:
            self.wake_error = str(e)
            log.error("wake word unavailable: %s", e)
            return None

    def claude_status(self) -> dict:
        return {"ready": self.brain.ready, "error": self.brain.error, "model": self.brain.model}

    async def widget(self, name: str):
        if name == "system":
            return system_stats.snapshot()
        if name == "reminders":
            return self.db.list_reminders()
        if name == "weather":
            city = get_settings()["city"]
            if not city:
                return {"error": "Set your city in settings"}
            try:
                return await weather.get_weather(city)
            except Exception as e:
                return {"error": str(e)}
        return None


ctx: Context


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global ctx
    ctx = Context()
    tasks = [
        asyncio.create_task(ctx.brain.start()),
        asyncio.create_task(ctx.hub.loop_system()),
        asyncio.create_task(ctx.hub.loop_weather()),
        asyncio.create_task(ctx.hub.loop_reminders()),
    ]
    yield
    for t in tasks:
        t.cancel()


app = FastAPI(title="kaira", lifespan=lifespan)


@app.get("/api/health")
async def health():
    return {"ok": True, "models": await ctx.speech.health(), "claude": ctx.claude_status()}


@app.get("/api/settings")
async def read_settings():
    return get_settings()


@app.post("/api/settings")
async def write_settings(patch: dict = Body(...)):
    before = get_settings()
    after = update_settings(patch)
    await ctx.hub.broadcast({"type": "settings", "settings": after})
    if after["model"] != before["model"]:
        await ctx.brain.set_model(after["model"])
        await ctx.hub.broadcast_claude()
    if after["city"] != before["city"]:
        await ctx.hub.broadcast_widget("weather")
    return after


@app.delete("/api/reminders/{rid}")
async def delete_reminder(rid: int):
    ok = ctx.db.delete_reminder(rid)
    await ctx.hub.broadcast_widget("reminders")
    return {"ok": ok}


@app.post("/api/reminders/{rid}/done")
async def done_reminder(rid: int):
    ok = ctx.db.complete_reminder(rid)
    await ctx.hub.broadcast_widget("reminders")
    return {"ok": ok}


@app.post("/api/reminders/{rid}/snooze")
async def snooze_reminder(rid: int, minutes: int = 10):
    due = (dt.datetime.now() + dt.timedelta(minutes=min(max(minutes, 1), 24 * 60))).isoformat(timespec="minutes")
    ok = ctx.db.snooze_reminder(rid, due)
    await ctx.hub.broadcast_widget("reminders")
    return {"ok": ok, "due": due}


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    session = Session(ws, ctx)
    try:
        await session.send({
            "type": "hello",
            "settings": get_settings(),
            "voices": await ctx.speech.voices(),
            "history": ctx.db.recent_messages(),
            "claude": ctx.claude_status(),
            "models": await ctx.speech.health(),
            "wake_word": WAKE_WORD.replace("_", " "),
            "wake_ok": session.wake is not None,
            "audio_rate": 24000,
        })
        for name in ("system", "reminders", "weather"):
            await session.send({"type": "widget", "name": name, "data": await ctx.widget(name)})
        ctx.hub.sessions.add(session)  # only after hello, so broadcasts never arrive first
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
        await session.close()


if STATIC_DIR.exists():
    app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="dashboard")
