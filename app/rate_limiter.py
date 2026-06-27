import threading
import time
from collections import deque


class RateLimiter:
    """Sliding-window rate limiter. Thread-safe."""

    def __init__(self, max_requests: int = 500, window_seconds: float = 5.0):
        self._max = max_requests
        self._window = window_seconds
        self._timestamps: deque[float] = deque()
        self._lock = threading.Lock()

    def acquire(self) -> None:
        while True:
            with self._lock:
                now = time.monotonic()
                # Drop timestamps outside the window
                while self._timestamps and self._timestamps[0] <= now - self._window:
                    self._timestamps.popleft()

                if len(self._timestamps) < self._max:
                    self._timestamps.append(now)
                    return

                # Oldest request will leave the window after this many seconds
                sleep_for = self._timestamps[0] + self._window - now

            time.sleep(max(sleep_for, 0.001))
