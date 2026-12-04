"""Stop upstream work when the downstream HTTP connection closes."""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from typing import Any, TypeVar

from starlette.types import Receive

T = TypeVar("T")


async def _wait_for_disconnect(receive: Receive) -> None:
    while (await receive())["type"] != "http.disconnect":
        pass


async def while_connected(receive: Receive, operation: Coroutine[Any, Any, T]) -> T | None:
    """Race an upstream request against disconnect after consuming the request body."""
    upstream = asyncio.create_task(operation)
    downstream = asyncio.create_task(_wait_for_disconnect(receive))
    try:
        finished, _ = await asyncio.wait({upstream, downstream}, return_when=asyncio.FIRST_COMPLETED)
        if downstream in finished:
            downstream.result()
            return None
        return upstream.result()
    finally:
        for task in (upstream, downstream):
            if not task.done():
                task.cancel()
        await asyncio.gather(upstream, downstream, return_exceptions=True)
