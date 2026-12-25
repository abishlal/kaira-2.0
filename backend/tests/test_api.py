"""HTTP/WebSocket API, origin checks, reminder delivery and backups."""

import asyncio
import datetime as dt
import time
from types import SimpleNamespace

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
    assert client.post("/api/settings", json={"mode": "ptt"}, headers=EVIL).status_code == 403
    assert client.post("/api/settings", json={"mode": "ptt"}, headers=GOOD).json()["mode"] == "ptt"
    assert client.post("/api/settings", json={"mode": "wake"}).status_code == 200  # scripts send no Origin


def test_other_websites_cannot_open_the_voice_socket(client):
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws", headers=EVIL) as ws:
            ws.receive_json()


def test_dashboard_socket_gets_hello_and_widgets(client):
    with client.websocket_connect("/ws", headers=GOOD) as ws:
        hello = ws.receive_json()
        assert hello["type"] == "hello" and "settings" in hello and hello["claude"]["ready"] is False
        widgets = {ws.receive_json()["name"] for _ in range(4)}
        assert widgets == {"system", "reminders", "weather", "memory"}


def test_speech_models_are_warmed_up_before_the_dashboard_has_loaded(client, monkeypatch):
    warmed = []
    monkeypatch.setattr(main.ctx.speech, "warm_soon", lambda: warmed.append(True))
    with client.websocket_connect("/ws", headers=GOOD) as ws:
        assert ws.receive_json()["type"] == "hello" and warmed


# ---------- memory API ----------
def test_memory_crud(client):
    fact = client.post("/api/memory", json={"text": "Prefers tea", "category": "preferences"}, headers=GOOD).json()
    assert fact["source"] == "dashboard"
    edited = client.patch(f"/api/memory/{fact['id']}", json={"text": "Prefers coffee"}, headers=GOOD).json()
    assert edited["text"] == "Prefers coffee" and edited["category"] == "preferences"
    assert any(f["id"] == fact["id"] for f in client.get("/api/memory").json()["facts"])
    assert client.delete(f"/api/memory/{fact['id']}", headers=GOOD).status_code == 200
    assert client.delete(f"/api/memory/{fact['id']}", headers=GOOD).status_code == 404
    assert client.post("/api/memory", json={"text": ""}, headers=GOOD).status_code == 422
    assert client.post("/api/memory", json={"text": "x"}, headers=EVIL).status_code == 403


# ---------- reminder delivery ----------
class FakeSession:
    def __init__(self):
        self.closed = False
        self.connected_at = time.monotonic()
        self.sent, self.spoken = [], []

    async def send(self, msg):
        self.sent.append(msg)

    async def announce(self, text):
        self.spoken.append(text)
        return True


def run_check(hub):
    async def go():
        await hub.check_reminders()
        await asyncio.sleep(0)  # let the announce task run
    asyncio.run(go())


def fake_ctx(db):
    async def widget(name):
        return db.list_reminders() if name == "reminders" else None
    return SimpleNamespace(db=db, widget=widget)


def make_hub(db):
    hub = main.Hub(fake_ctx(db))
    session = FakeSession()
    hub.sessions.add(session)
    return hub, session


def due_in(minutes):
    return (dt.datetime.now() + dt.timedelta(minutes=minutes)).isoformat(timespec="minutes")


def test_reminder_waits_for_confirmation_and_resends(db, monkeypatch):
    hub, session = make_hub(db)
    rid = db.add_reminder("Take tablets", due_in(-1))
    run_check(hub)
    assert [m["id"] for m in session.sent] == [rid] and session.spoken == ["Reminder: Take tablets."]

    run_check(hub)  # not confirmed yet, but too soon to resend
    assert len(session.sent) == 1

    monkeypatch.setattr(main, "ALERT_RESEND_S", 0)
    run_check(hub)  # still not confirmed: banner again, no second announcement
    assert len(session.sent) == 2 and len(session.spoken) == 1

    asyncio.run(hub.ack_alert(rid))
    assert db.due_reminders(due_in(1)) == []
    run_check(hub)
    assert len(session.sent) == 2


def test_repeating_reminder_alert_moves_to_tomorrow(db):
    hub, session = make_hub(db)
    rid = db.add_reminder("Tablets", due_in(-1), "daily")
    run_check(hub)
    asyncio.run(hub.ack_alert(rid))
    nxt = db.get_reminder(rid)
    assert not nxt["done"] and nxt["due"][:10] == (dt.date.today() + dt.timedelta(days=1)).isoformat()
    assert {m.get("name") for m in session.sent} >= {"reminders"}  # the widget shows the new time


def test_banner_done_for_repeating_reminder_keeps_tomorrow(client):
    rid = main.ctx.db.add_reminder("Tablets", due_in(-1), "daily")
    first = main.ctx.db.get_reminder(rid)["due"]
    main.ctx.db.alert_delivered(rid)
    tomorrow = main.ctx.db.get_reminder(rid)["due"]
    assert client.post(f"/api/reminders/{rid}/done?occurrence={first}", headers=GOOD).json()["ok"]
    assert main.ctx.db.get_reminder(rid)["due"] == tomorrow
    client.delete(f"/api/reminders/{rid}", headers=GOOD)


def test_play_briefing_needs_an_open_dashboard(client):
    assert client.post("/api/briefing", headers=GOOD).status_code == 409
    assert client.post("/api/briefing", headers=EVIL).status_code == 403


def test_reminder_without_dashboard_stays_pending(db):
    hub = main.Hub(fake_ctx(db))
    rid = db.add_reminder("Call Mom", due_in(-1))
    run_check(hub)
    assert [r["id"] for r in db.due_reminders(due_in(1))] == [rid]


def test_late_and_stale_reminders(db):
    hub, session = make_hub(db)
    db.add_reminder("Late one", due_in(-30))
    stale = db.add_reminder("Ancient", due_in(-60 * 24))
    future = db.add_reminder("Later", due_in(30))
    run_check(hub)
    assert session.spoken[0].startswith("Reminder from ")
    assert [m["text"] for m in session.sent] == ["Late one"]
    pending = {r["id"] for r in db.due_reminders(due_in(60))}
    assert stale not in pending and future in pending


def test_snooze_resets_delivery(db, client):
    hub = main.ctx.hub
    rid = main.ctx.db.add_reminder("Stretch", due_in(-1))
    hub._alerts_sent[rid] = time.monotonic()
    r = client.post(f"/api/reminders/{rid}/snooze?minutes=10", headers=GOOD).json()
    assert r["ok"] and rid not in hub._alerts_sent
    client.delete(f"/api/reminders/{rid}", headers=GOOD)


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
