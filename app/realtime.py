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
        self._who: dict[asyncio.Queue, str] = {}  # subscriber -> signed-in email (lowercased)

    async def subscribe(self, who: str | None = None):
        """`who` = the subscriber's email; it decides which copy of a scoped event
        (publish(only_for=...)) this stream receives."""
        q: asyncio.Queue = asyncio.Queue(maxsize=100)
        self._subscribers.add(q)
        self._who[q] = (who or "").strip().lower()
        try:
            while True:
                yield await q.get()
        finally:
            self._subscribers.discard(q)
            self._who.pop(q, None)

    def publish(self, event: dict, *, only_for=None, others: dict | None = None) -> None:
        """Push `event` to every subscriber. With `only_for` (emails) the full event
        goes to those people's streams only; everyone else gets `others` (a copy
        with the personal details removed) or, when that is None, nothing."""
        data = json.dumps(event)
        if only_for is None:
            targets = [(q, data) for q in list(self._subscribers)]
        else:
            allowed = {(e or "").strip().lower() for e in only_for} - {""}
            other_data = json.dumps(others) if others is not None else None
            targets = [
                (q, data if self._who.get(q) in allowed else other_data)
                for q in list(self._subscribers)
            ]
        for q, payload in targets:
            if payload is None:
                continue
            try:
                q.put_nowait(payload)
            except asyncio.QueueFull:
                pass  # a slow client shouldn't block the pipeline

    @property
    def listeners(self) -> int:
        return len(self._subscribers)


broadcaster = Broadcaster()
