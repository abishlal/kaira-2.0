"""An agent's connection to the desk. One request at a time, as one line of JSON each way."""

import asyncio
import json


class Desk:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self._reader, self._writer = reader, writer

    @classmethod
    async def open(cls, path: str) -> "Desk":
        return cls(*await asyncio.open_unix_connection(path, limit=2 ** 22))

    async def __call__(self, do: str, **details) -> dict:
        self._writer.write(json.dumps({"do": do, **details}).encode() + b"\n")
        await self._writer.drain()
        if not (line := await self._reader.readline()):
            raise ConnectionError("the desk closed the connection")
        return json.loads(line)

    def close(self) -> None:
        self._writer.close()
