"""Thread-safe Server-Sent Events (SSE) broadcast bus for GeeFox Desktop."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import logging
import threading
import time
from typing import Any

log = logging.getLogger(__name__)


class DesktopEventBus:
    """Bounded fan-out bus allowing sync worker threads and async handlers to notify UI clients."""

    def __init__(self, *, max_queue_size: int = 64) -> None:
        self._lock = threading.Lock()
        self._subscribers: list[tuple[asyncio.AbstractEventLoop, asyncio.Queue[tuple[str, dict[str, Any]] | None]]] = []
        self._max_queue_size = max(8, int(max_queue_size))
        self._closed = False
        self._seq = 0

    def publish(self, event: str, payload: dict[str, Any] | None = None) -> None:
        data = dict(payload or {})
        with self._lock:
            if self._closed or not self._subscribers:
                return
            self._seq += 1
            data.setdefault("seq", self._seq)
            data.setdefault("ts", int(time.time() * 1000))
            targets = list(self._subscribers)

        message = (event, data)
        for loop, queue in targets:
            try:
                if loop.is_closed():
                    continue
                loop.call_soon_threadsafe(self._enqueue, queue, message)
            except RuntimeError:
                pass

    def _enqueue(
        self,
        queue: asyncio.Queue[tuple[str, dict[str, Any]] | None],
        message: tuple[str, dict[str, Any]] | None,
    ) -> None:
        if message is None:
            while not queue.empty():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
            try:
                queue.put_nowait(None)
            except asyncio.QueueFull:
                pass
            return
        if queue.full():
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            queue.put_nowait(message)
        except asyncio.QueueFull:
            pass

    def close(self) -> None:
        """Wake and terminate all active SSE subscribers cleanly on shutdown."""
        with self._lock:
            self._closed = True
            targets = list(self._subscribers)
            self._subscribers.clear()
        for loop, queue in targets:
            try:
                if not loop.is_closed():
                    loop.call_soon_threadsafe(self._enqueue, queue, None)
            except RuntimeError:
                pass

    async def subscribe(self) -> AsyncIterator[tuple[str, dict[str, Any]] | None]:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue(
            maxsize=self._max_queue_size
        )
        with self._lock:
            if self._closed:
                return
            self._subscribers.append((loop, queue))
        try:
            while True:
                item = await queue.get()
                if item is None:
                    return
                yield item
        finally:
            with self._lock:
                try:
                    self._subscribers.remove((loop, queue))
                except ValueError:
                    pass
