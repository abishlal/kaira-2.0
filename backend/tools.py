"""Kaira's in-process tools, exposed to Claude as an SDK MCP server named "kaira"."""

import datetime as dt
import json
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from claude_agent_sdk import create_sdk_mcp_server, tool

import briefing
import recurrence
import system_stats
import weather
from config import get_settings
from db import DB, FACT_CATEGORIES

SERVER = "kaira"
WEB_TOOLS = {"WebSearch", "WebFetch"}
MEMORY_WRITE_TOOLS = {"remember", "update_memory", "forget"}


@dataclass
class TurnState:
    """Per-turn facts the brain shares with the tools."""
    web_seen: bool = False  # Claude read web content during this turn

    def reset(self) -> None:
        self.web_seen = False


@dataclass
class Toolset:
    server: Any
    names: list[str]
    labels: dict[str, str]
    tools: dict[str, Any] = field(default_factory=dict)  # name -> SdkMcpTool (handlers are testable)


def _text(value) -> dict:
    return {"content": [{"type": "text", "text": value if isinstance(value, str) else json.dumps(value)}]}


def _err(message: str) -> dict:
    return {"content": [{"type": "text", "text": message}], "is_error": True}


WEB_GUARD = ("Not saved: this turn included web content, and memory can only change from the user's own words. "
             "Tell the user what you would save and ask them to confirm in their next message.")

_CATEGORY_SCHEMA = {"type": "string", "enum": list(FACT_CATEGORIES)}


