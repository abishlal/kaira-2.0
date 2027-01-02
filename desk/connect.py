"""Connects your Telegram bot to the desk. Run it once, in your own terminal (see the README).

The bot's key is typed here and saved in the desk's own storage. It's never shown, and goes to Telegram only.
"""

import asyncio
import getpass
import json
import os
import secrets
import sys
from pathlib import Path

from aiogram.exceptions import TelegramAPIError, TelegramUnauthorizedError

from bot import make_bot, read_login

FILE = Path(os.environ.get("DESK_DATA", "/data")) / "telegram.json"
WAIT_S = 300


async def connect(ask_key=getpass.getpass, say=print, wait_s: float = WAIT_S) -> bool:
    if read_login(FILE):
        say("A bot is already connected. Carry on to connect another one instead, or press Ctrl+C.")
    key = ask_key("Paste the bot's key from BotFather, then press Enter (it stays invisible): ").strip()
    if (login := read_login(FILE)) and login["token"] == key:
        say("This bot is already connected. Nothing was changed.")
        return True
    try:
        bot = make_bot(key)
    except Exception:
        say("That doesn't look like a bot's key. It has a number, a colon and then letters. Nothing was saved.")
        return False
    async with bot:
        try:
            me = await bot.get_me()
            await bot.delete_webhook()
            for old in await bot.get_updates(timeout=0):  # only a message written from now on counts
                await bot.get_updates(offset=old.update_id + 1, timeout=0)
        except TelegramUnauthorizedError:
            say("Telegram doesn't know this key. Nothing was saved.")
            return False
        except TelegramAPIError as e:
            say(f"Telegram can't be reached ({type(e).__name__}). Nothing was saved.")
            return False
        code = f"{secrets.randbelow(10 ** 6):06d}"
        say(f"\nThe key works. Now open @{me.username} in Telegram, press Start, and send it this number:\n\n    {code}\n")
        say("I'm waiting for up to 5 minutes. Only the account that sends this number can say yes later.")
        try:
            user = await _wait_for(bot, code, wait_s)
        except TelegramAPIError as e:
            say(f"The connection to Telegram broke ({type(e).__name__}).")
            user = None
        if user is None:
            say("The number didn't arrive. Nothing was saved. You can just start again.")
            return False
        tmp = FILE.with_suffix(".tmp")
        tmp.touch(mode=0o600)
        tmp.write_text(json.dumps({"token": key, "owner": user.id}))
        tmp.replace(FILE)
        await bot.send_message(user.id, "Connected. From now on I ask you here before any agent changes something.")
        say(f"Connected to {user.first_name}'s Telegram account. You're done here.")
        return True


async def _wait_for(bot, code: str, wait_s: float):
    offset, wrong = None, 0
    try:
        async with asyncio.timeout(wait_s):
            while wrong < 5:
                for update in await bot.get_updates(offset=offset, timeout=20, request_timeout=35,
                                                    allowed_updates=["message"]):
                    offset, m = update.update_id + 1, update.message
                    if not m or not m.from_user or m.from_user.is_bot or m.chat.type != "private":
                        continue
                    if secrets.compare_digest((m.text or "").strip().encode(), code.encode()):
                        await bot.get_updates(offset=offset, timeout=0)  # done with this one
                        return m.from_user
                    wrong += not (m.text or "").startswith("/")
    except TimeoutError:
        pass
    return None


if __name__ == "__main__":
    try:
        sys.exit(0 if asyncio.run(connect()) else 1)
    except KeyboardInterrupt:
        print("\nStopped. Nothing was changed.")
