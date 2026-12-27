"""Slows down password guessing and mass sign-ups.

Kept in memory because the API runs as one process (see docker-entrypoint.sh). Counting
per address and email together means nobody can lock a student out from elsewhere.
"""
from __future__ import annotations

import time
from collections import deque

from fastapi import HTTPException, Request

MINUTE = 60
MAX_KEYS = 20_000


class SignInGuard:
    def __init__(self, clock=time.monotonic) -> None:
        self.clock = clock
        self.hits: dict[tuple, tuple[deque[float], int]] = {}

    def _recent(self, key: tuple, window: int) -> deque[float]:
        times, _ = self.hits.get(key, (deque(), window))
        while times and times[0] <= self.clock() - window:
            times.popleft()
        if not times:
            self.hits.pop(key, None)
        return times

    def check(self, *rules: tuple[tuple, int, int]) -> None:
        """Each rule is (key, how many are allowed, in how many seconds)."""
        for key, limit, window in rules:
            times = self._recent(key, window)
            if len(times) >= limit:
                wait = max(1, int(times[0] + window - self.clock()) + 1)
                raise HTTPException(429, "Too many attempts. Please wait a few minutes and try again.", headers={"Retry-After": str(wait)})

    def record(self, *rules: tuple[tuple, int, int]) -> None:
        if len(self.hits) >= MAX_KEYS:
            for key, (_, window) in list(self.hits.items()):
                self._recent(key, window)
            while len(self.hits) >= MAX_KEYS:
                self.hits.pop(next(iter(self.hits)))
        for key, _, window in rules:
            times = self._recent(key, window)
            times.append(self.clock())
            self.hits[key] = (times, window)

    def clear(self, *rules: tuple[tuple, int, int]) -> None:
        for key, _, _ in rules:
            self.hits.pop(key, None)


def address(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def login_rules(request: Request, email: str) -> tuple[tuple[tuple, int, int], ...]:
    # A whole school can share one address, so that limit is much looser.
    where = address(request)
    return (("login", where, email), 8, 15 * MINUTE), (("login", where), 100, 15 * MINUTE)


def register_rules(request: Request) -> tuple[tuple[tuple, int, int], ...]:
    return ((("register", address(request)), 60, 60 * MINUTE),)


def reset_rules(request: Request, email: str) -> tuple[tuple[tuple, int, int], ...]:
    # The email limit is shared by everyone, so nobody can flood a student's inbox.
    return (("reset", email), 3, 60 * MINUTE), (("reset-from", address(request)), 30, 60 * MINUTE)
