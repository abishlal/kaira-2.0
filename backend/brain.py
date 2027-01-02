"""Claude, through the Claude Agent SDK (drives the Claude Code CLI with your subscription login).

One long-lived session keeps the conversation. Replies stream as text deltas so speech can start early.

Reliability:
- every reply has an idle time-out and a total time-out; a stuck session is killed and replaced
- a new session (after a restart or recovery) is told about the last few exchanges
- what Kaira remembers about the user is listed in the instructions, with numbers so Claude can replace or forget a line
"""

import asyncio
import datetime as dt
import logging
import os
import re
from pathlib import Path
from typing import AsyncIterator, Callable

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    ResultMessage,
    StreamEvent,
    TextBlock,
)

from config import MODEL, OWN_TOOLS_ONLY, PERSONA_FILE, WORKSPACE, get_settings
from db import DB
from tools import MAX_FACTS, Toolset, TurnState

log = logging.getLogger("kaira.brain")

BUILTIN_TOOLS: list[str] = []   # none of Claude Code's own tools
BLOCKED_TOOLS = ["Bash", "Write", "Edit", "MultiEdit", "NotebookEdit", "Read", "Glob", "Grep", "Task", "Agent", "WebSearch",
                 "WebFetch"]
RECENT_EXCHANGES = 20      # messages pairs carried into a new session after a restart
RECENT_CHARS = 300         # per message
STAMP = re.compile(r"^\s*\[(?:Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day \d[^\]]*\]\s*")   # what stands in front of each question, see ask()
WARM_UP = "(Automatic warm-up, not the user. Reply with only: ready)"


def has_login() -> bool:
    config_dir = Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude"))
    return bool(os.environ.get("CLAUDE_CODE_OAUTH_TOKEN") or os.environ.get("ANTHROPIC_API_KEY")
                or (config_dir / ".credentials.json").exists())

HEARING = """## Hearing
Most messages are spoken, and the speech recognition mishears some words. If a sentence makes little sense, think of what sounds
like it and fits the conversation, such as "fry day" for Friday or "image" for the app Imagio, and answer what was most likely meant.
Only ask if two different things could be meant."""
NO_FRIDAY = """## Friday
Friday isn't set up on this Kaira, so you can't pass anything on. If the user asks about their server, say so in one sentence."""


