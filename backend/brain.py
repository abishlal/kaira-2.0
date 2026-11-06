"""Claude, through the Claude Agent SDK (drives the Claude Code CLI with your subscription login).

One long-lived session keeps the conversation. Replies stream as text deltas so speech can start early.
"""

import asyncio
import datetime as dt
import logging
import os
from pathlib import Path
from typing import AsyncIterator

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    ResultMessage,
    StreamEvent,
    TextBlock,
)

from config import MEMORY_FILE, PERSONA_FILE, WORKSPACE, get_settings

log = logging.getLogger("kaira.brain")

BUILTIN_TOOLS = ["WebSearch", "WebFetch"]
BLOCKED_TOOLS = ["Bash", "Write", "Edit", "MultiEdit", "NotebookEdit", "Read", "Glob", "Grep", "Task", "Agent"]


class Brain:
    def __init__(self, mcp_server, tool_names: list[str], labels: dict[str, str]):
        self._server = mcp_server
        self._tool_names = tool_names
        self.labels = labels
        self._client: ClaudeSDKClient | None = None
        self._lock = asyncio.Lock()
        self._pump_task: asyncio.Task | None = None
        self.ready = False
        self.error: str | None = None
        self.model = get_settings()["model"]

    # ---------- setup ----------
    def _system_prompt(self) -> str:
        persona = PERSONA_FILE.read_text("utf-8") if PERSONA_FILE.exists() else ""
        memory = MEMORY_FILE.read_text("utf-8").strip() if MEMORY_FILE.exists() else ""
        s = get_settings()
        about = f"The user's name is {s['user_name']}. " if s["user_name"] else ""
        if s["city"]:
            about += f"They live in {s['city']}. "
        return (
            f"{persona}\n\n## About the user\n{about}\n{memory or '(nothing saved yet)'}\n".strip()
        )

    def _options(self) -> ClaudeAgentOptions:
        return ClaudeAgentOptions(
            system_prompt=self._system_prompt(),
            model=self.model,
            cwd=str(WORKSPACE),
            mcp_servers={"kaira": self._server},
            tools=BUILTIN_TOOLS,
            allowed_tools=[*self._tool_names, *BUILTIN_TOOLS],
            disallowed_tools=BLOCKED_TOOLS,
            permission_mode="dontAsk",  # anything not in allowed_tools is denied, never prompted
            setting_sources=[],
            include_partial_messages=True,
            max_turns=8,
            stderr=lambda line: log.debug("cli: %s", line),
        )

    @staticmethod
    def _has_login() -> bool:
        config_dir = Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude"))
        return bool(os.environ.get("CLAUDE_CODE_OAUTH_TOKEN") or os.environ.get("ANTHROPIC_API_KEY")
                    or (config_dir / ".credentials.json").exists())

    async def _connect(self) -> None:
        if not self._has_login():
            self._client, self.ready = None, False
            self.error = "Not logged in · Please run /login"
            log.warning("Claude Code has no login yet")
            return
        try:
            client = ClaudeSDKClient(self._options())
            await client.connect()
            self._client, self.ready, self.error = client, True, None
            log.info("Claude session ready (model=%s)", self.model)
        except Exception as e:
            self._client, self.ready, self.error = None, False, f"Could not start Claude Code: {e}"
            log.error(self.error)

    async def _disconnect(self) -> None:
        if self._client:
            try:
                await self._client.disconnect()
            except Exception:
                pass
        self._client = None

    async def start(self) -> None:
        async with self._lock:
            await self._connect()

    async def reset(self) -> None:
        """New conversation (also reloads persona and memory)."""
        async with self._lock:
            await self._disconnect()
            await self._connect()

    async def set_model(self, model: str) -> None:
        if model == self.model:
            return
        self.model = model
        async with self._lock:
            if self._client:
                try:
                    await self._client.set_model(model)
                    return
                except Exception:
                    await self._disconnect()
            await self._connect()

    async def interrupt(self) -> None:
        if self._client and self._pump_task and not self._pump_task.done():
            try:
                await self._client.interrupt()
            except Exception as e:
                log.warning("interrupt failed: %s", e)

    # ---------- asking ----------
    async def ask(self, text: str) -> AsyncIterator[dict]:
        """Yields {"type": "text"|"tool"|"done"|"error", ...}. Stop iterating any time; call interrupt() first."""
        await self._lock.acquire()
        queue: asyncio.Queue = asyncio.Queue()
        try:
            if not self._client:
                await self._connect()
            if not self._client:
                self._lock.release()
                yield {"type": "error", "message": self.error or "Claude is not available."}
                return
            now = dt.datetime.now().strftime("%A %d %B %Y, %I:%M %p")
            await self._client.query(f"[{now}] {text}")
        except Exception as e:
            await self._disconnect()
            self.ready, self.error = False, str(e)
            self._lock.release()
            yield {"type": "error", "message": f"Claude error: {e}"}
            return
        # The pump owns the lock from here and always drains the reply, even if we stop listening.
        self._pump_task = asyncio.create_task(self._pump(queue))
        while True:
            event = await queue.get()
            if event is None:
                return
            yield event

    async def _pump(self, queue: asyncio.Queue) -> None:
        streamed = False  # did this assistant message arrive as deltas?
        try:
            async for msg in self._client.receive_response():
                if isinstance(msg, StreamEvent):
                    ev = msg.event
                    kind = ev.get("type")
                    if kind == "message_start":
                        streamed = False
                    elif kind == "content_block_delta" and ev.get("delta", {}).get("type") == "text_delta":
                        streamed = True
                        queue.put_nowait({"type": "text", "text": ev["delta"]["text"]})
                    elif kind == "content_block_start":
                        block = ev.get("content_block", {})
                        if block.get("type") in ("tool_use", "server_tool_use"):
                            name = block.get("name", "")
                            queue.put_nowait({"type": "tool", "name": name, "label": self.labels.get(name, name)})
                    elif kind == "content_block_stop":
                        queue.put_nowait({"type": "text", "text": "\n"})  # end of a text block = sentence break
                elif isinstance(msg, AssistantMessage) and (
                    getattr(msg, "model", "") == "<synthetic>" or getattr(msg, "error", None)
                ):
                    continue  # CLI-generated error text (e.g. "Not logged in"); the ResultMessage reports it
                elif isinstance(msg, AssistantMessage) and not streamed:
                    for block in msg.content:
                        if isinstance(block, TextBlock) and block.text:
                            queue.put_nowait({"type": "text", "text": block.text + "\n"})
                elif isinstance(msg, ResultMessage):
                    if msg.is_error:
                        message = msg.result or "Claude returned an error."
                        if "login" in message.lower() or "auth" in message.lower():
                            self.ready, self.error = False, message
                        queue.put_nowait({"type": "error", "message": message})
                    else:
                        self.ready, self.error = True, None
                    queue.put_nowait({"type": "done", "duration_ms": msg.duration_ms, "usage": msg.usage or {}})
        except Exception as e:
            log.exception("Claude stream failed")
            queue.put_nowait({"type": "error", "message": f"Claude error: {e}"})
            await self._disconnect()
            self.ready, self.error = False, str(e)
        finally:
            queue.put_nowait(None)
            self._lock.release()
