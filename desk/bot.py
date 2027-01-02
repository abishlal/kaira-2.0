"""Telegram: shows the desk's questions as cards with buttons, and brings the user's answers back.

This is the only way a Yes can get in. Only the one Telegram account that was connected with connect.py counts, and only
in a private chat. Nobody else gets an answer. The bot asks Telegram for news, so no port has to be open.

What a card should look like is worked out from the database each time. So after a restart or a lost connection, the
cards catch up by themselves.
"""

import asyncio
import datetime as dt
import hashlib
import json
import logging
import os
from pathlib import Path

from aiogram import Bot
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.exceptions import (TelegramAPIError, TelegramBadRequest, TelegramConflictError, TelegramNetworkError,
                                TelegramRetryAfter, TelegramServerError, TelegramUnauthorizedError)
from aiogram.types import (BotCommand, ForceReply, InlineKeyboardButton, InlineKeyboardMarkup,
                           LinkPreviewOptions, ReplyParameters, Update)

import cards
import core
from core import ENDED, Desk

log = logging.getLogger("desk.telegram")

POLL_S = 25
TELL_AFTER_S = 60       # Kaira gets this long to say in her own words how a job went; after that the desk tells it here
FOLLOW_AFTER_S = 25     # a job that is over sooner needs no message about how it's going, because she answers right away
NOTICE_USEFUL_S = 24 * 3600
MORNING = 8             # before this hour only urgent messages make a sound
COMMANDS = {"jobs": "What Friday is doing", "stop": "Stop Friday at once", "go": "Let Friday work again"}
HELP = ("I'm Kaira. Just write to me here, like on my page. When something is about to be changed, I ask you here first, with "
        "buttons.\n"
        + "\n".join(f"/{c}: {text}" for c, text in COMMANDS.items()))


ONLY_TEXT = "I can only read text here so far. Please write it, or talk to me on my page."
NOT_TEXT = {"voice", "audio", "video_note", "video", "photo", "document", "sticker", "animation", "location", "contact"}
YES_NO = {"yes", "y", "yeah", "yep", "ok", "okay", "sure", "do it", "go ahead", "no", "n", "nope", "don't"}


def make_bot(token: str) -> Bot:
    """TELEGRAM_API points to the pretend Telegram in tests. Normally it's empty."""
    api = os.environ.get("TELEGRAM_API", "")
    session = AiohttpSession(api=TelegramAPIServer.from_base(api)) if api else AiohttpSession()
    return Bot(token, session=session)


def read_login(file: Path) -> dict | None:
    try:
        login = json.loads(file.read_text())
        return login if login.get("token") and login.get("owner") else None
    except (OSError, ValueError):
        return None


