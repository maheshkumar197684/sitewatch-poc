"""In-process pub/sub used by the SSE endpoint (Task 9)."""

import asyncio
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Event:
    kind: str
    data: dict[str, Any] = field(default_factory=lambda: {})


class Subscription:
    """Async iterator over events; drops the oldest event when its queue is full."""

    def __init__(self, bus: "EventBus", maxsize: int) -> None:
        self._bus = bus
        self._queue: asyncio.Queue[Event] = asyncio.Queue(maxsize=maxsize)
        self._closed = False

    def _deliver(self, event: Event) -> None:
        if self._closed:
            return
        if self._queue.full():
            self._queue.get_nowait()
        self._queue.put_nowait(event)

    def __aiter__(self) -> "Subscription":
        return self

    async def __anext__(self) -> Event:
        if self._closed and self._queue.empty():
            raise StopAsyncIteration
        return await self._queue.get()

    async def aclose(self) -> None:
        self.close()

    def close(self) -> None:
        self._closed = True
        self._bus._remove(self)  # pyright: ignore[reportPrivateUsage]


class EventBus:
    def __init__(self, queue_size: int = 100) -> None:
        self._queue_size = queue_size
        self._subs: list[Subscription] = []
        self._loop: asyncio.AbstractEventLoop | None = None

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def subscribe(self) -> Subscription:
        sub = Subscription(self, self._queue_size)
        self._subs.append(sub)
        return sub

    def _remove(self, sub: Subscription) -> None:
        if sub in self._subs:
            self._subs.remove(sub)

    def publish(self, kind: str, data: dict[str, Any]) -> None:
        """Thread-safe; callable from sync handlers running in the threadpool."""
        if not self._subs:
            return
        loop = self._loop
        if loop is None:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return
        event = Event(kind, data)
        loop.call_soon_threadsafe(self._fanout, event)

    def _fanout(self, event: Event) -> None:
        for sub in list(self._subs):
            sub._deliver(event)  # pyright: ignore[reportPrivateUsage]
