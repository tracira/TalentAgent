import asyncio
from collections.abc import Callable

from fastapi import Request


async def off_loop[T, *Ts](request: Request, work: Callable[[*Ts], T], *args: *Ts) -> T:
    """Run CPU-bound work (embedding) in a thread so other requests keep being served.

    A semaphore caps how many run at once; more would only contend for the same cores.
    """
    async with request.app.state.embed_slots:
        return await asyncio.to_thread(work, *args)
