"""The desk's eyes on the user's server.

A small fixed script on the server answers a few words through a socket file, and can change nothing. It runs only while it
is asked. The desk has no access to Docker or to the server's files. The script isn't in this project, because it shows how
that server is built.
"""

import asyncio
import re
from datetime import UTC, datetime
from functools import partial

from actions import Refused, answer_text, clean_text

WORDS = ("overview", "usage", "logs", "setup", "backup", "updates", "security", "starts", "logins", "space")
WITH_NAME = ("logs", "setup")
LIMIT_S = 40
MOST_HOURS = 31 * 24   # that an app's messages are searched
MOST = 12_000   # letters of an answer that an agent gets


class TooOld(Refused):
    """This needs a newer script."""


class Eyes:
    def __init__(self, path: str):
        self._path = path
        self.looks = {word: partial(self.look, word) for word in WORDS}

    async def look(self, word: str, params: dict) -> str:
        """`name`: whose messages or setup. For messages also a `text` that has to stand in them, and how many `hours` back."""
        name = str(params.get("name") or "").strip() if word in WITH_NAME else ""
        if word in WITH_NAME and not re.fullmatch(r"[A-Za-z0-9][\w.-]{0,80}", name):
            raise Refused(f"For {word}, 'name' has to be the exact name of an app's container, as the overview shows it.")
        ask = f"{word} {name}".strip()
        if word == "logs" and (params.get("text") or params.get("hours")):
            try:
                hours = min(max(int(params.get("hours") or 24), 1), MOST_HOURS)
            except (TypeError, ValueError):
                raise Refused("'hours' has to be a number.") from None
            ask = f"search {name} {hours} {clean_text(params.get('text'), 80)}".strip()
        try:
            async with asyncio.timeout(LIMIT_S):
                reader, writer = await asyncio.open_unix_connection(self._path)
                try:
                    writer.write(ask.encode() + b"\n")
                    await writer.drain()
                    text = b""
                    while len(text) < 2 ** 20 and (more := await reader.read(2 ** 16)):
                        text += more
                finally:
                    writer.close()
        except (OSError, TimeoutError):
            raise Refused("The server can't be looked at right now.") from None
        text = own_clock(answer_text(text.decode("utf-8", "replace"), 2 ** 20))
        if not text:
            raise Refused("The server gave no answer.")
        if text.startswith("I only know:"):
            raise TooOld("The script on the server is older than this desk, so I can't see that yet.")
        return text if len(text) <= MOST else "(only the latest part)\n" + text[-MOST:]


def own_clock(text: str) -> str:
    """The same text with the times of the user's own clock. Docker gives all its times in UTC."""
    def own(time: re.Match) -> str:
        try:
            return f"{datetime.fromisoformat(time[1]).replace(tzinfo=UTC).astimezone():%Y-%m-%d %H:%M}"
        except ValueError:   # an app can write anything into its messages
            return time[0]
    text = re.sub(r"\b(\d{4}-\d\d-\d\d \d\d:\d\d) UTC\b", own, text)
    if text.partition("\n")[0].endswith(", times are UTC"):   # an app's messages, each one after its time
        text = re.sub(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d)(:\d\d)?(?= )", own, text.replace(", times are UTC", "", 1), flags=re.M)
    return text
