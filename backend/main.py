"""Kaira backend: WebSocket voice pipeline, REST API, dashboard widgets, static dashboard."""

import asyncio
import datetime as dt
import json
import logging
import os
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import briefing
import config
import system_stats
import weather
from brain import Brain
from config import BACKUP_DIR, DATA_DIR, MODELS_URL, STATIC_DIR, WAKE_WORD, get_settings, update_settings
from db import DB, FACT_CATEGORIES
from listening import WakeWord
from security import OriginGuard, origin_allowed
from session import Session
from speech import SpeechClient
from tools import TurnState, build_tools

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("kaira")

ALERT_RESEND_S = 60      # resend an alert that no dashboard confirmed
ALERT_MAX_LATE = dt.timedelta(hours=12)
BACKUP_KEEP = 7
KEEP_WARM_S = 60         # with a dashboard open, don't let the speech models sit idle longer than this


class Hub:
    """Tracks connected dashboards, pushes widget updates, and delivers reminder alerts."""

    def __init__(self, ctx: "Context"):
        self.ctx = ctx
        self.sessions: set[Session] = set()
        self._alerts_sent: dict[int, float] = {}  # reminder id -> monotonic time last sent (awaiting ack)
        self._briefing_task: asyncio.Task | None = None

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

    async def loop_keep_warm(self) -> None:
        while True:
            await asyncio.sleep(3)
            if self.sessions and all(s.state == "idle" for s in self.sessions):
                await self.ctx.speech.warm(idle_s=KEEP_WARM_S)

    async def loop_weather(self) -> None:
        while True:
            await asyncio.sleep(900)
            if self.sessions:
                await self.broadcast_widget("weather")

    # ---------- reminders ----------
    async def loop_reminders(self) -> None:
        """Every 5 s: send due reminders (they stay pending until a dashboard confirms the alert),
        then check whether the morning briefing is due."""
        while True:
            await asyncio.sleep(5)
            try:
                await self.check_reminders()
            except Exception:
                log.exception("reminder check failed")
            try:
                await self.check_briefing()
            except Exception:
                log.exception("briefing check failed")

    # ---------- morning briefing ----------
    def _newest_session(self) -> Session | None:
        live = [s for s in self.sessions if not s.closed]
        return max(live, key=lambda s: s.connected_at) if live else None

    async def check_briefing(self, now: dt.datetime | None = None) -> bool:
        now = now or dt.datetime.now()
        if self._newest_session() is None:
            return False  # catch up when the dashboard opens, within the morning window
        if not briefing.is_due(get_settings(), now, self.ctx.db.get_kv("briefing_last")):
            return False
        return await self.start_briefing(now)

    async def start_briefing(self, now: dt.datetime | None = None) -> bool:
        target = self._newest_session()
        if target is None or (self._briefing_task and not self._briefing_task.done()):
            return False
        # Mark today first so a slow or interrupted briefing never repeats; "play now" also counts for today.
        self.ctx.db.set_kv("briefing_last", (now or dt.datetime.now()).date().isoformat())
        log.info("morning briefing started in session %s", target.sid)
        self._briefing_task = asyncio.create_task(target.briefing())
        return True

    async def check_reminders(self) -> None:
        live = [s for s in self.sessions if not s.closed]
        if not live:
            return
        now = dt.datetime.now()
        for r in self.ctx.db.due_reminders(now.isoformat(timespec="minutes")):
            rid, due = r["id"], dt.datetime.fromisoformat(r["due"])
            if now - due > ALERT_MAX_LATE:
                # Too stale to announce. A one-off stays in the list; a repeating one skips to its next time.
                self.ctx.db.alert_delivered(rid)
                self._alerts_sent.pop(rid, None)
                if self.ctx.db.get_reminder(rid)["repeat"]:
                    await self.broadcast_widget("reminders")  # its next time changed
                continue
            last = self._alerts_sent.get(rid)
            if last is not None and time.monotonic() - last < ALERT_RESEND_S:
                continue
            late = now - due > dt.timedelta(minutes=2)
            await self.broadcast({"type": "alert", "id": rid, "text": r["text"], "due": r["due"], "late": late})
            if last is None:  # speak only the first time; resends just show the banner again
                spoken = (f"Reminder from {due.strftime('%I:%M %p').lstrip('0')}: {r['text']}." if late
                          else f"Reminder: {r['text']}.")
                target = max(live, key=lambda s: s.connected_at)  # speak in the newest dashboard only
                asyncio.create_task(target.announce(spoken))
                log.info("reminder %s sent", rid)
            else:
                log.warning("reminder %s not confirmed, resending", rid)
            self._alerts_sent[rid] = time.monotonic()

    async def ack_alert(self, rid: int) -> None:
        if rid in self._alerts_sent:
            self.ctx.db.alert_delivered(rid)  # a repeating reminder moves on to its next time here
            del self._alerts_sent[rid]
            log.info("reminder %s confirmed by dashboard", rid)
            if self.ctx.db.get_reminder(rid)["repeat"]:
                await self.broadcast_widget("reminders")

    def forget_alert(self, rid: int) -> None:
        self._alerts_sent.pop(rid, None)

    # ---------- backups ----------
    async def loop_backups(self) -> None:
        await asyncio.sleep(30)
        while True:
            try:
                await asyncio.to_thread(self.ctx.backup_now)
            except Exception:
                log.exception("backup failed")
            await asyncio.sleep(6 * 3600)  # checks 4x a day; writes at most one file per day


