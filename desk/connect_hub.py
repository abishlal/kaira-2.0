"""Only if some of your images on Docker Hub are private: lets the desk read what Docker Hub tells about them. Run it once, in your own
terminal (see the README).

The key is typed here and saved in the desk's own storage. It's never shown, and goes to Docker Hub only. It has to be one that may only read.
"""

import asyncio
import base64
import getpass
import json
import os
import re
import sys
from pathlib import Path

import httpx2

from versions import HUB, HUB_PASSES

FILE = Path(os.environ.get("DESK_DATA", "/data")) / "hub.json"
NAME = r"[a-z0-9][a-z0-9._-]{0,200}"


async def connect(ask=input, ask_key=getpass.getpass, say=print, transport=None) -> bool:
    say("Make the key on Docker Hub, under Account settings, Personal access tokens, with the right \"Read-only\".")
    image = ask("One of your private images, as name/image: ").strip().lower()
    if not re.fullmatch(f"{NAME}/{NAME}", image):
        say("That doesn't look like name/image. Nothing was saved.")
        return False
    login = (ask("Your name on Docker Hub: ").strip().lower(), ask_key("Paste the key, then press Enter (it stays invisible): ").strip())
    try:
        async with httpx2.AsyncClient(timeout=20, trust_env=False, transport=transport) as http:
            # It asks for more than it needs, because the answer tells what this key may do.
            r = await http.get(f"{HUB_PASSES}token", params={"service": "registry.docker.io", "scope": f"repository:{image}:pull,push"},
                               auth=httpx2.BasicAuth(*login))
            if r.status_code == 401:
                say("Docker Hub doesn't know this name with this key. Nothing was saved.")
                return False
            r.raise_for_status()
            given = r.json()["token"]
            if (may := _may(given)) - {"pull"}:
                say("This key may also change your images. Please make one that may only read. Nothing was saved.")
                return False
            r = await http.get(f"https://{HUB}/v2/{image}/tags/list", headers={"Authorization": f"Bearer {given}"})
            if not may or r.status_code in (401, 403, 404):
                say(f"With this key, Docker Hub doesn't show {image}. Nothing was saved.")
                return False
            r.raise_for_status()
    except (httpx2.HTTPError, ValueError, LookupError, TypeError, AttributeError) as e:
        say(f"Docker Hub can't be reached ({type(e).__name__}). Nothing was saved.")
        return False
    tmp = FILE.with_suffix(".tmp")
    tmp.touch(mode=0o600)
    tmp.write_text(json.dumps({"user": login[0], "token": login[1]}))
    tmp.replace(FILE)
    say("The key works, and it can only read. You're done here.")
    return True


def _may(given: str) -> set[str]:
    """What Docker Hub's pass allows. It stands in its middle part."""
    middle = given.split(".")[1]
    said = json.loads(base64.urlsafe_b64decode(middle + "=" * (-len(middle) % 4)))
    return {a for one in said.get("access") or [] for a in one.get("actions") or []}


if __name__ == "__main__":
    try:
        sys.exit(0 if asyncio.run(connect()) else 1)
    except KeyboardInterrupt:
        print("\nStopped. Nothing was changed.")