class TelegramDesk:
    def __init__(self, desk: Desk, login_file: Path):
        self.desk, self.store, self.file = desk, desk.store, login_file
        self.bot: Bot | None = None
        self.owner = 0

    async def run(self) -> None:
        """Works as long as there's a login file. A new login is picked up without a restart."""
        while True:
            login = read_login(self.file)
            if not login:
                self._state("not connected")
                await asyncio.sleep(3)
                continue
            self.bot, self.owner = make_bot(login["token"]), int(login["owner"])
            work = [asyncio.create_task(self._listen()), asyncio.create_task(self._keep_showing()),
                    asyncio.create_task(self._watch_login(login)), asyncio.create_task(self._keep_typing())]
            try:
                await asyncio.wait(work, return_when=asyncio.FIRST_COMPLETED)
                for task in work:
                    if task.done() and task.exception():
                        log.error("telegram stopped: %s", type(task.exception()).__name__)
            finally:
                for task in work:
                    task.cancel()
                await asyncio.gather(*work, return_exceptions=True)
                await self.bot.session.close()
            await asyncio.sleep(3)

    async def _watch_login(self, login: dict) -> None:
        while read_login(self.file) == login:
            await asyncio.sleep(3)

    def _state(self, state: str) -> None:
        if self.store.get("telegram") != state:
            self.store.set("telegram", state)
            log.info("telegram: %s", state)

    # ---------- the user's answers ----------
    async def _listen(self) -> None:
        offset, menu = None, False
        while True:
            try:
                if not menu:
                    await self.bot.set_my_commands([BotCommand(command=c, description=t) for c, t in COMMANDS.items()])
                    menu = True
                # Asking for the next updates tells Telegram that the earlier ones are dealt with. So they are handled
                # and saved first. If the desk stops in between, Telegram sends them again, and that changes nothing.
                updates = await self.bot.get_updates(offset=offset, timeout=POLL_S, request_timeout=POLL_S + 15,
                                                     allowed_updates=["message", "callback_query"])
                self._state("connected")
            except TelegramUnauthorizedError:
                self._state("the bot's key was refused")
                await asyncio.sleep(60)
                continue
            except TelegramRetryAfter as e:
                await asyncio.sleep(e.retry_after)
                continue
            except TelegramConflictError:
                self._state("another program is using this bot")
                await asyncio.sleep(10)
                continue
            except TelegramAPIError as e:
                self._state("can't be reached")
                log.debug("telegram: %s", type(e).__name__)
                await asyncio.sleep(3)
                continue
            for update in updates:
                try:
                    await self.handle(update)
                except TelegramAPIError as e:
                    log.warning("could not answer on telegram: %s", type(e).__name__)
                except Exception:
                    log.exception("an update could not be handled")
                offset = update.update_id + 1

    def _from_owner(self, update: Update) -> bool:
        press, message = update.callback_query, update.message
        sender = (press or message) and (press or message).from_user
        chat = (press.message.chat if press and press.message else message.chat if message else None)
        return bool(sender and chat and not sender.is_bot and sender.id == self.owner
                    and chat.type == "private" and chat.id == self.owner)

    async def handle(self, update: Update) -> None:
        if not self._from_owner(update):
            log.warning("ignored a message from someone else")
            return
        if update.callback_query:
            await self._pressed(update.callback_query)
        elif update.message and update.message.text:
            await self._wrote(update.message)
        elif update.message and update.message.content_type in NOT_TEXT:
            await self._send(ONLY_TEXT, html=False)

    async def _pressed(self, press) -> None:
        verb, token, shown = ((press.data or "").split(":") + ["", ""])[:3]
        if verb == "undo":
            try:
                await self.bot.answer_callback_query(press.id, text=self.desk.memory.undo(token))
            except TelegramBadRequest:
                pass
            return
        answer = self.desk.press(verb, token, shown)
        core.checkpoint("press handled")
        ask = self.store.one("SELECT * FROM asks WHERE ? IN (token, sure)", token)
        if ask and ask["message"] and press.message.message_id != ask["message"]:
            # a second card for the same question, from when the desk stopped right after sending the first
            self.store.update("asks", ask["id"], old_message=press.message.message_id, settled=0)
            self.desk.signal.fire()
        try:
            await self.bot.answer_callback_query(press.id, text=answer)
        except TelegramBadRequest:
            pass  # too old to answer; the card itself shows what happened
        if verb == "more" and answer == "Write what you want.":
            sent = await self._send(f"What should be different, or what do you want to know? ({ask['title']})", reply_to=ask["message"],
                                    markup=ForceReply(input_field_placeholder="Your wish or question"), html=False)
            self.store.update("asks", ask["id"], prompt=sent)

    async def _wrote(self, message) -> None:
        text = message.text.strip()
        command = text.split()[0].split("@")[0].lower()
        if command == "/stop":
            count = self.desk.stop_all()
            doing = self.store.one("SELECT title FROM changes WHERE state='doing'")
            await self._send(f"🛑 Stopped. {count} open {'job was' if count == 1 else 'jobs were'} ended, and nothing new "
                             "starts until you send /go." + (f" Only this was already running and finishes: {doing['title']}."
                                                              if doing else ""), html=False)
        elif command == "/go":
            self.desk.go()
            await self._send("Friday can work again.", html=False)
        elif command == "/jobs":
            await self._send(cards.job_list(self.desk.overview()))
        elif command.startswith("/"):
            await self._send(HELP, html=False)
        else:
            hidden = [e.url for e in message.entities or [] if e.type == "text_link" and e.url]   # a link behind a word
            await self._pass_on(message, " ".join([text, *hidden]))

    async def _pass_on(self, message, text: str) -> None:
        """What belongs to an agent's open question goes to that agent. Everything else is for Kaira."""
        to, forwarded = message.reply_to_message, message.forward_origin is not None
        if to:
            ask = self.store.one("SELECT * FROM asks WHERE ? IN (message, prompt, old_message) ORDER BY id DESC LIMIT 1",
                                 to.message_id)
        else:  # written without replying, right after pressing "Change it or ask"
            open_prompts = self.store.all("SELECT * FROM asks WHERE state='waiting' AND prompt IS NOT NULL")
            ask = open_prompts[0] if len(open_prompts) == 1 else None
        if ask and ask["state"] == "waiting" and to and text.lower().strip(" .!") in YES_NO:
            await self._send("Only the buttons count, so that nothing happens by mistake. The question stays open.", html=False)
        elif ask and not forwarded and self.desk.question(ask["id"], text):
            await self._send("I'll look into it. Nothing happens until you press Yes.", html=False)
        else:
            quoted = message.quote.text if message.quote else (to.text or to.caption or "") if to else ""
            self.desk.wrote(f"{message.message_id}-{int(message.date.timestamp())}", text, quoted, forwarded)

    async def _keep_typing(self) -> None:
        """The user sees that Kaira is working on an answer."""
        while True:
            if not self.desk.kaira_thinks:
                await self.desk.signal.wait(5)
                continue
            try:
                await self.bot.send_chat_action(self.owner, "typing")
            except TelegramAPIError as e:
                log.debug("telegram: %s", type(e).__name__)
            await asyncio.sleep(4)

    # ---------- the cards ----------
    async def _keep_showing(self) -> None:
        wait = 1.0
        while True:
            try:
                await self.show()
                wait = 1.0
            except TelegramUnauthorizedError:
                wait = 60.0
            except TelegramRetryAfter as e:
                wait = float(e.retry_after)
            except (TelegramNetworkError, TelegramServerError, TimeoutError):
                wait = min(wait * 2, 30.0)
            except Exception:
                log.exception("could not show the cards")
                wait = min(wait * 2, 30.0)
            await (asyncio.sleep(wait) if wait > 1 else self.desk.signal.wait(wait))

    async def show(self) -> None:
        """Bring Telegram in line with the database. What Kaira says about a job comes before the question that it's about,
        and she tells its end in her own words. The agent's words only come if she doesn't get to it, or if it's no job of hers."""
        for job in self.store.all("SELECT * FROM jobs WHERE follow=1 ORDER BY id"):
            try:
                await self._follow(job)
            except TelegramBadRequest as e:
                log.error("telegram refused the message about job %s: %s", job["id"], e.message)
        for ask in self.store.all("SELECT * FROM asks WHERE settled=0 ORDER BY id"):
            try:
                await self._show_ask(ask)
            except TelegramBadRequest as e:  # one card that Telegram won't take must not hold up the others
                log.error("telegram refused the card of question %s: %s", ask["id"], e.message)
        for row in self.store.all("SELECT id FROM jobs WHERE told='' AND state='unanswered'"):
            self.desk.told(row["id"], "telegram")  # its card says so
        for row in self.store.all("SELECT id, changed, told FROM jobs WHERE owed=1 ORDER BY id"):
            followed = self.desk.followed(row["id"])
            if followed and not row["told"] and self.desk.kaira_awake and self.desk.clock() - self.desk.waits_since(row) < TELL_AFTER_S:
                continue   # it's her turn
            if not (followed and row["told"]):   # otherwise she has told it, and it would come twice
                for part in cards.job_end(self.desk.job(row["id"])):
                    await self._send(part)
            self.store.update("jobs", row["id"], owed=0)
            if followed:
                self.desk.told(row["id"], "telegram")
        for line in self.store.all("SELECT * FROM memories WHERE settled=0 ORDER BY id"):
            await self._show_memory(line)
        for notice in self.store.all("SELECT * FROM notices WHERE sent=0 ORDER BY id"):
            if self.desk.clock() - notice["created"] < NOTICE_USEFUL_S:
                for part in cards.in_messages("", notice["text"]):
                    await self._send(part.lstrip())
            self.store.update("notices", notice["id"], sent=1)
        due = self.desk.clock() - TELL_AFTER_S
        for row in self.store.all(f"SELECT id, changed FROM jobs WHERE told='' AND state IN {ENDED} "
                                  "AND state != 'unanswered' AND changed<=? ORDER BY id", due):
            if self.desk.waits_since(row) > due:
                continue
            if not self.store.one("SELECT 1 FROM asks WHERE job=?", row["id"]):
                for part in cards.job_end(self.desk.job(row["id"])):   # the end of all others is on Telegram already
                    await self._send(part)
            elif self.desk.followed(row["id"]):   # ...but it made no sound
                await self._send(cards.closing(self.desk.job(row["id"])), html=False)
            self.desk.told(row["id"], "telegram")

    async def _follow(self, job: dict) -> None:
        """Kaira's own message about a job: sent once, and then kept up to date. None of that makes a sound."""
        course = self.desk.course(job["id"])
        if job["live"] is None:
            if course.end:   # it was over before there was anything to tell
                self.store.update("jobs", job["id"], follow=2)
                return
            asked = self.store.one("SELECT 1 FROM asks WHERE job=?", job["id"])
            if not asked and self.desk.clock() - job["created"] < FOLLOW_AFTER_S:
                return
        text = cards.live(job, self.desk.job(job["id"])["agent"], course)
        look = hashlib.sha256(text.encode()).hexdigest()
        if job["live"] is None:
            sent = await self._send(text, silent=True)
            self.store.update("jobs", job["id"], live=sent, live_shown=look)
        elif job["live_shown"] != look:
            await self._edit(job["live"], text, [])   # if the user deleted it, that's fine
            self.store.update("jobs", job["id"], live_shown=look)
        if course.end:
            self.store.update("jobs", job["id"], follow=2)

    async def _show_ask(self, ask: dict) -> None:
        agent = self.desk.job(ask["job"])["agent"]
        final = ask["state"] not in ("waiting", "approved", "doing")
        if ask["old_message"]:
            await self._edit(ask["old_message"], cards.moved_card(ask, agent), [])
            self.store.update("asks", ask["id"], old_message=None)
        questions = self.store.all("SELECT * FROM questions WHERE ask=? ORDER BY id", ask["id"])
        if ask["message"] is None and not final:   # first what doesn't fit on the card, so it's read before the buttons
            for table, row, column, messages in cards.above(ask, agent, questions):
                for part in messages:
                    await self._send(part)
                self.store.update(table, row, **{column: 1})
        text, buttons = cards.ask_card(ask, agent, questions, self.desk.plans.steps(ask["id"]))
        look = hashlib.sha256(json.dumps([text, buttons]).encode()).hexdigest()
        if ask["message"] is None:
            if not final or ask["state"] == "expired":  # what was over before it was ever shown needs no card
                sent = await self._send(text, buttons, loud=bool(ask["urgent"]))
                core.checkpoint("card sent")
                self.store.update("asks", ask["id"], message=sent, shown=look)
        elif not final and cards.above(ask, agent, questions):   # it points to a message that was never sent
            self.store.update("asks", ask["id"], old_message=ask["message"], message=None)
            return
        elif ask["shown"] != look:
            if await self._edit(ask["message"], text, buttons):
                self.store.update("asks", ask["id"], shown=look)
            else:
                self.store.update("asks", ask["id"], message=None)  # the user deleted the card, so send a new one
                return
        if final:
            self.store.settle(ask)

    async def _show_memory(self, line: dict) -> None:
        before = [m["text"] for n in filter(None, line["instead_of"].split(",")) for m in self.store.all("SELECT text FROM memories WHERE id=?", int(n))]
        agent = self.desk.agents.get(line["agent"])
        text, buttons = cards.memory_card(line, agent.name if agent else "Friday", before)
        if line["message"] is None:
            self.store.update("memories", line["id"], message=await self._send(text, buttons, silent=True))
        else:
            await self._edit(line["message"], text, buttons)
        if self.store.one("SELECT state FROM memories WHERE id=?", line["id"])["state"] == line["state"]:
            self.store.update("memories", line["id"], settled=1)   # unless the user pressed in the meantime

    async def _send(self, text: str, buttons: cards.Buttons = (), reply_to: int | None = None, markup=None,
                    html: bool = True, loud: bool = False, silent: bool = False) -> int:
        sent = await self.bot.send_message(
            self.owner, text, parse_mode="HTML" if html else None, reply_markup=markup or _keyboard(buttons),
            link_preview_options=LinkPreviewOptions(is_disabled=True),
            disable_notification=silent or not loud and dt.datetime.now().hour < MORNING,
            reply_parameters=ReplyParameters(message_id=reply_to, allow_sending_without_reply=True) if reply_to else None)
        return sent.message_id

    async def _edit(self, message: int, text: str, buttons: cards.Buttons) -> bool:
        """False if the message is gone."""
        try:
            await self.bot.edit_message_text(text, chat_id=self.owner, message_id=message, parse_mode="HTML",
                                             link_preview_options=LinkPreviewOptions(is_disabled=True),
                                             reply_markup=_keyboard(buttons))
        except TelegramBadRequest as e:
            return "not modified" in str(e).lower()
        return True


def _keyboard(buttons: cards.Buttons) -> InlineKeyboardMarkup | None:
    if not buttons:
        return None
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=label, callback_data=data)
                                                  for label, data in row] for row in buttons])
