from collections import OrderedDict, deque
from collections.abc import Iterator
from contextlib import contextmanager
from math import ceil
from time import monotonic
from uuid import UUID

from app.errors import ApiError


class WebRequestLimiter:
    """Track each verified account on the application's event loop."""

    def __init__(self, *, max_concurrent: int, max_requests: int, window_seconds: int) -> None:
        self._max_concurrent = max_concurrent
        self._max_requests = max_requests
        self._window_seconds = window_seconds
        self._active: dict[UUID, int] = {}
        self._history: OrderedDict[UUID, deque[float]] = OrderedDict()

    def _record_request(self, user_id: UUID) -> None:
        now = monotonic()
        cutoff = now - self._window_seconds
        # Accounts are ordered by their most recent admission, so idle histories can be evicted from the front.
        while self._history and next(iter(self._history.values()))[-1] <= cutoff:
            self._history.popitem(last=False)

        recent = self._history.get(user_id, deque())
        while recent and recent[0] <= cutoff:
            recent.popleft()
        if len(recent) >= self._max_requests:
            retry_after = max(1, ceil(recent[0] + self._window_seconds - now))
            raise ApiError(429, "web_rate_limited", "계정의 웹 API 요청 횟수 한도에 도달했습니다.",
                           headers={"Retry-After": str(retry_after)})
        recent.append(now)
        self._history[user_id] = recent
        self._history.move_to_end(user_id)

    @contextmanager
    def reserve(self, user_id: UUID) -> Iterator[None]:
        active = self._active.get(user_id, 0)
        if active >= self._max_concurrent:
            raise ApiError(429, "web_user_busy", "이 계정의 진행 중인 웹 요청이 완료된 후 다시 시도해 주세요.")
        self._record_request(user_id)
        self._active[user_id] = active + 1
        try:
            yield
        finally:
            remaining = self._active[user_id] - 1
            if remaining:
                self._active[user_id] = remaining
            else:
                del self._active[user_id]