class Brain:
    idle_timeout = 45.0      # no stream event for this long -> give up
    turn_timeout = 120.0     # whole reply
    connect_timeout = 30.0
    lock_timeout = 10.0      # waiting for the previous reply to wind down
    patience = 75.0          # the same, if that reply is one for Telegram, or if this one is: neither gets interrupted
    warm_up_timeout = 5.0    # normally takes 2 to 3 s

    def __init__(self, toolset: Toolset, db: DB, turn: TurnState,
                 client_factory: Callable[..., ClaudeSDKClient] = ClaudeSDKClient,
                 login_check: Callable[[], bool] = has_login):
        self._toolset = toolset
        self._db = db
        self._turn = turn
        self._client_factory = client_factory
        self._login_check = login_check
        self.labels = toolset.labels
        self._client: ClaudeSDKClient | None = None
        self._lock = asyncio.Lock()
        self._pump_task: asyncio.Task | None = None
        self._sent = self._dropped = False   # has Claude got the question, and was it cut off before that?
        self._warm_task: asyncio.Task | None = None
        self._asked = False  # has this session answered anything yet?
        self._writing = False   # the running reply is one for Telegram
        self._cost = 0.0        # of this session so far, because Claude Code only says the sum
        self.ready = False
        self.error: str | None = None
        self.model = MODEL
        self.recoveries = 0

    # ---------- instructions ----------
    def _system_prompt(self, include_recent: bool) -> str:
        persona = PERSONA_FILE.read_text("utf-8") if PERSONA_FILE.exists() else ""
        name, facts = get_settings()["user_name"], self._db.list_facts()
        parts = [
            persona,
            HEARING,
            NO_FRIDAY if "ask_friday" not in self._toolset.tools else "",
            f"## Your memory ({len(facts)} of {MAX_FACTS} lines)",
            f"The user's name is {name}." if name else "",
            "\n".join(f"#{f['id']} {f['text']}" for f in facts) or "(nothing yet)",
        ]
        if include_recent:
            recent = self._db.recent_messages(RECENT_EXCHANGES * 2)
            if recent:
                lines = [f"{'User' if m['role'] == 'user' else 'Kaira'}: {m['text'][:RECENT_CHARS]}" for m in recent]
                parts += ["## Earlier in this conversation (before Kaira restarted; context only, not new input)",
                          "\n".join(lines)]
        return "\n\n".join(p for p in parts if p).strip()

    def _options(self, include_recent: bool) -> ClaudeAgentOptions:
        return ClaudeAgentOptions(
            system_prompt=self._system_prompt(include_recent),
            model=self.model,
            cwd=str(WORKSPACE),
            mcp_servers={"kaira": self._toolset.server},
            tools=BUILTIN_TOOLS,
            allowed_tools=[*self._toolset.names, *BUILTIN_TOOLS],
            disallowed_tools=BLOCKED_TOOLS,
            permission_mode="dontAsk",  # anything not in allowed_tools is denied, never prompted
            setting_sources=[],
            include_partial_messages=True,
            max_turns=5,
            extra_args=OWN_TOOLS_ONLY,
            stderr=lambda line: log.debug("cli: %s", line),
        )

    # ---------- connection ----------
    async def _connect(self, include_recent: bool) -> None:
        if not self._login_check():
            self._client, self.ready = None, False
            self.error = "Not logged in · Please run /login"
            log.warning("Claude Code has no login yet")
            return
        try:
            client = self._client_factory(self._options(include_recent))
            await asyncio.wait_for(client.connect(), self.connect_timeout)
            self._client, self.ready, self.error = client, True, None
            self._asked, self._cost = False, 0.0
            log.info("Claude session ready (model=%s, recent_context=%s)", self.model, include_recent)
        except Exception as e:
            self._client, self.ready = None, False
            self.error = f"Could not start Claude Code: {e or type(e).__name__}"
            log.error(self.error)

    async def _disconnect(self) -> None:
        client, self._client = self._client, None
        if client:
            try:
                await asyncio.wait_for(client.disconnect(), 10)
            except Exception as e:
                log.warning("disconnect failed: %s", e or type(e).__name__)

    async def start(self) -> None:
        async with self._lock:
            await self._connect(include_recent=True)
        self._warm_task = asyncio.create_task(self._warm_up())

    async def _warm_up(self) -> None:
        """The first answer of a new session takes about 2 s longer, so get it out of the way before the user asks."""
        async with self._lock:
            if not self._client or self._asked:
                return
            self._asked = True
            try:
                async with asyncio.timeout(self.warm_up_timeout):
                    await self._client.query(WARM_UP)
                    async for msg in self._client.receive_response():
                        self._handle(msg, asyncio.Queue(), False)  # only for its login check; the text is dropped
            except Exception as e:
                log.warning("warm-up failed, reconnecting: %s", e or type(e).__name__)
                await self._disconnect()  # its late reply must not be mistaken for the next answer
                await self._connect(include_recent=True)

    async def reset(self) -> None:
        """New chat: fresh session, no carried-over context (reloads persona and memory)."""
        async with self._lock:
            await self._disconnect()
            await self._connect(include_recent=False)
        self._warm_task = asyncio.create_task(self._warm_up())

    async def interrupt(self) -> None:
        """The user wants to say something else on the page. That doesn't end an answer that they wait for on Telegram."""
        if self._pump_task and not self._pump_task.done() and not self._writing:
            self._turn.interrupted()
            if not self._sent:
                self._dropped = True   # it's still on its way, so the pump sees to it
                return
            try:
                if self._client:   # none while a broken session is being replaced
                    await asyncio.wait_for(self._client.interrupt(), 3)
            except Exception as e:
                log.warning("interrupt failed: %s", e or type(e).__name__)

    async def _recover(self, reason: str) -> None:
        """Kill a stuck or broken session and start a new one that remembers recent exchanges."""
        self.recoveries += 1
        log.error("recovering Claude session: %s", reason)
        client = self._client
        if client:
            try:
                await asyncio.wait_for(client.interrupt(), 3)
            except Exception:
                pass
        await self._disconnect()
        await self._connect(include_recent=True)

    # ---------- asking ----------
    async def ask(self, text: str, **read) -> AsyncIterator[dict]:
        """Yields {"type": "text"|"tool"|"done"|"error", ...}. Stop iterating any time; call interrupt() first.
        `read`: what this turn builds on, and whether the answer is `written` for Telegram, see TurnState.reset."""
        if self._warm_task and not self._warm_task.done():
            # A stuck warm-up replaces the session, which can take longer than lock_timeout. It always ends by itself.
            await asyncio.wait({self._warm_task}, timeout=self.warm_up_timeout + self.connect_timeout)
        try:
            written = bool(read.get("written"))
            await asyncio.wait_for(self._lock.acquire(), self.patience if written or self._writing else self.lock_timeout)
        except TimeoutError:
            yield {"type": "error", "message": "I'm still finishing the last answer. Try again in a moment."}
            return
        # The pump owns the lock from here on. It sends the question and always drains the reply, even if we stop listening. This
        # turn can be cut off at any moment, so nothing may be awaited in between: the lock would stay closed for good.
        queue: asyncio.Queue = asyncio.Queue()
        self._writing, self._sent, self._dropped = written, False, False
        self._turn.reset(**({"said": text} if read.get("about") is None else {}) | read)
        self._pump_task = asyncio.create_task(self._pump(text, queue))
        held, begins = "", True   # the beginning of a text, as long as it may be our own brackets that she repeats
        while True:
            event = await queue.get()
            if event is None:
                return
            if event["type"] == "text" and begins:
                held += event["text"]
                if held.lstrip().startswith("[") and "]" not in held and not held.endswith("\n"):
                    continue
                event, held = {**event, "text": STAMP.sub("", held)}, ""
            if event["type"] == "text":
                begins = not event["text"].strip() or event["text"].endswith("\n")
            yield event

    async def _send(self, text: str, queue: asyncio.Queue) -> bool:
        """Hand the question to Claude. False if there will be no reply. If its program died since the last answer, that only shows
        now, so a new one gets the question."""
        for last_try in (False, True):
            try:
                if not self._client:
                    await self._connect(include_recent=True)
                if not self._client:
                    queue.put_nowait({"type": "error", "message": self.error or "Claude is not available."})
                    return False
                await self._toolset.newest()
                if self._dropped:
                    return False
                self._asked = True
                now = dt.datetime.now().strftime("%A %d %B %Y, %I:%M %p")
                about = "; ".join([now, *(["on Telegram"] if self._writing else []), *self._toolset.now()])
                await asyncio.wait_for(self._client.query(f"[{about}] {text}"), 15)
                break
            except Exception as e:
                await self._disconnect()
                log.warning("Claude didn't take the question: %s", e or type(e).__name__)
                if last_try:
                    self.ready, self.error = False, str(e) or type(e).__name__
                    queue.put_nowait({"type": "error", "message": f"Claude error: {self.error}"})
                    return False
        self._sent = True
        if self._dropped:
            await self.interrupt()
        return True

    async def _pump(self, text: str, queue: asyncio.Queue) -> None:
        loop = asyncio.get_running_loop()
        streamed = False  # did the current assistant message arrive as deltas?
        try:
            if not await self._send(text, queue):
                return
            started = loop.time()
            stream = self._client.receive_response().__aiter__()
            while True:
                remaining = self.turn_timeout - (loop.time() - started)
                if remaining <= 0:
                    raise TimeoutError("turn time-out")
                try:
                    msg = await asyncio.wait_for(stream.__anext__(), timeout=min(self.idle_timeout, remaining))
                except StopAsyncIteration:
                    break
                streamed = self._handle(msg, queue, streamed)
        except TimeoutError:
            queue.put_nowait({"type": "error", "timeout": True, "message": "Claude took too long to answer."})
            await self._recover("time-out")
        except Exception as e:
            log.exception("Claude stream failed")
            queue.put_nowait({"type": "error", "message": f"Claude error: {e or type(e).__name__}"})
            await self._recover(f"stream error: {e or type(e).__name__}")
        finally:
            queue.put_nowait(None)
            self._writing = False
            self._lock.release()

    def _handle(self, msg, queue: asyncio.Queue, streamed: bool) -> bool:
        if isinstance(msg, StreamEvent):
            ev = msg.event
            kind = ev.get("type")
            if kind == "message_start":
                return False
            if kind == "content_block_delta" and ev.get("delta", {}).get("type") == "text_delta":
                queue.put_nowait({"type": "text", "text": ev["delta"]["text"]})
                return True
            if kind == "content_block_start":
                block = ev.get("content_block", {})
                if block.get("type") in ("tool_use", "server_tool_use"):
                    name = block.get("name", "")
                    queue.put_nowait({"type": "tool", "name": name, "label": self.labels.get(name, name)})
            elif kind == "content_block_stop":
                queue.put_nowait({"type": "text", "text": "\n"})  # end of a text block = sentence break
            return streamed
        if isinstance(msg, AssistantMessage):
            if getattr(msg, "model", "") == "<synthetic>" or getattr(msg, "error", None):
                return streamed  # CLI-generated error text (e.g. "Not logged in"); the ResultMessage reports it
            if not streamed:
                for block in msg.content:
                    if isinstance(block, TextBlock) and block.text:
                        queue.put_nowait({"type": "text", "text": block.text + "\n"})
            return streamed
        if isinstance(msg, ResultMessage):
            cost, self._cost = (msg.total_cost_usd or self._cost) - self._cost, msg.total_cost_usd or self._cost
            if msg.is_error:
                message = msg.result or "Claude returned an error."
                if "login" in message.lower() or "auth" in message.lower():
                    self.ready, self.error = False, message
                queue.put_nowait({"type": "error", "message": message})
            else:
                self.ready, self.error = True, None
            queue.put_nowait({"type": "done", "duration_ms": msg.duration_ms, "cost_usd": cost})
        return streamed
