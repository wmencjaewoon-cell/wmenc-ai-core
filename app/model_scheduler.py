"""Let foreground inference reclaim the shared Ollama slot from discardable work."""

import asyncio
from collections.abc import Awaitable, Callable
from time import monotonic
from typing import TypeVar

from app.errors import ApiError

T = TypeVar("T")


class ModelScheduler:
    def __init__(self) -> None:
        self.last_foreground = monotonic()
        self.background: asyncio.Task | None = None
        self.foreground = 0

    async def enter(self) -> bool:
        if asyncio.current_task() is self.background:
            return False
        self.foreground += 1
        try:
            task = self.background
            if task and not task.done():
                if not task.cancelling():
                    task.cancel()
                await asyncio.wait({task}, timeout=2)
        except BaseException:
            self.leave()
            raise
        return True

    def leave(self) -> None:
        self.last_foreground = monotonic()
        self.foreground -= 1

    async def when_idle(self, seconds: int, run: Callable[[], Awaitable[T]]) -> T:
        if self.foreground or self.background or monotonic() - self.last_foreground < seconds:
            raise ApiError(429, "chat_busy", "고객 요청 처리 중입니다.")

        async def invoke() -> T:
            return await run()

        self.background = asyncio.create_task(invoke())
        try:
            return await self.background
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                raise
            raise ApiError(429, "chat_busy", "고객 요청을 먼저 처리합니다.") from None
        finally:
            self.background = None
