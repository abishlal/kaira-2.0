"""What the desk can do for an agent. An action that isn't in the desk's list can't happen, whatever an agent asks."""

import json
import re
from dataclasses import dataclass


class Refused(Exception):
    """The desk says no. The text explains why, for the agent or for Kaira."""


class NotNeeded(Refused):
    """It's so already. In the middle of a plan, that's no reason to stop."""


class ActionFailed(Exception):
    """The action was tried and didn't work. The text says how things stand now."""


class StillBusy(Exception):
    """The action goes on somewhere else. `check` will know how it ended."""


@dataclass(frozen=True)
class Card:
    """The facts on a question to the user. Plain code writes them from the exact details, never the agent."""
    title: str     # completes "Friday wants to ..."
    effect: str
    fallback: str  # what happens if it goes wrong
    details: str = ""  # what exactly would be sent, word for word
    risky: bool = False   # needs a second press, like an action that always does
    head: str = ""        # instead of "Friday wants to ...", if it's more news than a wish. Then `effect` is the question
    yes: str = "Yes"      # the words on the buttons
    no: str = "No"


class Action:
    """One kind of change. `before` and `check` only look; `do` is called once per Yes."""
    name = ""
    minutes = 30    # how long a question about it stays open
    risky = False   # needs a second press
    lane = "server"   # only one change at a time in each
    at = ""           # what it is about, if its details name no app. So a plan knows which of its steps belong together
    wants = ""        # "on" or "off", if that's all it does
    always = ""       # only if the user may allow it once and for all: what then stands in the agent's memory

    def clean(self, params: dict) -> dict:
        """Check the details and drop everything unknown. Raises Refused."""
        raise NotImplementedError

    async def exact(self, params: dict) -> dict:
        """The same details, but in the one way that is saved and done. It may look things up. Raises Refused."""
        return params

    async def before(self, params: dict) -> dict:
        """The facts this change is based on. If they differ after the Yes, the user is asked again."""
        raise NotImplementedError

    async def after_yes(self, params: dict, before: dict) -> dict:
        """The facts once more, just before it's done."""
        return await self.before(params)

    def still_fine(self, params: dict, before: dict, facts: dict) -> bool:
        """The facts are different after the Yes, but only in a way that makes it harmless. Then the user isn't asked again."""
        return False

    def card(self, params: dict, before: dict) -> Card:
        raise NotImplementedError

    def leaves(self, params: dict) -> dict:
        """What is different after it, for the steps of a plan that come later. They get it as `will_be` in their `before`."""
        return {}

    async def do(self, params: dict, key: str) -> str:
        """Make the change and return what happened. `key` is different for every Yes."""
        raise NotImplementedError

    def stop(self, params: dict) -> bool:
        """The user wants it stopped while it's being done. Only for what does no harm half done. True: it will be, and `check` says how it ended."""
        return False

    async def check(self, params: dict, before: dict, key: str) -> bool | str | None:
        """After an interruption: was it done? None means that can't be told, and a text says how it went. It can also raise
        ActionFailed or StillBusy."""
        raise NotImplementedError


def canonical(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


HIDDEN = "(hidden)"
CUT = "… (cut off here)"
_SECRETS = [
    (re.compile(r"-----BEGIN [A-Z ]+-----.*?(-----END [A-Z ]+-----|$)", re.S), HIDDEN),
    (re.compile(r"\b\d{8,10}:[\w-]{30,}"), HIDDEN),                                       # Telegram bot
    (re.compile(r"\b(sk-|gh[opsu]_|github_pat_|glpat-|ptr_|xox\w-|AKIA|AIza)[\w-]{10,}"), HIDDEN),
    (re.compile(r"\beyJ[\w-]{10,}\.[\w-]+(\.[\w-]*)?"), HIDDEN),                          # signed login token
    (re.compile(r"(://[^\s/:@]*:)[^\s/@]+@"), rf"\1{HIDDEN}@"),                           # address with a password
    (re.compile(r"(?i)\b(bearer|basic)\s+[\w.~+/=-]{8,}"), rf"\1 {HIDDEN}"),
    # The "+" after a "*" keeps this fast for any text: a long answer from an app must not hold up the desk.
    (re.compile(r"(?i)((?:password|passwd|passphrase|secret|token|api[_-]?key|private[_-]?key)[\w-]*+[\"']?"
                r"\s*+[:=]\s*+)(\"[^\"]*\"|'[^']*'|\S+)"), rf"\1{HIDDEN}"),
]


def _without_secrets(text: str) -> str:
    for pattern, instead in _SECRETS:
        text = pattern.sub(instead, text)
    return text


def size(text: str) -> int:
    """The length as Telegram counts it: an emoji is two."""
    return len(text.encode("utf-16-le", "replace")) // 2


def answer_text(text, limit: int) -> str:
    """For Kaira or an agent to read: with its line breaks, and without passwords or keys."""
    text = "".join(c if c.isprintable() or c in "\n\u200d" else " " for c in _without_secrets(str(text or ""))).strip()
    return text if len(text) <= limit else text[:limit] + CUT


def clean_text(text, limit: int) -> str:
    """One line without passwords or keys. An agent's text can't imitate the lines of a card this way."""
    text = _without_secrets(str(text or ""))
    text = " ".join("".join(c if c.isprintable() else " " for c in text).split())
    return text if len(text) <= limit else text[:limit - 1] + "…"
