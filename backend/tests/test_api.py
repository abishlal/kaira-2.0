"""HTTP/WebSocket API, origin checks and the daily copy of the database."""

import asyncio
import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import main

GOOD = {"origin": "http://localhost:8765"}
EVIL = {"origin": "http://evil.example"}


@pytest.fixture(scope="module")
def client():
    with TestClient(main.app) as c:
        yield c


# ---------- origin checks ----------
def test_other_websites_cannot_change_settings(client):
    assert client.patch("/api/settings", json={"speed": 1.3}, headers=EVIL).status_code == 403
    assert client.patch("/api/settings", json={"speed": 1.3}, headers=GOOD).json()["speed"] == 1.3
    assert client.patch("/api/settings", json={"speed": 1.05}).status_code == 200  # scripts send no Origin


def test_other_websites_cannot_open_the_voice_socket(client):
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws", headers=EVIL) as ws:
            ws.receive_json()


def test_a_client_gets_hello_and_everything_it_shows(client):
    with client.websocket_connect("/ws", headers=GOOD) as ws:
        hello = ws.receive_json()
        assert hello["type"] == "hello" and hello["claude"]["ready"] is False
        assert set(hello["settings"]) == {"user_name", "voice", "speed", "barge_in"}
        assert ws.receive_json() == {"type": "speech", "ok": False, "voices": []}
        assert ws.receive_json() == {"type": "widget", "name": "memory", "data": {"facts": [], "most": 60}}
        assert ws.receive_json() == {"type": "widget", "name": "friday", "data": None}   # this Kaira has no desk
        assert ws.receive_json() == {"type": "mood", "value": "unwell"}   # and no login


def test_the_answer_is_there_when_the_phone_is_back(client, monkeypatch):
    go = []

    async def ask(_text, **_read):
        yield {"type": "text", "text": "It rains. "}
        while not go:
            await asyncio.sleep(0.01)
        yield {"type": "text", "text": "Take a coat."}
    monkeypatch.setattr(main.ctx.brain, "ask", ask)

    def lines(ws, wanted):
        while (message := ws.receive_json())["type"] != "transcript" or not wanted(message):
            pass
        return message["text"]
    with client.websocket_connect("/ws", headers=GOOD) as ws:
        ws.send_json({"type": "text", "text": "Do I need a coat?"})
        assert lines(ws, lambda m: m["role"] == "assistant") == "It rains."
    with client.websocket_connect("/ws", headers=GOOD) as ws:   # the connection broke and is back
        assert [m["text"] for m in ws.receive_json()["history"]] == ["Do I need a coat?"]
        go.append(True)
        assert lines(ws, lambda m: m["final"]) == "It rains. Take a coat."
    assert [m["text"] for m in main.ctx.db.recent_messages()] == ["Do I need a coat?", "It rains. Take a coat."]
    main.ctx.db.clear_messages()


def test_the_page_hears_when_claude_is_back(monkeypatch):
    """After one failed answer, it went on saying that Claude can't be reached, also while she was answering again."""
    monkeypatch.setattr(main, "MOOD_S", 0.01)
    brain = SimpleNamespace(ready=False, error="Could not start Claude Code", model="haiku")
    ctx = SimpleNamespace(brain=brain)
    ctx.claude_status = lambda: main.Context.claude_status(ctx)
    got = []

    class Page:
        closed = False

        async def show_mood(self):
            pass

        async def send(self, msg):
            got.append(msg)

    async def run():
        work = asyncio.create_task(main.Hub(ctx).watch_mood(page := Page()))
        await asyncio.sleep(0.05)
        assert got == []
        brain.ready, brain.error = True, None
        await asyncio.sleep(0.05)
        page.closed = True
        await work
    asyncio.run(run())
    assert got == [{"type": "claude", "ready": True, "error": None, "model": "haiku"}]


def test_speech_models_are_warmed_up_before_the_dashboard_has_loaded(client, monkeypatch):
    warmed = []
    monkeypatch.setattr(main.ctx.speech, "warm_soon", lambda: warmed.append(True))
    with client.websocket_connect("/ws", headers=GOOD) as ws:
        assert ws.receive_json()["type"] == "hello" and warmed


def test_the_page_opens_at_once_while_speech_is_away(client, monkeypatch):
    async def endless(*_, **__):
        await asyncio.sleep(30)
    monkeypatch.setattr(main.ctx.speech._http, "get", endless)
    start = time.monotonic()
    with client.websocket_connect("/ws", headers=GOOD) as ws:
        assert ws.receive_json()["type"] == "hello" and ws.receive_json()["type"] == "speech"
    assert time.monotonic() - start < 1
    assert client.get("/api/health").json()["ok"] and time.monotonic() - start < 4  # Docker's check gives up after 5


def test_speech_that_came_back_while_no_page_was_open_is_noticed_at_once(client, monkeypatch):
    async def there(*_, **__):
        return httpx.Response(200, json={"voices": ["ryan"]}, request=httpx.Request("GET", "http://models/voices"))
    monkeypatch.setattr(main.ctx.speech, "ok", False)
    monkeypatch.setattr(main.ctx.speech, "voices", [])
    monkeypatch.setattr(main.ctx.speech, "warm_soon", lambda: None)
    monkeypatch.setattr(main.ctx.speech._http, "get", there)
    start = time.monotonic()
    with client.websocket_connect("/ws", headers=GOOD) as ws:
        news = []
        while len(news) < 2:
            message = ws.receive_json()
            if message["type"] == "speech":
                news.append(message)
    assert [(n["ok"], n["voices"]) for n in news] == [(False, []), (True, ["ryan"])] and time.monotonic() - start < 3


def test_what_is_gone_answers_nothing(client):
    for path in ("briefing", "reminders/1/done", "notes", "connections", "memory"):
        assert client.post(f"/api/{path}", json={}, headers=GOOD).status_code in (404, 405)


# ---------- memory ----------
def test_the_list_can_be_looked_at_and_emptied(client):
    db = main.ctx.db
    first, second, _ = db.add_fact("Prefers tea"), db.add_fact("Has a sister called Anu"), db.add_fact("Likes rain")
    assert [f["text"] for f in client.get("/api/memory").json()["facts"]] == ["Prefers tea", "Has a sister called Anu", "Likes rain"]
    assert client.delete(f"/api/memory/{first}", headers=EVIL).status_code == client.delete("/api/memory", headers=EVIL).status_code == 403
    assert client.delete(f"/api/memory/{first}", headers=GOOD).status_code == 200
    assert client.delete(f"/api/memory/{first}", headers=GOOD).status_code == 404
    assert [f["id"] for f in db.list_facts()][0] == second
    db.add_message("user", "Hello")
    assert client.delete("/api/memory", headers=GOOD).json()["ok"] and db.list_facts() == []
    assert db.recent_messages()   # the conversation stays
    db.clear_messages()


# ---------- backups ----------
def test_daily_backup_is_written_once_and_pruned(db):
    from config import BACKUP_DIR
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    for day in range(1, 10):
        (BACKUP_DIR / f"kaira-2020-01-0{day}.db").write_bytes(b"old")
    fake = SimpleNamespace(db=db)
    name = main.Context.backup_now(fake)
    assert name and (BACKUP_DIR / name).stat().st_size > 0
    assert main.Context.backup_now(fake) is None  # already done today
    assert len(list(BACKUP_DIR.glob("kaira-*.db"))) == main.BACKUP_KEEP
    assert not list(BACKUP_DIR.glob("*.tmp"))
