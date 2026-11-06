"""Kaira's in-process tools, exposed to Claude as an SDK MCP server named "kaira"."""

import datetime as dt
import json
from typing import Awaitable, Callable

from claude_agent_sdk import create_sdk_mcp_server, tool

import system_stats
import weather
from config import MEMORY_FILE, get_settings
from db import DB

SERVER = "kaira"


def _text(value) -> dict:
    return {"content": [{"type": "text", "text": value if isinstance(value, str) else json.dumps(value)}]}


def _err(message: str) -> dict:
    return {"content": [{"type": "text", "text": message}], "is_error": True}


def build_tools(db: DB, on_change: Callable[[str], Awaitable[None]]):
    """Returns (mcp_server_config, allowed_tool_names, labels)."""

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

    @tool("system_status", "CPU, memory, disk and uptime of the machine Kaira runs on (the Docker VM).", {})
    async def system_status(_args):
        return _text(system_stats.snapshot())

    @tool(
        "add_reminder",
        "Save a reminder, alarm or to-do. With 'due' (ISO 8601 local time like 2026-11-07T09:00), Kaira chimes and "
        "says it out loud at that time while the dashboard is open. Without 'due' it's just a to-do item. "
        "For 'in N minutes', add N minutes to the current time.",
        {
            "type": "object",
            "properties": {"text": {"type": "string"}, "due": {"type": "string"}},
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
        rid = db.add_reminder(text, due)
        await on_change("reminders")
        return _text({"id": rid, "text": text, "due": due})

    @tool("list_reminders", "List the user's open reminders.", {})
    async def list_reminders(_args):
        return _text(db.list_reminders())

    @tool(
        "complete_reminder",
        "Mark a reminder as done by its id (get ids from list_reminders).",
        {"type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id"]},
    )
    async def complete_reminder(args):
        ok = db.complete_reminder(int(args["id"]))
        await on_change("reminders")
        return _text("Done." if ok else "No open reminder with that id.")

    @tool(
        "remember",
        "Save a lasting fact about the user (preferences, people, routines) to long-term memory.",
        {"type": "object", "properties": {"fact": {"type": "string"}}, "required": ["fact"]},
    )
    async def remember(args):
        fact = " ".join(str(args.get("fact", "")).split())
        if not fact:
            return _err("Fact is empty.")
        with MEMORY_FILE.open("a", encoding="utf-8") as f:
            f.write(f"- {fact}\n")
        return _text("Saved to memory.")

    tools = [get_weather, system_status, add_reminder, list_reminders, complete_reminder, remember]
    server = create_sdk_mcp_server(name=SERVER, version="1.0.0", tools=tools)
    names = [f"mcp__{SERVER}__{t.name}" for t in tools]
    labels = {
        f"mcp__{SERVER}__get_weather": "Checking the weather",
        f"mcp__{SERVER}__system_status": "Reading system stats",
        f"mcp__{SERVER}__add_reminder": "Saving a reminder",
        f"mcp__{SERVER}__list_reminders": "Looking at reminders",
        f"mcp__{SERVER}__complete_reminder": "Updating reminders",
        f"mcp__{SERVER}__remember": "Saving to memory",
        "WebSearch": "Searching the web",
        "WebFetch": "Reading a web page",
    }
    return server, names, labels
