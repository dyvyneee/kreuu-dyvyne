"""What happens to a group's data over time.

- While KREUU is in a group, raw messages older than the retention window (90 days)
  are deleted; short digests keep the gist. This runs for every group on every
  platform, including quiet groups that rarely trigger the in-chat clean-up.
- When KREUU is removed from a group, everything about that group is deleted after
  `removed_days` (30). Adding KREUU back before then cancels the deletion.
"""
from __future__ import annotations

import logging
import time

from app.core.store.sql import SQLStore

log = logging.getLogger("kreuu.lifecycle")
DAY = 86400


class GroupLifecycle:
    def __init__(self, store: SQLStore, retention_days: int = 90, removed_days: int = 30, notifier=None):
        self.store = store
        self.retention_days = retention_days
        self.removed_days = removed_days
        self.notifier = notifier

    def removed(self, group_key: str, name: str = "") -> int:
        """Schedule deletion. Returns the unix time the data will be deleted."""
        when = int(time.time()) + self.removed_days * DAY
        self.store.mark_removed(group_key, when)
        log.info("KREUU removed from %s; data will be deleted in %s days", group_key, self.removed_days)
        return when

    def returned(self, group_key: str) -> bool:
        cancelled = self.store.mark_present(group_key)
        if cancelled:
            log.info("KREUU re-added to %s; scheduled deletion cancelled", group_key)
        return cancelled

    def sweep(self, at_ts: int | None = None) -> dict:
        """Run the deletions that are due, then apply the retention window everywhere."""
        at = int(time.time()) if at_ts is None else at_ts
        purged = []
        for group_key in self.store.due_deletions(at):
            self.store.purge_group(group_key)
            purged.append(group_key)
            log.info("deleted all data for %s (removed %s+ days ago)", group_key, self.removed_days)
        pruned = 0
        if self.retention_days > 0:
            cutoff = at - self.retention_days * DAY
            for group_key in self.store.known_groups():
                pruned += self.store.prune(group_key, cutoff) or 0
        return {"purged": purged, "pruned_messages": pruned}
