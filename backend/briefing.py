"""Morning briefing: what to say (weather, today's reminders, overdue ones) and when to say it."""

import datetime as dt
import json

import weather
from db import DB

CATCH_UP_UNTIL = dt.time(12, 0)        # a missed morning briefing still plays when the dashboard opens before noon
MIN_CATCH_UP = dt.timedelta(hours=3)   # ...and at least 3 h after a late briefing time

PROMPT = (
    "(Automatic morning briefing; the user did not say anything. Greet them by name if you know it, then brief "
    "them in at most five short spoken sentences: today's weather, then today's reminders with their times, then "
    "anything overdue. If there's nothing on today, say so in a few words. Everything you need is below, so don't "
    "call tools. Don't read the data back literally.)\n"
)


async def gather(db: DB, city: str, now: dt.datetime | None = None) -> dict:
    now = now or dt.datetime.now()
    today = now.date().isoformat()
    data: dict = {"now": now.isoformat(timespec="minutes"), "weekday": now.strftime("%A")}
    try:
        w = await weather.get_weather(city)
        day = w["days"][0] if w.get("days") else {}
        data["weather"] = {"place": w["place"], "now": f"{w['temp']}°C, {w['condition']}",
                           "today": f"{day.get('min')} to {day.get('max')}°C, {day.get('condition')}",
                           "rain_chance": day.get("rain_chance")}
    except Exception as e:
        data["weather"] = {"unavailable": str(e)}
    open_items = db.list_reminders()
    data["today"] = [{"text": r["text"], "time": r["due"][11:16], "passed": r["due"] < data["now"],
                      "repeat": r["repeat_label"]}
                     for r in open_items if r["due"] and r["due"][:10] == today]
    data["overdue"] = [{"text": r["text"], "was_due": r["due"]}
                       for r in open_items if r["due"] and r["due"][:10] < today]
    todos = [r["text"] for r in open_items if not r["due"]]
    data["todos"] = {"count": len(todos), "first": todos[:3]}
    return data


def prompt(data: dict) -> str:
    return PROMPT + json.dumps(data, ensure_ascii=False)


def is_due(settings: dict, now: dt.datetime, last_date: str | None) -> bool:
    """True when today's scheduled briefing should play now (on time, or catching up later in the morning)."""
    if not settings.get("briefing_enabled") or last_date == now.date().isoformat():
        return False
    if now.weekday() not in settings.get("briefing_days", []):
        return False
    hh, mm = map(int, settings.get("briefing_time", "07:30").split(":"))
    start = dt.datetime.combine(now.date(), dt.time(hh, mm))
    end = max(dt.datetime.combine(now.date(), CATCH_UP_UNTIL), start + MIN_CATCH_UP)
    return start <= now < end
