"""When the morning briefing plays, what goes into it, and the scheduler in the hub."""

import asyncio
import datetime as dt
from types import SimpleNamespace

import briefing
import config
import main

D = dt.datetime
SAT = D(2026, 11, 7, 7, 30)  # Saturday
S = {"briefing_enabled": True, "briefing_time": "07:30", "briefing_days": [0, 1, 2, 3, 4, 5, 6]}


def test_plays_at_the_time_and_catches_up_until_noon():
    assert not briefing.is_due(S, SAT.replace(hour=7, minute=29), None)
    assert briefing.is_due(S, SAT, None)
    assert briefing.is_due(S, SAT.replace(hour=11, minute=59), None)
    assert not briefing.is_due(S, SAT.replace(hour=12), None)


def test_only_once_a_day_and_only_on_chosen_days():
    assert not briefing.is_due(S, SAT, "2026-11-07")
    assert briefing.is_due(S, SAT, "2026-11-06")
    assert not briefing.is_due({**S, "briefing_days": [0, 1, 2, 3, 4]}, SAT, None)
    assert not briefing.is_due({**S, "briefing_enabled": False}, SAT, None)


def test_late_briefing_time_gets_a_three_hour_window():
    s = {**S, "briefing_time": "13:00"}
    assert briefing.is_due(s, SAT.replace(hour=15, minute=59), None)
    assert not briefing.is_due(s, SAT.replace(hour=16), None)


def test_settings_validation():
    s = config.update_settings({"briefing_time": "7:05", "briefing_days": [6, 0, 0, 9]})
    assert s["briefing_time"] == "07:05" and s["briefing_days"] == [0, 6]
    assert config.update_settings({"briefing_time": "25:00"})["briefing_time"] == "07:05"


def test_gather_sorts_today_overdue_and_todos(db, monkeypatch):
    async def fake_weather(city):
        return {"place": "Chennai, India", "temp": 27, "condition": "partly cloudy",
                "days": [{"min": 24, "max": 31, "condition": "light rain", "rain_chance": 60}]}
    monkeypatch.setattr(briefing.weather, "get_weather", fake_weather)
    now = D(2026, 11, 7, 7, 30)
    db.add_reminder("Standup", "2026-11-07T10:00", "weekdays")
    db.add_reminder("Pay bill", "2026-11-05T18:00")
    db.add_reminder("Buy milk", None)
    db.add_reminder("Dentist", "2026-11-09T09:00")
    data = asyncio.run(briefing.gather(db, "Chennai", now))
    assert data["weather"]["today"] == "24 to 31°C, light rain" and data["weather"]["rain_chance"] == 60
    assert data["today"] == [{"text": "Standup", "time": "10:00", "passed": False, "repeat": "Weekdays"}]
    assert [o["text"] for o in data["overdue"]] == ["Pay bill"]
    assert data["todos"] == {"count": 1, "first": ["Buy milk"]}
    assert briefing.prompt(data).startswith("(Automatic morning briefing")


def test_gather_survives_weather_failure(db, monkeypatch):
    async def broken(city):
        raise ValueError("No city set.")
    monkeypatch.setattr(briefing.weather, "get_weather", broken)
    data = asyncio.run(briefing.gather(db, "", D(2026, 11, 7, 7, 30)))
    assert data["weather"] == {"unavailable": "No city set."}


class FakeSession:
    def __init__(self):
        self.closed, self.connected_at, self.sid, self.briefings = False, 1.0, 1, 0

    async def briefing(self):
        self.briefings += 1
        return True


def test_hub_plays_once_and_waits_for_a_dashboard(db):
    config.update_settings(S)
    hub = main.Hub(SimpleNamespace(db=db))

    async def run():
        assert not await hub.check_briefing(SAT)            # nobody listening: wait, don't use up today
        assert db.get_kv("briefing_last") is None
        s = FakeSession()
        hub.sessions.add(s)
        assert await hub.check_briefing(SAT.replace(hour=9))  # dashboard opened later in the morning
        await asyncio.sleep(0)
        assert not await hub.check_briefing(SAT.replace(hour=9, minute=1))
        return s

    session = asyncio.run(run())
    assert session.briefings == 1 and db.get_kv("briefing_last") == "2026-11-07"
