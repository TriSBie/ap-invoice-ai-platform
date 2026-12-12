"""Inbound-only fixed destinations for loopback tests of an internal network."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

_BIND = "0.0.0.0"  # noqa: S104 - probe joins only harness networks; host side loopback-published


async def pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    finally:
        writer.close()


async def forward(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    host: str,
    port: int,
) -> None:
    try:
        upstream, output = await asyncio.open_connection(host, port)
        await asyncio.gather(pipe(reader, output), pipe(upstream, writer))
    except OSError:
        writer.close()


def _handler(
    host: str, port: int
) -> Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await forward(reader, writer, host, port)

    return handle


async def main() -> None:
    servers: list[asyncio.Server] = []
    for port, host in [
        (3025, "greenmail"),
        (3143, "greenmail"),
        (8080, "greenmail"),
        (5678, "n8n"),
        (8000, "api"),
    ]:
        servers.append(await asyncio.start_server(_handler(host, port), _BIND, port))
    await asyncio.gather(*(s.serve_forever() for s in servers))


if __name__ == "__main__":
    asyncio.run(main())
