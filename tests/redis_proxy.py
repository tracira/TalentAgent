"""A TCP proxy in front of Redis (or Postgres), so a test can take it away and give it back."""

import asyncio
from typing import Literal
from urllib.parse import urlsplit


class RedisProxy:
    def __init__(self, target_url: str) -> None:
        target = urlsplit(target_url)
        self._host, self._port = target.hostname or "localhost", target.port or 6379
        self._database = target.path or "/0"
        self._mode: Literal["up", "down", "hang"] = "up"
        self._writers: set[asyncio.StreamWriter] = set()
        self.bytes_from_clients = 0  # grows whenever the application talks to Redis

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]
        self.url = f"redis://127.0.0.1:{self.port}{self._database}"

    def up(self) -> None:
        self._mode = "up"

    def down(self) -> None:
        """Connections are dropped at once, as when the server is gone."""
        self._mode = "down"
        for writer in self._writers:
            writer.close()

    def hang(self) -> None:
        """Connections stay open and nothing is answered, as with a stuck server."""
        self._mode = "hang"

    async def stop(self) -> None:
        self._server.close()
        for writer in self._writers:
            writer.close()
        await self._server.wait_closed()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self._mode == "down":
            writer.close()
            return
        upstream_reader, upstream_writer = await asyncio.open_connection(self._host, self._port)
        self._writers |= {writer, upstream_writer}
        await asyncio.gather(
            self._pipe(reader, upstream_writer, from_client=True),
            self._pipe(upstream_reader, writer, from_client=False),
        )

    async def _pipe(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, *, from_client: bool
    ) -> None:
        try:
            while data := await reader.read(65536):
                if from_client:
                    self.bytes_from_clients += len(data)
                if self._mode == "up":
                    writer.write(data)
                    await writer.drain()
        except OSError:
            pass
        finally:
            writer.close()
