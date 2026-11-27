"""Общая очередь запросов к ИИ: не больше N в минуту на сессию и по одному запросу сессии за раз (бесплатные лимиты API).
При превышении запрос не ждёт: вызывающий берёт шаблон."""
import asyncio
import time
from collections import defaultdict, deque
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from app.config import settings

T = TypeVar("T")


class RateLimited(Exception):
    """За последнюю минуту сессия уже сделала лимит запросов."""


class AIQueue:
    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._stamps: dict[str, deque[float]] = defaultdict(deque)
        self._locks: dict[str, asyncio.Lock] = {}

    def _limit(self) -> int:
        return max(1, int(settings.ai_requests_per_minute))

    def _prune(self, sid: str) -> deque[float]:
        stamps = self._stamps[sid]
        now = self._clock()
        while stamps and now - stamps[0] >= 60.0:
            stamps.popleft()
        return stamps

    def remaining(self, sid: str) -> int:
        return max(0, self._limit() - len(self._prune(sid)))

    def try_take(self, sid: str) -> bool:
        stamps = self._prune(sid)
        if len(stamps) >= self._limit():
            return False
        stamps.append(self._clock())
        return True

    async def run(self, sid: str, factory: Callable[[], Awaitable[T]]) -> T:
        """Выполняет запрос в очереди сессии; RateLimited, если лимит минуты исчерпан."""
        lock = self._locks.setdefault(sid, asyncio.Lock())
        async with lock:
            if not self.try_take(sid):
                raise RateLimited(sid)
            return await factory()

    def reset(self) -> None:
        self._stamps.clear()
        self._locks.clear()


ai_queue = AIQueue()


def reset_for_tests() -> None:
    ai_queue.reset()


def status(sid: str) -> dict[str, Any]:
    return {"limit_per_minute": ai_queue._limit(), "remaining": ai_queue.remaining(sid)}
