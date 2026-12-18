"""A small per-user rate limiter (sliding window, kept in this process's memory).

Why: every proposal costs real money (a model call) and every upload costs CPU. One person must not be able to run up the bill.
It is keyed by the VERIFIED user id, so changing a header cannot dodge it.
Honest limit: the counters live in one process. With several server copies each has its own counters, so the real limit is
(limit x copies). A shared store (Redis, or the usage_events table) would fix that; it is a Phase 9 item.
"""
import threading
import time
from collections import defaultdict, deque


class RateLimiter:
    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._hits: dict[tuple[str, str], deque] = defaultdict(deque)

    def check(self, name: str, key: str, limit: int, window_seconds: float = 60.0) -> float | None:
        """Record one call. Returns None if allowed, or the number of seconds to wait if the limit is used up."""
        now = self._clock()
        with self._lock:
            hits = self._hits[(name, key)]
            while hits and now - hits[0] >= window_seconds:
                hits.popleft()
            if len(hits) >= limit:
                return max(0.1, window_seconds - (now - hits[0]))
            hits.append(now)
            if len(self._hits) > 10_000:   # keep memory bounded: forget people who have gone quiet
                for k in [k for k, v in self._hits.items() if not v or now - v[-1] >= window_seconds]:
                    del self._hits[k]
            return None


limiter = RateLimiter()
