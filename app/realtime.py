"""In-process pub/sub for pushing live item changes to connected browsers over SSE.

Good for a single uvicorn worker (dev + small prod). To scale horizontally, swap
publish()/subscribe() for Postgres LISTEN/NOTIFY on a dedicated connection so every
app instance sees every change. The webhook processor calls publish(); the
/api/stream SSE endpoint calls subscribe().
"""
from __future__ import annotations

import asyncio
import json


class Broadcaster:
    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue] = set()

    async def subscribe(self):
        q: asyncio.Queue = asyncio.Queue(maxsize=100)
        self._subscribers.add(q)
        try:
            while True:
                yield await q.get()
        finally:
            self._subscribers.discard(q)

    def publish(self, event: dict) -> None:
        data = json.dumps(event)
        for q in list(self._subscribers):
            try:
                q.put_nowait(data)
            except asyncio.QueueFull:
                pass  # a slow client shouldn't block the pipeline

    @property
    def listeners(self) -> int:
        return len(self._subscribers)


broadcaster = Broadcaster()
