"""The smallest other client: no browser, no sound, no touch. It writes one line to Kaira, and prints her answer and her moods.

    docker compose exec -T backend python tests/another_client.py "hello, how are you?"

The README describes all messages under "Another client".
"""

import asyncio
import json
import sys

import websockets


async def main(line: str, address: str = "ws://localhost:8000/ws") -> None:
    async with websockets.connect(address, max_size=None) as ws:
        asked = False
        async for message in ws:
            if isinstance(message, bytes):   # her voice
                continue
            m = json.loads(message)
            if m["type"] == "mood":          # always the first thing after hello and what the client can show
                print("mood:", m["value"], flush=True)
                if not asked:
                    asked = True
                    await ws.send(json.dumps({"type": "text", "text": line}))
            elif m["type"] == "transcript" and m["final"]:
                print(f"{m['role']}:", m["text"], flush=True)
            elif m["type"] == "error":
                print("error:", m["message"], flush=True)
            elif asked and m == {"type": "state", "value": "idle"}:
                return


if __name__ == "__main__":
    asyncio.run(main(*sys.argv[1:3]))
