"""What the makers of an app write about its new versions. Friday reads it before it says whether an update is worth it.

Only GitHub is asked, without signing in, and only about the project whose address stands on the server's list. It's text from strangers, so
in a turn in which Friday read it, it can't keep anything in mind (see memory.py), and as always nothing happens without the user's yes.
"""

import json
import re

import httpx2

from actions import Refused, answer_text, clean_text
from versions import moment, parts

API = "https://api.github.com"
PLACE = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+)/releases/tag/(.*)\{version\}")
LIMIT_S = 20
MOST_BYTES = 4_000_000
MOST_VERSIONS = 12
LETTERS, LEAST, ALL_LETTERS = 4000, 1200, 10_000   # of one version, if it's the only one or one of many, and of the whole answer


class News:
    def __init__(self, hands, transport: httpx2.AsyncBaseTransport | None = None):
        self._hands, self._transport = hands, transport   # the second one is only for testing

    async def look(self, params: dict) -> str:
        """`name`: the app. `text`: one version, otherwise all that came after the one that runs."""
        _, app = await self._hands.app(str(params.get("name") or ""))
        if not (found := PLACE.match(app.get("news") or "")):
            raise Refused(f"I don't know where the makers of {app['name']} write about new versions. If it's the user's own app, nobody else does.")
        project, before = found.groups()
        now, one = parts(app["version"])[1], parts(clean_text(params.get("text"), 40).removeprefix(before))[1]
        rows = []
        for r in await self._releases(project):
            tag = str(r.get("tag_name") or "")
            number = parts(tag.removeprefix(before))[1]
            if not r.get("draft") and not r.get("prerelease") and number and (number == one if one else len(number) == len(now) and number > now):
                rows.append((number, tag, r))
        if not rows:
            return f"The makers of {app['name']} write nothing about {'this version' if one else 'a version after ' + app['version']}."
        rows.sort(key=lambda r: (r[0][0] == now[0], r[0]), reverse=True)   # a big step matters less than what can be had easily
        left, each = ALL_LETTERS, min(LETTERS, max(LEAST, ALL_LETTERS // len(rows)))
        said = [f"what the makers of {app['name']} write about {'it' if one else 'each version after ' + app['version']}, the newest first and big steps last. "
                "It's only information"]
        for _, tag, r in rows[:MOST_VERSIONS]:
            at = moment(r.get("published_at"))
            text = plain(str(r.get("body") or ""))[:max(200, min(each, left))]
            left -= len(text)
            said.append(f"## {clean_text(tag, 60)}, from {(r.get('published_at') or '')[:10] if at else 'an unknown day'}\n{text or 'nothing'}")
        if len(rows) > MOST_VERSIONS:
            said.append(f"and {len(rows) - MOST_VERSIONS} older ones")
        return answer_text("\n\n".join(said), ALL_LETTERS + 4000)

    async def _releases(self, project: str) -> list[dict]:
        url = f"{API}/repos/{project}/releases?per_page=40"
        try:
            async with httpx2.AsyncClient(transport=self._transport, timeout=LIMIT_S, headers={"Accept": "application/vnd.github+json"}) as http:
                for _ in range(2):   # a project that moved has one other address there
                    async with http.stream("GET", url) as r:
                        if r.status_code in (301, 302, 307, 308) and (to := r.headers.get("location", "")).startswith(f"{API}/"):
                            url = to
                            continue
                        if r.status_code != 200:
                            break
                        text = b""
                        async for more in r.aiter_bytes():
                            text += more
                            if len(text) > MOST_BYTES:
                                raise ValueError("too long")
                        found = json.loads(text)
                        return [f for f in found if isinstance(f, dict)] if isinstance(found, list) else []
        except (httpx2.HTTPError, ValueError):
            pass
        raise Refused("GitHub can't tell what is new right now.")


def plain(text: str) -> str:
    """Without pictures, addresses and the marks around words."""
    text = re.sub(r"<!--.*?-->|!\[[^\]]*\]\([^)]*\)|<[^>]+>", "", text, flags=re.S)
    text = re.sub(r"\[(\[?[^\]]*\]?)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"https?://\S+|[*`]{1,3}(?=\S)|(?<=\S)[*`]{1,3}|\r", "", text)
    return re.sub(r"\n\s*\n+", "\n", text).strip()
