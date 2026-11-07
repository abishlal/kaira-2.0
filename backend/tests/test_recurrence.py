"""Repeat rules and how repeating reminders move through alerts, snoozes and Done."""

import asyncio
import datetime as dt
import json

import pytest

import recurrence
from tools import TurnState, build_tools

D = dt.datetime
MON_9 = D(2026, 11, 2, 9, 0)  # Monday


# ---------- rules ----------
@pytest.mark.parametrize("raw,canonical", [
    ("daily", "daily"), ("every day", "daily"), ("Weekdays", "weekdays"), ("every weekend", "weekends"),
    ("weekly", "weekly:mon"), ("monday and thursday", "weekly:mon,thu"), ("thu, mon", "weekly:mon,thu"),
    ("weekly:fri", "weekly:fri"), ("monthly", "monthly:2"), ("monthly:31", "monthly:31"), ("none", None), (None, None),
])
def test_normalize(raw, canonical):
    assert recurrence.normalize(raw, MON_9) == canonical


def test_normalize_rejects_nonsense():
    with pytest.raises(ValueError):
        recurrence.normalize("fortnightly-ish", MON_9)


def nxt(rule, scheduled, now):
    return recurrence.next_after(rule, scheduled, now)


def test_daily_and_weekdays():
    assert nxt("daily", MON_9, MON_9) == D(2026, 11, 3, 9, 0)
    fri = D(2026, 11, 6, 9, 0)
    assert nxt("weekdays", fri, fri) == D(2026, 11, 9, 9, 0)        # skips the weekend
    assert nxt("weekends", fri, fri) == D(2026, 11, 7, 9, 0)


def test_chosen_weekdays():
    assert nxt("weekly:mon,thu", MON_9, MON_9) == D(2026, 11, 5, 9, 0)
    assert nxt("weekly:mon,thu", D(2026, 11, 5, 9, 0), D(2026, 11, 5, 9, 0)) == D(2026, 11, 9, 9, 0)


def test_monthly_31st_falls_back_to_last_day():
    jan31 = D(2026, 1, 31, 8, 0)
    feb = nxt("monthly:31", jan31, jan31)
    assert feb == D(2026, 2, 28, 8, 0)
    assert nxt("monthly:31", feb, feb) == D(2026, 3, 31, 8, 0)      # back to the 31st, not stuck on the 28th


def test_missed_days_are_skipped_not_replayed():
    week_later = D(2026, 11, 9, 12, 0)
    assert nxt("daily", MON_9, week_later) == D(2026, 11, 10, 9, 0)


def test_describe():
    assert recurrence.describe("weekly:mon,thu") == "Every Mon, Thu"
    assert recurrence.describe("monthly:1") == "Monthly on the 1st"
    assert recurrence.describe("monthly:22") == "Monthly on the 22nd"
    assert recurrence.describe(None) is None


# ---------- lifecycle in the database ----------
def iso(d):
    return d.isoformat(timespec="minutes")


def test_delivered_alert_moves_to_next_occurrence(db):
    past = dt.datetime.now().replace(second=0, microsecond=0) - dt.timedelta(minutes=1)
    rid = db.add_reminder("Tablets", iso(past), "daily")
    db.alert_delivered(rid)
    r = db.get_reminder(rid)
    assert r["due"] == iso(past + dt.timedelta(days=1)) and r["scheduled"] == r["due"]
    assert not r["done"] and not r["notified"]


def test_snooze_does_not_shift_the_series(db):
    past = dt.datetime.now().replace(second=0, microsecond=0) - dt.timedelta(minutes=1)
    tomorrow = iso(past + dt.timedelta(days=1))
    rid = db.add_reminder("Tablets", iso(past), "daily")
    db.alert_delivered(rid)                                   # alert shown -> series moves to tomorrow
    db.snooze_reminder(rid, iso(past + dt.timedelta(minutes=10)))
    r = db.get_reminder(rid)
    assert r["due"] != tomorrow and r["scheduled"] == tomorrow
    db.alert_delivered(rid)                                   # the snooze fired and was shown
    assert db.get_reminder(rid)["due"] == tomorrow            # back to the normal time, not "tomorrow + 10 min"


def test_done_on_banner_does_not_skip_tomorrow(db):
    past = dt.datetime.now().replace(second=0, microsecond=0) - dt.timedelta(minutes=1)
    rid = db.add_reminder("Tablets", iso(past), "daily")
    db.alert_delivered(rid)
    assert db.complete_reminder(rid, occurrence=iso(past))
    assert db.get_reminder(rid)["due"] == iso(past + dt.timedelta(days=1))


def test_ticking_off_early_skips_the_upcoming_one(db):
    later = dt.datetime.now().replace(second=0, microsecond=0) + dt.timedelta(hours=2)
    rid = db.add_reminder("Tablets", iso(later), "daily")
    assert db.complete_reminder(rid)                          # from the widget, before it fired
    assert db.get_reminder(rid)["due"] == iso(later + dt.timedelta(days=1))


def test_stop_ends_the_series_and_one_offs_still_finish(db):
    later = dt.datetime.now() + dt.timedelta(hours=2)
    series = db.add_reminder("Standup", iso(later), "weekdays")
    once = db.add_reminder("Call Mom", iso(later))
    assert db.stop_reminder(series)
    assert db.complete_reminder(once)
    assert db.list_reminders() == []


def test_repeat_needs_a_time(db):
    with pytest.raises(ValueError):
        db.add_reminder("Floss", None, "daily")


# ---------- tools ----------
def call(ts, name, args):
    out = asyncio.run(ts.tools[name].handler(args))
    text = out["content"][0]["text"]
    try:
        return json.loads(text), out.get("is_error", False)
    except ValueError:
        return text, out.get("is_error", False)


def test_tools_add_complete_stop(db, recorder):
    ts = build_tools(db, recorder, TurnState())
    first = iso(dt.datetime.now() + dt.timedelta(hours=1))
    out, err = call(ts, "add_reminder", {"text": "Standup", "due": first, "repeat": "weekdays"})
    assert not err and out["repeat"] == "Weekdays"
    listed = db.list_reminders()[0]
    assert listed["repeat"] == "weekdays" and listed["repeat_label"] == "Weekdays"
    out, _ = call(ts, "complete_reminder", {"id": out["id"]})
    assert out.startswith("Done. Next time:")
    out, _ = call(ts, "stop_reminder", {"id": listed["id"]})
    assert out == "Stopped." and db.list_reminders() == []


def test_tool_rejects_bad_repeat_and_missing_time(db, recorder):
    ts = build_tools(db, recorder, TurnState())
    _, err = call(ts, "add_reminder", {"text": "x", "due": "2026-11-07T09:00", "repeat": "sometimes"})
    assert err
    out, err = call(ts, "add_reminder", {"text": "x", "repeat": "daily"})
    assert err and "needs a time" in out
    assert db.list_reminders() == []