def build_tools(db: DB, on_change: Callable[[str], Awaitable[None]], turn: TurnState) -> Toolset:

    @tool(
        "get_weather",
        "Current weather and a 3-day forecast. Uses the user's home city when no city is given.",
        {"type": "object", "properties": {"city": {"type": "string", "description": "City name"}}},
    )
    async def get_weather(args):
        city = (args.get("city") or get_settings()["city"]).strip()
        try:
            return _text(await weather.get_weather(city))
        except Exception as e:  # network or lookup failure, tell Claude in words
            return _err(str(e))

    @tool(
        "get_briefing",
        "Everything for a daily briefing in one call: today's weather, today's reminders with times, overdue "
        "reminders and open to-dos. Use it when the user says good morning or asks what's on today.",
        {},
    )
    async def get_briefing(_args):
        return _text(await briefing.gather(db, get_settings()["city"]))

    @tool("system_status", "CPU, memory, disk and uptime of the machine Kaira runs on (the Docker VM).", {})
    async def system_status(_args):
        return _text(system_stats.snapshot())

    # ---------- reminders ----------
    @tool(
        "add_reminder",
        "Save a reminder, alarm or to-do. With 'due' (ISO 8601 local time like 2026-11-07T09:00), Kaira chimes and "
        "says it out loud at that time while the dashboard is open. Without 'due' it's just a to-do item. "
        "For 'in N minutes', add N minutes to the current time. For repeating reminders set 'repeat' and set 'due' "
        "to the FIRST occurrence: daily, weekdays, weekends, weekly:mon,thu (chosen weekdays) or monthly "
        "(same day each month as 'due'; the 31st falls back to the month's last day).",
        {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "due": {"type": "string"},
                "repeat": {"type": "string", "description": "daily | weekdays | weekends | weekly:mon,thu | monthly"},
            },
            "required": ["text"],
        },
    )
    async def add_reminder(args):
        text = str(args.get("text", "")).strip()
        if not text:
            return _err("Reminder text is empty.")
        due = args.get("due") or None
        if due:
            try:
                due = dt.datetime.fromisoformat(due).isoformat(timespec="minutes")
            except ValueError:
                return _err("due must be ISO 8601, for example 2026-11-07T09:00")
        try:
            repeat = recurrence.normalize(args.get("repeat"), dt.datetime.fromisoformat(due or "2000-01-01"))
        except ValueError as e:
            return _err(f"{e}. Use daily, weekdays, weekends, weekly:mon,thu or monthly.")
        if repeat and not due:
            return _err("A repeating reminder needs a time: set 'due' to the first occurrence.")
        rid = db.add_reminder(text, due, repeat)
        await on_change("reminders")
        return _text({"id": rid, "text": text, "due": due, "repeat": recurrence.describe(repeat)})

    @tool("list_reminders", "List the user's open reminders, including repeating ones and their next time.", {})
    async def list_reminders(_args):
        return _text(db.list_reminders())

    @tool(
        "complete_reminder",
        "Mark a reminder as done by its id (get ids from list_reminders). For a repeating reminder this only "
        "finishes the current occurrence and moves it to the next time; use stop_reminder to end it for good.",
        {"type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id"]},
    )
    async def complete_reminder(args):
        rid = int(args["id"])
        ok = db.complete_reminder(rid)
        await on_change("reminders")
        if not ok:
            return _text("No open reminder with that id.")
        r = db.get_reminder(rid)
        return _text(f"Done. Next time: {r['due']}." if r and r["repeat"] else "Done.")

    @tool(
        "stop_reminder",
        "End a reminder for good, including all future occurrences of a repeating one.",
        {"type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id"]},
    )
    async def stop_reminder(args):
        ok = db.stop_reminder(int(args["id"]))
        await on_change("reminders")
        return _text("Stopped." if ok else "No open reminder with that id.")

    # ---------- long-term memory ----------
    @tool(
        "remember",
        "Save a NEW lasting fact about the user (identity, work, preferences, people, routines). Write it as a short "
        "standalone sentence, e.g. 'Prefers Celsius'. If a similar fact exists, this does not save and returns it: "
        "then call update_memory on that id instead, or call remember again with force=true only if both facts are "
        "true at once.",
        {
            "type": "object",
            "properties": {
                "fact": {"type": "string"},
                "category": _CATEGORY_SCHEMA,
                "force": {"type": "boolean", "description": "Save even though a similar fact exists"},
            },
            "required": ["fact", "category"],
        },
    )
    async def remember(args):
        if turn.web_seen:
            return _err(WEB_GUARD)
        fact = " ".join(str(args.get("fact", "")).split())
        if not fact:
            return _err("Fact is empty.")
        similar = db.similar_facts(fact)
        if similar and similar[0][0] >= 0.92:
            return _text(f"Already saved as #{similar[0][1]['id']}: {similar[0][1]['text']}")
        if similar and not args.get("force"):
            matches = [{"id": f["id"], "text": f["text"], "similarity": r} for r, f in similar[:3]]
            return _text({"saved": False, "reason": "similar facts exist", "similar": matches,
                          "next": "update_memory(id) if this replaces one, else remember with force=true"})
        fid = db.add_fact(fact, str(args.get("category", "other")))
        await on_change("memory")
        return _text({"saved": True, "id": fid})

    @tool(
        "update_memory",
        "Correct or replace a saved fact by id, e.g. when the user moved city or changed a preference.",
        {
            "type": "object",
            "properties": {"id": {"type": "integer"}, "fact": {"type": "string"}, "category": _CATEGORY_SCHEMA},
            "required": ["id", "fact"],
        },
    )
    async def update_memory(args):
        if turn.web_seen:
            return _err(WEB_GUARD)
        ok = db.update_fact(int(args["id"]), str(args.get("fact", "")), args.get("category"))
        if ok:
            await on_change("memory")
        return _text("Updated." if ok else "No fact with that id.")

    @tool(
        "forget",
        "Delete a saved fact by id when the user asks you to forget it or it is no longer true.",
        {"type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id"]},
    )
    async def forget(args):
        if turn.web_seen:
            return _err(WEB_GUARD)
        ok = db.delete_fact(int(args["id"]))
        if ok:
            await on_change("memory")
        return _text("Forgotten." if ok else "No fact with that id.")

    @tool(
        "recall",
        "Search saved facts about the user by keywords. Your instructions already list all facts; use this to "
        "double-check before saying you don't know something.",
        {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
    )
    async def recall(args):
        return _text(db.search_facts(str(args.get("query", ""))))

    all_tools = [get_weather, get_briefing, system_status, add_reminder, list_reminders, complete_reminder, stop_reminder,
                 remember, update_memory, forget, recall]
    server = create_sdk_mcp_server(name=SERVER, version="1.1.0", tools=all_tools)
    labels = {
        "get_weather": "Checking the weather",
        "get_briefing": "Preparing your briefing",
        "system_status": "Reading system stats",
        "add_reminder": "Saving a reminder",
        "list_reminders": "Looking at reminders",
        "complete_reminder": "Updating reminders",
        "stop_reminder": "Stopping a reminder",
        "remember": "Saving to memory",
        "update_memory": "Updating memory",
        "forget": "Forgetting",
        "recall": "Checking memory",
    }
    return Toolset(
        server=server,
        names=[f"mcp__{SERVER}__{t.name}" for t in all_tools],
        labels={**{f"mcp__{SERVER}__{k}": v for k, v in labels.items()},
                "WebSearch": "Searching the web", "WebFetch": "Reading a web page"},
        tools={t.name: t for t in all_tools},
    )
