"""Can the user's websites be reached from outside? The desk asks for each one through the internet, like a visitor does.

It tells three things apart: the app behind a website, the tunnel that leads to the server (Cloudflare answers 530 if there's none), and the
internet at home. Which websites there are stands on the server's list ("sites"). Without that, this is off. One small request for each,
and nothing of a page is read.
"""

import asyncio
import re
import time

import httpx2

from actions import Refused, clean_text

LIMIT_S = 20
LIST_S = 6 * 3600   # for this long the desk remembers which websites there are
OTHERS = ("https://1.1.1.1/cdn-cgi/trace", "https://www.gstatic.com/generate_204")   # if none of them answers, it's the internet at home
FINE, TUNNEL, GONE = "fine", "its tunnel is off", ("its name can't be found", "its certificate isn't valid", "no answer")
APP = "the app behind it doesn't answer"
ONLINE = "internet at home: "


class Off(Refused):
    """There's nothing to look at, and that's no problem."""


class Sites:
    def __init__(self, hands, transport: httpx2.AsyncBaseTransport | None = None):
        self._hands, self._transport = hands, transport   # the second one is only for testing
        self._list: tuple[float, list[dict], str] = (0, [], "")
        self.looks = {"sites": self.look}

    async def _known(self) -> tuple[list[dict], str]:
        """The websites, and the container of the tunnel."""
        at, sites, tunnel = self._list
        if not sites or time.time() - at > LIST_S:
            answer = await self._hands.look(do="apps") if self._hands else {}
            sites = [s for s in answer.get("sites") or [] if re.fullmatch(r"https?://[^\s/?#@]+(/\S*)?", str(s.get("address")))]
            self._list = (time.time(), sites, tunnel := str(answer.get("tunnel") or "-"))
        if not sites:
            raise Off("The server's list has no addresses of websites, so I can't check whether they can be reached from outside.")
        return sites, tunnel

    async def look(self, _params: dict) -> str:
        """One line for each: its name, the container that a fault would come from, and how it is."""
        sites, tunnel = await self._known()
        async with httpx2.AsyncClient(timeout=LIMIT_S, trust_env=False, transport=self._transport, headers={"User-Agent": "website-check"}) as http:
            how = await asyncio.gather(*(self._ask(http, s["address"]) for s in sites))
            online = not set(how) & set(GONE) or any([await self._ask(http, other) not in GONE for other in OTHERS])
        rows = [" | ".join(clean_text(x, 80).replace("|", "/") for x in (s.get("name") or "A website", tunnel if h == TUNNEL else s.get("container") or "-", h))
                for s, h in zip(sites, how)]
        bad = [row.split(" | ")[0] for row, h in zip(rows, how) if h != FINE]   # said right at the start, so that Friday needn't count
        count = (f"all {len(rows)} are fine" if not bad else f"NOT fine: {', '.join(bad)}. Fine: {len(rows) - len(bad)} of {len(rows)}" if online
                 else "how they are can't be told")
        return "\n".join([f"the user's websites, asked for through the internet like a visitor does. {count}", "name | its container | how it is", *rows,
                          ONLINE + ("works" if online else "off, so nobody can tell from here how the websites are")])

    @staticmethod
    async def _ask(http: httpx2.AsyncClient, address: str) -> str:
        try:
            async with http.stream("GET", address) as r:   # only the answer's first line counts, so nothing of the page is loaded
                code = r.status_code
        except httpx2.HTTPError as e:
            said = str(e)
            return GONE[1] if "CERTIFICATE" in said.upper() else GONE[0] if re.search(r"Errno -\d|name resolution|not known|getaddrinfo", said) else GONE[2]
        if code == 530:
            return TUNNEL
        return APP if code in (502, 504, *range(520, 530)) else f"the app answers with an error ({code})" if code >= 500 else FINE


def read_sites(text: str) -> tuple[list[tuple[str, str, str]], bool]:
    _how_many, _columns, *rows, last = text.splitlines()
    return [tuple(row.split(" | ")) for row in rows], last == ONLINE + "works"
