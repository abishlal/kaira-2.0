"""Which newer versions of an app there are, and what one is like. The desk asks the place where its image comes from, without signing in
there. It only reads descriptions, some kilobytes each, and never downloads an image."""

import asyncio
import hashlib
import re
from collections.abc import Awaitable, Callable
from datetime import datetime

import httpx2

from actions import Refused

HUB, HUB_PASSES = "registry-1.docker.io", "https://auth.docker.io/"
PAGES = 60          # of up to 1000 names each. Some apps have more than 20, because every try of their makers is on the list
KIND = re.compile(r"(\D*)(\d+(?:\.\d+)*)(.*)", re.S)
STORES = {"postgres", "postgresql", "redis", "valkey", "mariadb", "mysql", "mongo"}   # each belongs to an app, which needs a certain one
AT_ONCE = 4         # questions to such places
LIMIT_S = 40        # then the rest counts as not looked up
WAITS = (1, 3, 0)   # seconds between the tries, if a place has too many questions at once or doesn't answer
MANY = ("application/vnd.oci.image.index.v1+json", "application/vnd.docker.distribution.manifest.list.v2+json")   # one for each kind of computer
ONE = ("application/vnd.oci.image.manifest.v1+json", "application/vnd.docker.distribution.manifest.v2+json")


def parts(version: str) -> tuple[str, tuple[int, ...], str]:
    """What stands before the numbers, the numbers, and what stands after them: `v3.4.0-alpine`."""
    m = KIND.fullmatch(version)
    return (m[1], tuple(int(n) for n in m[2].split(".")), m[3]) if m else (version, (), "")


def is_newer(old: str, new: str) -> bool:
    """Only versions of the same kind can be compared: `1.36` moves on by itself, and `1.36.0-beta` isn't finished."""
    a, b = parts(old), parts(new)
    return bool(a[1]) and (a[0], len(a[1]), a[2]) == (b[0], len(b[1]), b[2]) and b[1] > a[1]


def big_step(old: str, new: str) -> bool:
    return parts(old)[1][:1] != parts(new)[1][:1]


def goes_on(now: str, tag: str) -> bool:
    """`8.2` stands for the newest `8.2.…`, so it says little about what runs."""
    a, b = parts(now), parts(tag)
    return bool(a[1]) and (a[0], a[2]) == (b[0], b[2]) and len(b[1]) > len(a[1]) and b[1][:len(a[1])] == a[1]


def moment(said) -> float | None:
    """When something was made. None if that's no real date; some write 1970."""
    try:
        at = datetime.fromisoformat(re.sub(r"(\.\d{1,6})\d*", r"\1", said).replace("Z", "+00:00"))
        return at.timestamp() if at.year >= 2015 and at.tzinfo else None
    except (TypeError, ValueError):
        return None


class NotThere(Refused):
    """There's no such version or image, nobody may see it, or its description can't be understood. Asking again doesn't help."""


