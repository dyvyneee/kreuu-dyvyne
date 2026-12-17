"""Run KREUU like a production service, on free tools only.

- Every web request gets an id (returned in the X-Request-Id header and written in the logs), so a problem
  someone reports can be found in Railway's logs in seconds.
- Slow requests are logged, and the slowest ones counted, so we see trouble before users complain.
- Unexpected errors email the team (through the email KREUU already uses), at most once per kind of error per
  hour, so one bad minute can't flood the inbox.
"""
from __future__ import annotations

import logging
import threading
import time
import traceback
import uuid

log = logging.getLogger("kreuu.ops")
SLOW_MS = 3000


class ErrorAlerts:
    def __init__(self, notifier, every_seconds: int = 3600):
        self.notifier, self.every = notifier, every_seconds
        self._last: dict[str, float] = {}
        self._lock = threading.Lock()

    def report(self, where: str, exc: BaseException, request_id: str = "") -> bool:
        """Email the team about an unexpected error. True if an email was queued."""
        key = f"{where}:{type(exc).__name__}"
        now = time.time()
        with self._lock:
            if now - self._last.get(key, 0) < self.every:
                return False
            self._last[key] = now
        tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))[-1500:]
        try:
            self.notifier.event("error", {"where": where, "error": f"{type(exc).__name__}: {str(exc)[:300]}",
                                          "request_id": request_id, "details": tb})
        except Exception:   # alerts must never break the app
            log.exception("could not send the error alert")
            return False
        return True


def new_request_id() -> str:
    return uuid.uuid4().hex[:12]


_shared: ErrorAlerts | None = None


def alerts_for(notifier) -> ErrorAlerts:
    """One shared alert throttle for the whole process (web, Discord bot, Telegram, background loops)."""
    global _shared
    if _shared is None:
        _shared = ErrorAlerts(notifier)
    return _shared
