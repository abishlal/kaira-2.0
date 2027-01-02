"""A pretend Telegram for the tests: the few requests the desk uses, with the same rules as the real one.

Run it alone to try Friday by hand (see trial/docker-compose.yml): it then also shows the chat at /, with buttons to press and a
line to write in. With a file name, it puts its key there, so the desk is connected to it.
"""

import asyncio
import html
import json
import re
import sys
from pathlib import Path

from aiohttp import web

TOKEN = "42:" + "pretend-bot-key-for-tests-only-000"
OWNER = 1001


class Telegram:
    def __init__(self):
        self.messages: dict[int, dict] = {}  # what the user sees now
        self.sent = 0                        # how many messages were ever sent
        self.updates: list[dict] = []
        self.answers: list[str] = []         # the short answers to button presses
        self.silent: list[bool] = []
        self.typing = 0
        self.down = False
        self._ids = 0
        self._update_ids = 500
        self._news = asyncio.Event()
        app = web.Application()
        app.router.add_route("*", "/bot{token}/{method}", self._request)
        app.router.add_get("/", self._page)
        app.router.add_get("/chat", self._page_chat)
        app.router.add_post("/press", self._page_press)
        app.router.add_post("/write", self._page_write)
        self._runner = web.AppRunner(app)

    async def start(self, port: int = 0, host: str = "127.0.0.1") -> str:
        await self._runner.setup()
        site = web.TCPSite(self._runner, host, port)
        await site.start()
        return f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"

    async def stop(self) -> None:
        await self._runner.cleanup()

    # ---------- the user ----------
    def _user(self, sender: int) -> dict:
        return {"id": sender, "is_bot": False, "first_name": "Test"}

    def _update(self, **content) -> None:
        self._update_ids += 1
        self.updates.append({"update_id": self._update_ids, **content})
        self._news.set()

    def write(self, text: str, reply_to: int | None = None, sender: int = OWNER, chat: dict | None = None, **more) -> None:
        self._ids += 1
        message = {"message_id": self._ids, "date": 1, "chat": chat or {"id": sender, "type": "private"},
                   "from": self._user(sender), **({"text": text} if text else {}), **more}
        if reply_to:
            message["reply_to_message"] = {"message_id": reply_to, "date": 1, "chat": message["chat"],
                                           "text": self._plain(self.messages[reply_to]) if reply_to in self.messages else "x"}
        self._update(message=message)

    def press_data(self, data: str, message: int, sender: int = OWNER, chat: dict | None = None) -> None:
        self._update(callback_query={
            "id": str(self._update_ids + 1), "from": self._user(sender), "chat_instance": "1", "data": data,
            "message": {"message_id": message, "date": 1, "chat": chat or {"id": sender, "type": "private"}}})

    def buttons(self) -> dict[str, tuple[str, int]]:
        """Every button the user can press now: its label, data and message. The newest message wins."""
        return {b["text"]: (b["callback_data"], mid) for mid, m in sorted(self.messages.items())
                for row in (m.get("reply_markup") or {}).get("inline_keyboard", []) for b in row}

    def every(self, label: str) -> list[tuple[str, int]]:
        """All buttons with this label, the oldest message first."""
        return [(b["callback_data"], mid) for mid, m in sorted(self.messages.items())
                for row in (m.get("reply_markup") or {}).get("inline_keyboard", []) for b in row if b["text"] == label]

    async def press(self, label: str) -> None:
        data, message = await self.until(lambda: self.buttons().get(label), f"button {label!r}")
        self.press_data(data, message)

    def texts(self) -> list[str]:
        return [self._plain(m) for _, m in sorted(self.messages.items())]

    @staticmethod
    def _plain(message: dict) -> str:
        text = message["text"]
        return html.unescape(re.sub(r"</?(b|i|s|blockquote)( expandable)?>", "", text)) if message.get("parse_mode") == "HTML" else text

    async def until(self, check, what: str = "", seconds: float = 20):
        for _ in range(int(seconds / 0.02)):
            if result := check():
                return result
            await asyncio.sleep(0.02)
        raise AssertionError(f"waited too long for {what}; the chat shows: {self.texts()}")

    async def until_text(self, part: str, seconds: float = 20) -> str:
        return await self.until(lambda: next((t for t in reversed(self.texts()) if part in t), None), repr(part), seconds)

    # ---------- the bot ----------
    async def _request(self, request: web.Request) -> web.Response:
        if self.down:
            return self._error(502, "Bad Gateway")
        if request.match_info["token"] != TOKEN:
            return self._error(401, "Unauthorized")
        method = getattr(self, "_do_" + request.match_info["method"].lower(), None)
        if method is None:
            return self._error(404, "Not Found")
        result = await method(dict(await request.post()))
        return result if isinstance(result, web.Response) else web.json_response({"ok": True, "result": result})

    @staticmethod
    def _error(code: int, text: str) -> web.Response:
        return web.json_response({"ok": False, "error_code": code, "description": text}, status=code)

    async def _do_getme(self, _p):
        no = ("can_join_groups", "can_read_all_group_messages", "supports_inline_queries", "needs_inline_query_location",
              "can_connect_to_business", "has_main_web_app", "has_topics_enabled", "allows_users_to_create_topics",
              "has_topic_sidebar", "can_manage_bots", "supports_join_request_queries", "supports_guest_queries")
        return {"id": 42, "is_bot": True, "first_name": "Kaira", "username": "kaira_test_bot", **dict.fromkeys(no, False)}

    async def _do_deletewebhook(self, _p):
        return True

    async def _do_setmycommands(self, _p):
        return True

    async def _do_sendchataction(self, p):
        self.typing += 1
        return True

    async def _do_answercallbackquery(self, p):
        self.answers.append(p.get("text", ""))
        return True

    async def _do_getupdates(self, p):
        if offset := int(p.get("offset") or 0):
            self.updates = [u for u in self.updates if u["update_id"] >= offset]
        if not self.updates:
            self._news.clear()
            try:
                await asyncio.wait_for(self._news.wait(), min(float(p.get("timeout") or 0), 2))
            except TimeoutError:
                pass
        return list(self.updates)

    def _check(self, p: dict) -> web.Response | None:
        if p.get("parse_mode") == "HTML":
            rest = re.sub(r"</?(b|i|s|blockquote)( expandable)?>|&(lt|gt|amp|quot|#x27);", "", p["text"])
            if "<" in rest or "&" in rest or p["text"].count("<b>") != p["text"].count("</b>"):
                return self._error(400, "Bad Request: can't parse entities")
        if not 1 <= len(self._plain(p).encode("utf-16-le")) // 2 <= 4096:
            return self._error(400, "Bad Request: message text is empty or too long")
        p["reply_markup"] = json.loads(p["reply_markup"]) if p.get("reply_markup") else None
        for row in (p["reply_markup"] or {}).get("inline_keyboard", []):
            for b in row:
                if not 1 <= len(b["callback_data"].encode()) <= 64:
                    return self._error(400, "Bad Request: BUTTON_DATA_INVALID")
        return None

    async def _do_sendmessage(self, p):
        if bad := self._check(p):
            return bad
        if int(p["chat_id"]) != OWNER:
            return self._error(403, "Forbidden: bot can't initiate conversation with a user")
        self._ids += 1
        self.sent += 1
        self.messages[self._ids] = p
        self.silent.append(p.get("disable_notification") == "true")
        return {"message_id": self._ids, "date": 1, "chat": {"id": OWNER, "type": "private"}, "text": p["text"]}

    async def _do_editmessagetext(self, p):
        mid = int(p["message_id"])
        if bad := self._check(p):
            return bad
        if mid not in self.messages:
            return self._error(400, "Bad Request: message to edit not found")
        old = self.messages[mid]
        if (old["text"], old["reply_markup"]) == (p["text"], p["reply_markup"]):
            return self._error(400, "Bad Request: message is not modified")
        self.messages[mid] = p
        return {"message_id": mid, "date": 1, "chat": {"id": OWNER, "type": "private"}, "text": p["text"]}

    # ---------- the page for trying it by hand ----------
    async def _page_chat(self, _request) -> web.Response:
        rows = []
        for mid, m in sorted(self.messages.items()):
            buttons = "".join(
                f'<form method=post action=/press><input type=hidden name=message value={mid}>'
                f'<button name=data value="{html.escape(b["callback_data"])}">{html.escape(b["text"])}</button></form>'
                for row in (m.get("reply_markup") or {}).get("inline_keyboard", []) for b in row)
            text = m["text"] if m.get("parse_mode") == "HTML" else html.escape(m["text"])
            rows.append(f"<article{' class=you' if m.get('you') else ''}>{text}{buttons}</article>")
        return web.Response(content_type="text/html", text="".join(rows) or "<p>Nothing yet.</p>")

    async def _page(self, _request) -> web.Response:
        return web.Response(content_type="text/html", text=(
            "<!doctype html><meta name=viewport content='width=device-width'><title>Pretend Telegram</title><style>"
            "body{background:#0e1621;color:#fff;font:15px system-ui;max-width:28rem;margin:1rem auto;padding:0 1rem 5rem}"
            "article{background:#182533;border-radius:12px;padding:12px;margin:8px 3rem 8px 0;white-space:pre-line;overflow-wrap:anywhere}"
            ".you{background:#2b5278;margin:8px 0 8px 3rem}article form{display:inline-block;margin:10px 6px 0 0}"
            "button,input{background:#2b5278;color:#fff;border:0;border-radius:8px;padding:9px 14px;font:inherit}"
            "#w{position:fixed;bottom:0;left:0;right:0;background:#0e1621;padding:12px;display:flex;gap:8px;max-width:28rem;margin:auto}"
            "#w input{flex:1;min-width:0;background:#182533}</style><h1 style='font-size:1rem'>Pretend Telegram</h1><main></main>"
            "<form id=w method=post action=/write><input name=text aria-label='Write to Kaira' placeholder='Write to Kaira…' "
            "autocomplete=off required><button>Send</button></form><script>let old='';const show=async()=>{const t=await(await "
            "fetch('/chat')).text();if(t!==old){old=t;document.querySelector('main').innerHTML=t;scrollTo(0,1e9)}};"
            "show();setInterval(show,1500)</script>"))

    async def _page_press(self, request) -> web.Response:
        form = await request.post()
        self.press_data(form["data"], int(form["message"]))
        await asyncio.sleep(1)
        raise web.HTTPSeeOther("/")

    async def _page_write(self, request) -> web.Response:
        text = str((await request.post())["text"]).strip()
        if text:
            self.write(text)
            self.messages[self._ids] = {"text": text, "you": True}
        raise web.HTTPSeeOther("/")


async def _serve(key_file: str = "") -> None:
    if key_file:
        Path(key_file).write_text(json.dumps({"token": TOKEN, "owner": OWNER}))
    await Telegram().start(8081, "0.0.0.0")
    print("the pretend Telegram is open", flush=True)
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(_serve(*sys.argv[1:2]))