class Versions:
    def __init__(self, transport: httpx2.AsyncBaseTransport | None = None, login: Callable[[], tuple[str, str] | None] = lambda: None):
        self._transport = transport   # only for testing
        self._login = login           # the user's name on Docker Hub and a key that may only read, if they gave one
        self._few = asyncio.Semaphore(AT_ONCE)
        self._read: dict[tuple[str, str], dict] = {}

    async def newer(self, image: str, now: str) -> list[str]:
        """All versions of the same kind that are newer, the newest one last."""
        return sorted((t for t in await self._names(image, now) if is_newer(now, t)), key=parts)

    async def _names(self, image: str, now: str) -> set[str]:
        """The names of its versions that say something about the one that runs."""
        host, name = place(image)
        # GitHub sorts by age, so everything newer comes after the one that runs. Some lists there have thousands of names.
        after = f"&last={now}" if host == "ghcr.io" and len(parts(now)[1]) > 2 else ""
        return await self._listed(host, name, lambda t: is_newer(now, t) or goes_on(now, t), after)

    async def numbers(self, image: str, shape: re.Pattern) -> list[str]:
        """All its versions with a number of this shape, the newest one last."""
        async with self._few:
            return sorted(await self._listed(*place(image), shape.fullmatch), key=lambda t: parts(t)[1])

    async def _listed(self, host: str, name: str, fits: Callable[[str], object], after: str = "") -> set[str]:
        path = f"/v2/{name}/tags/list?n=1000{after}"
        found: set[str] = set()
        try:
            async with self._there(host) as http:
                get = _reader(http, name, self._login)
                for _ in range(PAGES):
                    r = await get(path)
                    found |= {t for t in r.json().get("tags") or [] if fits(t)}
                    if not (more := re.match(r'<(?:https?://[^/>]+)?(/v2/[^>]+)>; *rel="?next', r.headers.get("Link", ""))):
                        break
                    path = more[1]
                else:
                    raise Refused("Its list of versions is too long, so I can't tell which one is the newest.")
        except (httpx2.HTTPError, OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            raise (NotThere if _hidden(e) else Refused)("I can't look up its versions right now.") from None
        return found

    def _there(self, host: str) -> httpx2.AsyncClient:
        address = f"{'http' if host.split(':')[0] in ('localhost', '127.0.0.1') else 'https'}://{host}"
        return httpx2.AsyncClient(base_url=address, timeout=15, trust_env=False, transport=self._transport)

    async def described(self, image: str, version: str, often: bool = False) -> dict:
        """What the makers wrote down about one version: when it was made, its settings, how big it is to download (`bytes`), and its
        fingerprints (`print`, and `one` for a usual computer). `often`: it first asks whether anything changed. Docker Hub counts that
        as nothing, and reading a description as a download, of which there are only some in an hour."""
        host, name = place(image)
        try:
            async with asyncio.timeout(LIMIT_S), self._few, self._there(host) as http:
                get = _reader(http, name, self._login)
                path, kinds = f"/v2/{name}/manifests/{version}", (*MANY, *ONE)
                if often:
                    now = (await get(path, *kinds, method="HEAD")).headers.get("Docker-Content-Digest", "")
                    if known := self._read.get((name, now)):
                        return known
                r = await get(path, *kinds)
                one, whole = r.json(), f"sha256:{hashlib.sha256(r.content).hexdigest()}"
                usual = whole
                if all_ := one.get("manifests"):   # one for each kind of computer. The user's server is a usual one
                    fits = [m for m in all_ if (m.get("platform") or {}).get("os") == "linux"]
                    one = min(fits, key=lambda m: m["platform"].get("architecture") != "amd64")
                    usual = one["digest"]
                    one = (await get(f"/v2/{name}/manifests/{usual}", *ONE)).json()
                about = (await get(f"/v2/{name}/blobs/{one['config']['digest']}")).json()
                found = {**about, "bytes": sum(int(part["size"]) for part in one["layers"]), "print": whole, "one": usual}
                if often:
                    self._read = {k: v for k, v in self._read.items() if k[0] != name} | {(name, whole): found}
                return found
        except (ValueError, KeyError, TypeError, AttributeError):
            raise NotThere("I can't read what its makers wrote about this version.") from None
        except (httpx2.HTTPError, OSError, TimeoutError) as e:
            if _hidden(e):
                raise NotThere("There's no such version.") from None
            raise Refused("I can't look up this version right now.") from None

    async def made(self, image: str, version: str) -> float | None:
        """When it was made. None if its makers didn't write that down."""
        try:
            return moment((await self.described(image, version)).get("created"))
        except NotThere:
            return None

    async def about(self, image: str, now: str, all_newer: bool = False) -> tuple[bool, str]:
        """In words: how the version that runs compares with what there is. And whether there's a newer one."""
        if image.rpartition("/")[2] in STORES:
            return False, f"{now}. It keeps another app's data and gets its version together with that app, so never offer it alone"
        if not parts(now)[1]:
            return False, (f"runs as '{now}', without a version number. If it's one of the user's own images, only 'my-images' knows whether "
                           "that's the newest one, so look there before you answer. For any other there's no way to tell. Without a number "
                           "there's no way back after an update either")
        try:
            async with asyncio.timeout(LIMIT_S), self._few:
                names = await self._names(image, now)
        except (Refused, TimeoutError):
            return False, f"{now}. Whether there's a newer one can't be looked up right now"
        newer = sorted((t for t in names if is_newer(now, t)), key=parts)
        half = ", but that's only half a version number, so nobody can see here how old it is" if any(goes_on(now, t) for t in names) else ""
        if not newer:
            return False, f"{now}, the newest{half}"
        same, big = [v for v in newer if not big_step(now, v)], [v for v in newer if big_step(now, v)]
        more = f" (also newer: {', '.join(same[-6:-1])})" if all_newer and same[1:] else ""
        return True, "; ".join([f"{now}{half}", *([f"newest without a big step: {same[-1]}{more}"] if same else []),
                                *([f"newest of all, with a big step: {big[-1]}"] if big else [])])


def _busy(r: httpx2.Response) -> bool:
    return r.status_code == 429 or r.status_code >= 500


def _hidden(e: Exception) -> bool:
    """For Docker Hub, something private and something that doesn't exist are the same."""
    return isinstance(e, httpx2.HTTPStatusError) and e.response.status_code in (401, 403, 404)


def _reader(http: httpx2.AsyncClient, name: str, login: Callable[[], tuple[str, str] | None]):
    """Reads from one image's place, with the pass that anybody gets. It tries again if that can help."""
    headers: dict[str, str] = {}

    async def once(path: str, kinds: tuple[str, ...], method: str) -> httpx2.Response:
        r = await http.request(method, path, headers={**headers, **({"Accept": ", ".join(kinds)} if kinds else {})})
        for _ in range(3):   # its files are often somewhere else. The pass is only for the place itself
            if not (r.is_redirect and (to := r.headers.get("Location", "")).startswith("https://")):
                break
            r = await http.get(to)
        return r

    async def get(path: str, *kinds: str, method: str = "GET") -> httpx2.Response:
        for wait in WAITS:
            try:
                r = await once(path, kinds, method)
                if r.status_code == 401 and not headers:
                    headers["Authorization"] = f"Bearer {await _pass(http, r.headers.get('WWW-Authenticate', ''), name, login())}"
                    r = await once(path, kinds, method)
                if not _busy(r):
                    break
            except (httpx2.TransportError, httpx2.HTTPStatusError) as e:   # the second one: no pass right now
                if not wait or (isinstance(e, httpx2.HTTPStatusError) and not _busy(e.response)):
                    raise
            await asyncio.sleep(wait)
        r.raise_for_status()
        return r
    return get


async def _pass(http: httpx2.AsyncClient, said: str, name: str, login: tuple[str, str] | None) -> str:
    """A pass for reading that anybody gets. The user's own key goes to Docker Hub only."""
    given = dict(re.findall(r'(\w+)="([^"]*)"', said))
    if not given.get("realm", "").startswith("https://"):
        raise ValueError("no way to get a pass")
    mine = httpx2.BasicAuth(*login) if login and http.base_url.host == HUB and given["realm"].startswith(HUB_PASSES) else None
    r = await http.get(given["realm"], params={"service": given.get("service", ""), "scope": f"repository:{name}:pull"}, auth=mine)
    r.raise_for_status()
    return r.json().get("token") or r.json()["access_token"]


def place(image: str) -> tuple[str, str]:
    """`you/app` is on Docker Hub, `ghcr.io/you/app` is not."""
    first, _, rest = image.partition("/")
    if rest and ("." in first or ":" in first or first == "localhost"):
        return (HUB, rest if "/" in rest else f"library/{rest}") if first in ("docker.io", "index.docker.io") else (first, rest)
    return HUB, image if rest else f"library/{image}"


class Newest:
    """What Friday sees under `versions`: what runs on the server, and what there is instead. This only looks, so it covers every app and
    not only those that may be changed."""

    def __init__(self, versions: Versions, overview: Callable[[str, dict], Awaitable[str]],
                 known_as: Callable[[str], Awaitable[list[str]]] | None = None):
        self._versions, self._overview, self._known_as = versions, overview, known_as

    async def look(self, params: dict) -> str:
        apps: dict[tuple[str, str], list[str]] = {}
        for container, image in re.findall(r"^(\S+) \| (\S+) \| [^|]+ \| \d+$", await self._overview("overview", {}), re.M):
            name, colon, tag = image.rpartition(":")
            apps.setdefault((name, tag) if colon and "/" not in tag else (image, "latest"), []).append(container)
        said = str(params.get("name") or "").strip()
        if said:
            apps = await self._called(said, apps)
        found = await asyncio.gather(*(self._versions.about(*app, all_newer=bool(said)) for app in apps))
        lines = {newer: [f"{', '.join(names)}: {text}" for names, (is_it, text) in zip(apps.values(), found) if is_it == newer]
                 for newer in (True, False)}
        if said:
            return "\n".join(lines[True] + lines[False])
        return "\n".join(["## there is a newer version", *(lines[True] or ["none"]), "", "## no newer version, or nobody can tell",
                          *(lines[False] or ["none"])])

    async def _called(self, said: str, apps: dict) -> dict:
        """The apps with this name: exactly, or as the server's list calls them, or with the name as a part."""
        plain = lambda name: re.sub(r"[\W_]+", "", name.lower())   # noqa: E731
        names = [c for all_ in apps.values() for c in all_]
        fit = [c for c in names if plain(c) == plain(said)]
        if not fit and self._known_as:
            try:
                fit = [c for c in await self._known_as(said) if c in names]
            except Refused:
                pass   # not on that list, which is short
        if not (fit := fit or [c for c in names if plain(said) and plain(said) in plain(c)]):
            raise Refused(f"There's no app called '{said[:60]}'. There are: {', '.join(sorted(names))}.")
        return {app: [c for c in all_ if c in fit] for app, all_ in apps.items() if set(all_) & set(fit)}
