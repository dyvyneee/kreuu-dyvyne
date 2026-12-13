"""Spam guard: stops one person (or one busy group) from flooding KREUU.

Works alongside the daily limit. The daily limit protects the AI budget over a day;
this protects the bot minute to minute, so a burst of requests can't pile up, burn
credits, or slow KREUU down for everyone else.

Rules (per group, in memory):
- the same person sending the same request again within DUPLICATE_SECONDS is ignored;
- each person gets USER_PER_MIN requests a minute;
- each group gets GROUP_PER_MIN requests a minute, from everyone together.
The first time a limit is hit KREUU says so once; after that it stays quiet until the
minute is up, so the warning itself can't be used to spam the group.
"""
from __future__ import annotations

import re
import threading
import time
from collections import deque

OK, WARN, DROP = "ok", "warn", "drop"
WINDOW = 60.0
DUPLICATE_SECONDS = 45.0


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<@!?\d+>|@\w+", "", text or "").lower()).strip()[:300]


class SpamGuard:
    def __init__(self, user_per_min: int = 6, group_per_min: int = 20):
        self.user_per_min = max(1, user_per_min)
        self.group_per_min = max(1, group_per_min)
        self._lock = threading.Lock()
        self._user: dict[tuple[str, str], deque] = {}
        self._group: dict[str, deque] = {}
        self._last: dict[tuple[str, str], tuple[str, float]] = {}
        self._warned: dict[tuple[str, str], float] = {}
        self._sweep_at = 0.0

    def check(self, group_key: str, user_id: str, text: str, at: float | None = None) -> str:
        """OK to answer, WARN (answer with a slow-down note, once), or DROP (stay silent)."""
        t = time.monotonic() if at is None else at
        key = (group_key, user_id)
        with self._lock:
            self._maybe_sweep(t)
            norm = _norm(text)
            last = self._last.get(key)
            self._last[key] = (norm, t)
            if norm and last and last[0] == norm and t - last[1] < DUPLICATE_SECONDS:
                return DROP
            users = self._trim(self._user.setdefault(key, deque()), t)
            group = self._trim(self._group.setdefault(group_key, deque()), t)
            if len(users) >= self.user_per_min:
                return self._warn_once(key, t)
            if len(group) >= self.group_per_min:
                return self._warn_once((group_key, "*"), t)
            users.append(t)
            group.append(t)
            return OK

    def _warn_once(self, key: tuple[str, str], t: float) -> str:
        if t - self._warned.get(key, -1e9) < WINDOW:
            return DROP
        self._warned[key] = t
        return WARN

    @staticmethod
    def _trim(q: deque, t: float) -> deque:
        while q and t - q[0] >= WINDOW:
            q.popleft()
        return q

    def _maybe_sweep(self, t: float) -> None:
        """Forget idle people and groups so memory stays small on a long-running server."""
        if t < self._sweep_at:
            return
        self._sweep_at = t + 300
        for d in (self._user, self._group):
            for k in [k for k, q in d.items() if not self._trim(q, t)]:
                del d[k]
        for k in [k for k, (_, ts) in self._last.items() if t - ts > DUPLICATE_SECONDS]:
            del self._last[k]
        for k in [k for k, ts in self._warned.items() if t - ts > WINDOW]:
            del self._warned[k]