class Context:
    def __init__(self):
        self.db = DB(DATA_DIR / "kaira.db")
        config.init(self.db)
        self.speech = SpeechClient(MODELS_URL)
        self.hub = Hub(self)
        self.turn = TurnState()
        self.tools = build_tools(self.db, self.hub.broadcast_widget, self.turn)
        self.brain = Brain(self.tools, self.db, self.turn)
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

    async def widget(self, name: str):
        if name == "system":
            return system_stats.snapshot()
        if name == "reminders":
            return self.db.list_reminders()
        if name == "memory":
            return self.db.list_facts()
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
        asyncio.create_task(ctx.hub.loop_keep_warm()),
        asyncio.create_task(ctx.hub.loop_weather()),
        asyncio.create_task(ctx.hub.loop_reminders()),
        asyncio.create_task(ctx.hub.loop_backups()),
    ]
    yield
    for t in tasks:
        t.cancel()


app = FastAPI(title="kaira", lifespan=lifespan)
app.add_middleware(OriginGuard)


@app.get("/api/health")
async def health():
    return {"ok": True, "models": await ctx.speech.health(), "claude": ctx.claude_status(),
            "recoveries": ctx.brain.recoveries}


# ---------- settings ----------
@app.get("/api/settings")
async def read_settings():
    return get_settings()


@app.post("/api/settings")
async def write_settings(patch: dict):
    before = get_settings()
    after = update_settings(patch)
    await ctx.hub.broadcast({"type": "settings", "settings": after})
    if after["model"] != before["model"]:
        await ctx.brain.set_model(after["model"])
        await ctx.hub.broadcast_claude()
    if after["city"] != before["city"]:
        await ctx.hub.broadcast_widget("weather")
    return after


# ---------- morning briefing ----------
@app.post("/api/briefing")
async def play_briefing():
    """Play the briefing now in the newest open dashboard."""
    ok = await ctx.hub.start_briefing()
    if not ok:
        raise HTTPException(409, "No open dashboard, or a briefing is already playing.")
    return {"ok": True}


# ---------- reminders ----------
@app.delete("/api/reminders/{rid}")
async def delete_reminder(rid: int):
    ok = ctx.db.delete_reminder(rid)
    ctx.hub.forget_alert(rid)
    await ctx.hub.broadcast_widget("reminders")
    return {"ok": ok}


@app.post("/api/reminders/{rid}/done")
async def done_reminder(rid: int, occurrence: str | None = None):
    ok = ctx.db.complete_reminder(rid, occurrence)
    ctx.hub.forget_alert(rid)
    await ctx.hub.broadcast_widget("reminders")
    return {"ok": ok}


@app.post("/api/reminders/{rid}/snooze")
async def snooze_reminder(rid: int, minutes: int = 10):
    due = (dt.datetime.now() + dt.timedelta(minutes=min(max(minutes, 1), 24 * 60))).isoformat(timespec="minutes")
    ok = ctx.db.snooze_reminder(rid, due)
    ctx.hub.forget_alert(rid)
    await ctx.hub.broadcast_widget("reminders")
    return {"ok": ok, "due": due}


# ---------- memory ----------
class FactIn(BaseModel):
    text: str = Field(min_length=1, max_length=500)
    category: str = "other"


class FactPatch(BaseModel):
    text: str | None = Field(default=None, max_length=500)
    category: str | None = None


@app.get("/api/memory")
async def list_memory():
    return {"facts": ctx.db.list_facts(), "categories": list(FACT_CATEGORIES)}


@app.post("/api/memory")
async def add_memory(body: FactIn):
    fid = ctx.db.add_fact(body.text, body.category, source="dashboard")
    await ctx.hub.broadcast_widget("memory")
    return ctx.db.get_fact(fid)


@app.patch("/api/memory/{fid}")
async def edit_memory(fid: int, body: FactPatch):
    if not ctx.db.update_fact(fid, body.text, body.category):
        raise HTTPException(404, "no such fact")
    await ctx.hub.broadcast_widget("memory")
    return ctx.db.get_fact(fid)


@app.delete("/api/memory/{fid}")
async def delete_memory(fid: int):
    if not ctx.db.delete_fact(fid):
        raise HTTPException(404, "no such fact")
    await ctx.hub.broadcast_widget("memory")
    return {"ok": True}


# ---------- voice ----------
@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    if not origin_allowed(ws.headers.get("origin")):
        log.warning("rejected WebSocket from origin %s", ws.headers.get("origin"))
        await ws.close(code=1008)  # policy violation; before accept this is an HTTP 403
        return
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
        for name in ("system", "reminders", "weather", "memory"):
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
