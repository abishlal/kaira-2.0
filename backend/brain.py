"""Claude, through the Claude Agent SDK (drives the Claude Code CLI with your subscription login).

One long-lived session keeps the conversation. Replies stream as text deltas so speech can start early.

Reliability:
- every reply has an idle time-out and a total time-out; a stuck session is killed and replaced
- a new session (after a restart or recovery) is told about the last few exchanges
- long-term memory facts are listed in the instructions, with ids so Claude can update or forget them
"""

import asyncio
import datetime as dt
import logging
import os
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

from config import PERSONA_FILE, WORKSPACE, get_settings
from db import DB
from tools import WEB_TOOLS, Toolset, TurnState

log = logging.getLogger("kaira.brain")

BUILTIN_TOOLS = ["WebSearch", "WebFetch"]
BLOCKED_TOOLS = ["Bash", "Write", "Edit", "MultiEdit", "NotebookEdit", "Read", "Glob", "Grep", "Task", "Agent"]
RECENT_EXCHANGES = 10      # messages pairs carried into a new session after a restart
RECENT_CHARS = 300         # per message
WARM_UP = "(Automatic warm-up, not the user. Reply with only: ready)"


def has_login() -> bool:
    config_dir = Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude"))
    return bool(os.environ.get("CLAUDE_CODE_OAUTH_TOKEN") or os.environ.get("ANTHROPIC_API_KEY")
                or (config_dir / ".credentials.json").exists())


class Brain:
    idle_timeout = 45.0      # no stream event for this long -> give up
    turn_timeout = 120.0     # whole reply
    connect_timeout = 30.0
    lock_timeout = 10.0      # waiting for the previous reply to wind down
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
        self._warm_task: asyncio.Task | None = None
        self._asked = False  # has this session answered anything yet?
        self.ready = False
        self.error: str | None = None
        self.model = get_settings()["model"]
        self.recoveries = 0

    # ---------- instructions ----------
    def _system_prompt(self, include_recent: bool) -> str:
        persona = PERSONA_FILE.read_text("utf-8") if PERSONA_FILE.exists() else ""
        s = get_settings()
        about = []
        if s["user_name"]:
            about.append(f"The user's name is {s['user_name']}.")
        if s["city"]:
            about.append(f"Their home city is {s['city']}.")
        facts = self._db.list_facts()
        fact_lines = [f"- #{f['id']} [{f['category']}] {f['text']}" for f in facts] or ["(nothing saved yet)"]
        parts = [
            persona,
            "## About the user",
            " ".join(about),
            "## Saved memory (use update_memory/forget with these ids when something changes)",
            "\n".join(fact_lines),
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
            max_turns=8,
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
            self._asked = False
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

    async def set_model(self, model: str) -> None:
        if model == self.model:
            return
        self.model = model
        async with self._lock:
            if self._client:
                try:
                    await asyncio.wait_for(self._client.set_model(model), 10)
                    return
                except Exception:
                    await self._disconnect()
            await self._connect(include_recent=True)

    async def interrupt(self) -> None:
        if self._client and self._pump_task and not self._pump_task.done():
            try:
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
    async def ask(self, text: str) -> AsyncIterator[dict]:
        """Yields {"type": "text"|"tool"|"done"|"error", ...}. Stop iterating any time; call interrupt() first."""
        if self._warm_task and not self._warm_task.done():
            # A stuck warm-up replaces the session, which can take longer than lock_timeout. It always ends by itself.
            await asyncio.wait({self._warm_task}, timeout=self.warm_up_timeout + self.connect_timeout)
        try:
            await asyncio.wait_for(self._lock.acquire(), self.lock_timeout)
        except TimeoutError:
            yield {"type": "error", "message": "I'm still finishing the last answer. Try again in a moment."}
            return
        queue: asyncio.Queue = asyncio.Queue()
        try:
            if not self._client:
                await self._connect(include_recent=True)
            if not self._client:
                self._lock.release()
                yield {"type": "error", "message": self.error or "Claude is not available."}
                return
            self._turn.reset()
            self._asked = True
            now = dt.datetime.now().strftime("%A %d %B %Y, %I:%M %p")
            await asyncio.wait_for(self._client.query(f"[{now}] {text}"), 15)
        except Exception as e:
            await self._disconnect()
            self.ready, self.error = False, str(e) or type(e).__name__
            self._lock.release()
            yield {"type": "error", "message": f"Claude error: {self.error}"}
            return
        # The pump owns the lock from here and always drains the reply, even if we stop listening.
        self._pump_task = asyncio.create_task(self._pump(queue))
        while True:
            event = await queue.get()
            if event is None:
                return
            yield event

    async def _pump(self, queue: asyncio.Queue) -> None:
        loop = asyncio.get_running_loop()
        started = loop.time()
        streamed = False  # did the current assistant message arrive as deltas?
        try:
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
                    if name in WEB_TOOLS:
                        self._turn.web_seen = True  # memory writes are blocked for the rest of this turn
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
            if msg.is_error:
                message = msg.result or "Claude returned an error."
                if "login" in message.lower() or "auth" in message.lower():
                    self.ready, self.error = False, message
                queue.put_nowait({"type": "error", "message": message})
            else:
                self.ready, self.error = True, None
            queue.put_nowait({"type": "done", "duration_ms": msg.duration_ms, "usage": msg.usage or {}})
        return streamed
