"""A cancellable monotonic limiter for sequential requests to each origin."""

from collections.abc import Callable
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from time import monotonic, sleep

from core.http import FetchError
from interfaces import StopToken


_MAX_RETRY_WAIT_SECONDS = 120


def retry_after_seconds(value: str) -> float:
    value = value.strip()
    if value.isascii() and value.isdecimal():
        return float(value)
    try:
        target = parsedate_to_datetime(value)
        if target.tzinfo is None:
            target = target.replace(tzinfo=timezone.utc)
        return max(0, (target - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return 0


class RateLimiter:
    def __init__(self) -> None:
        self._last_start: dict[str, float] = {}
        self._retry_at: dict[str, float] = {}

    def defer(self, origin: str, seconds: float) -> bool:
        self._retry_at[origin] = max(
            self._retry_at.get(origin, 0), monotonic() + seconds,
        )
        return seconds <= _MAX_RETRY_WAIT_SECONDS

    def wait(
        self, origin: str, delay_ms: int, stop_token: StopToken, *,
        before_start: Callable[[], None] | None = None,
    ) -> bool:
        last = self._last_start.get(origin, float("-inf"))
        retry_at = self._retry_at.get(origin, float("-inf"))
        deadline = max(last + delay_ms / 1000, retry_at)
        while not stop_token.is_stop_requested():
            now = monotonic()
            if retry_at - now > _MAX_RETRY_WAIT_SECONDS:
                raise FetchError("RATE_LIMITED", "目标站点要求稍后访问，等待时间超过本次请求上限")
            remaining = deadline - now
            if remaining <= 0:
                if before_start is not None:
                    before_start()
                self._last_start[origin] = monotonic()
                self._retry_at.pop(origin, None)
                return True
            sleep(min(remaining, 0.05))
        return False
