"""Storage for KREUU Core.

One class, two databases:
- SQLite (default, zero setup)          DATABASE_URL=sqlite:///kreuu.db
- PostgreSQL (production)               DATABASE_URL=postgresql://user:pass@host:5432/kreuu
  (needs `pip install psycopg[binary]`)

All ids are text UUIDs and all times are unix seconds, so the same SQL runs on both.
Every group-scoped query filters by group_key: one group can never read another's memory.

When the team's SQLAlchemy models (app/models/) are ready, this class can be
re-implemented on top of them without touching the engine: the engine only
calls the methods below.
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from dataclasses import asdict
from typing import Any, Iterable

from app.core.ai.types import ActionItem, Decision, GroupSettings, Message, new_id, now

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS messages (
        id TEXT PRIMARY KEY, group_key TEXT NOT NULL, platform TEXT NOT NULL,
        author_id TEXT NOT NULL, author_name TEXT NOT NULL, text TEXT NOT NULL,
        is_bot INTEGER NOT NULL DEFAULT 0, ts BIGINT NOT NULL, seq BIGINT NOT NULL DEFAULT 0)""",
    "CREATE INDEX IF NOT EXISTS ix_messages_group_ts ON messages (group_key, ts)",
    """CREATE TABLE IF NOT EXISTS decisions (
        id TEXT PRIMARY KEY, group_key TEXT NOT NULL, text TEXT NOT NULL,
        decided_by TEXT NOT NULL DEFAULT '', source_message_id TEXT NOT NULL DEFAULT '',
        replaces TEXT NOT NULL DEFAULT '', ts BIGINT NOT NULL, active INTEGER NOT NULL DEFAULT 1, seq BIGINT NOT NULL DEFAULT 0)""",
    "CREATE INDEX IF NOT EXISTS ix_decisions_group ON decisions (group_key, ts)",
    """CREATE TABLE IF NOT EXISTS metrics (
        day TEXT NOT NULL, name TEXT NOT NULL, count BIGINT NOT NULL DEFAULT 0, total_ms BIGINT NOT NULL DEFAULT 0,
        max_ms BIGINT NOT NULL DEFAULT 0, PRIMARY KEY (day, name))""",
    """CREATE TABLE IF NOT EXISTS decision_scans (
        group_key TEXT PRIMARY KEY, last_ts BIGINT NOT NULL DEFAULT 0, proposal TEXT NOT NULL DEFAULT '',
        proposal_ts BIGINT NOT NULL DEFAULT 0)""",
    """CREATE TABLE IF NOT EXISTS action_items (
        id TEXT PRIMARY KEY, group_key TEXT NOT NULL, task TEXT NOT NULL,
        owner TEXT NOT NULL DEFAULT '', due TEXT NOT NULL DEFAULT '',
        done INTEGER NOT NULL DEFAULT 0, ts BIGINT NOT NULL, seq BIGINT NOT NULL DEFAULT 0)""",
    "CREATE INDEX IF NOT EXISTS ix_actions_group ON action_items (group_key, ts)",
    """CREATE TABLE IF NOT EXISTS group_settings (
        group_key TEXT PRIMARY KEY, data TEXT NOT NULL, updated_at BIGINT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS setups (
        id TEXT PRIMARY KEY, data TEXT NOT NULL, platform TEXT NOT NULL,
        status TEXT NOT NULL, group_key TEXT NOT NULL DEFAULT '', created_at BIGINT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS signups (
        id TEXT PRIMARY KEY, kind TEXT NOT NULL, email TEXT NOT NULL,
        data TEXT NOT NULL, created_at BIGINT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS users (
        id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE, name TEXT NOT NULL DEFAULT '',
        password_hash TEXT NOT NULL, preferences TEXT NOT NULL DEFAULT '{}',
        created_at BIGINT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS digests (
        id TEXT PRIMARY KEY, group_key TEXT NOT NULL, start_ts BIGINT NOT NULL, end_ts BIGINT NOT NULL,
        message_count INTEGER NOT NULL, summary TEXT NOT NULL, created_at BIGINT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS ix_digests_group ON digests (group_key, end_ts)",
    """CREATE TABLE IF NOT EXISTS documents (
        id TEXT PRIMARY KEY, group_key TEXT NOT NULL, name TEXT NOT NULL, kind TEXT NOT NULL,
        source TEXT NOT NULL DEFAULT '', author_name TEXT NOT NULL DEFAULT '', text TEXT NOT NULL,
        ts BIGINT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS ix_documents_group ON documents (group_key, ts)",
    """CREATE TABLE IF NOT EXISTS reminders (
        id TEXT PRIMARY KEY, group_key TEXT NOT NULL, platform TEXT NOT NULL, target TEXT NOT NULL,
        text TEXT NOT NULL, due_ts BIGINT NOT NULL, created_by TEXT NOT NULL DEFAULT '',
        sent INTEGER NOT NULL DEFAULT 0, created_at BIGINT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS ix_reminders_due ON reminders (sent, due_ts)",
    """CREATE TABLE IF NOT EXISTS usage (
        group_key TEXT NOT NULL, day TEXT NOT NULL, count INTEGER NOT NULL DEFAULT 0,
        warned INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (group_key, day))""",
    """CREATE TABLE IF NOT EXISTS assistant_requests (
        id TEXT PRIMARY KEY, user_id TEXT NOT NULL, task_type TEXT NOT NULL,
        prompt TEXT NOT NULL, response TEXT NOT NULL, created_at BIGINT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS ix_requests_user ON assistant_requests (user_id, created_at)",
    """CREATE TABLE IF NOT EXISTS group_lifecycle (
        group_key TEXT PRIMARY KEY, removed_at BIGINT NOT NULL, delete_after BIGINT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS manage_keys (
        key_hash TEXT PRIMARY KEY, setup_id TEXT NOT NULL, created_at BIGINT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS ix_manage_setup ON manage_keys (setup_id)",
    """CREATE TABLE IF NOT EXISTS accounts (
        email TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT '', created_at BIGINT NOT NULL,
        last_login_at BIGINT NOT NULL DEFAULT 0)""",
    """CREATE TABLE IF NOT EXISTS sessions (
        token_hash TEXT PRIMARY KEY, email TEXT NOT NULL, role TEXT NOT NULL,
        created_at BIGINT NOT NULL, expires_at BIGINT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS ix_sessions_email ON sessions (email)",
    """CREATE TABLE IF NOT EXISTS group_shares (
        group_key TEXT PRIMARY KEY, token TEXT NOT NULL UNIQUE, created_at BIGINT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS email_codes (
        email TEXT PRIMARY KEY, code_hash TEXT NOT NULL, expires_at BIGINT NOT NULL,
        attempts INTEGER NOT NULL DEFAULT 0)""",
]


_STOP = set("""the and for are but not you all any can had her was one our out has have this that with what
when where who why how from they them then than there their about would could should into just like will your
yes yeah okay kreuu did does dont didnt its it's we're i'm talk talked talking discuss discussed said say""".split())

_last_seq = 0
_seq_lock = threading.Lock()


def _seq() -> int:
    """Monotonic insertion order, so items saved in the same second keep their order."""
    global _last_seq
    with _seq_lock:
        _last_seq = max(_last_seq + 1, time.time_ns())
        return _last_seq


class SQLStore:
    def __init__(self, database_url: str = "sqlite:///kreuu.db"):
        self.url = database_url
        self._lock = threading.RLock()
        if database_url.startswith("sqlite"):
            path = database_url.split("sqlite:///", 1)[-1] or ":memory:"
            self._conn = sqlite3.connect(path, check_same_thread=False)
            self._conn.execute("PRAGMA journal_mode=WAL") if path != ":memory:" else None
            self._ph = "?"
            self._pg = False
        elif database_url.startswith(("postgres://", "postgresql://")):
            try:
                import psycopg  # type: ignore
            except ImportError as exc:  # pragma: no cover - depends on deployment
                raise RuntimeError("PostgreSQL needs: pip install 'psycopg[binary]'") from exc
            self._conn = psycopg.connect(database_url, autocommit=True)
            self._ph = "%s"
            self._pg = True
        else:
            raise ValueError(f"Unsupported DATABASE_URL: {database_url}")
        for stmt in SCHEMA:
            self._exec(stmt)
        for col in ("confirmed INTEGER NOT NULL DEFAULT 1",       # 16 Dec: waiting for the group's ✅
                    "replaces_id TEXT NOT NULL DEFAULT ''",        # 16 Dec review: safe replacements
                    "confirmed_by TEXT NOT NULL DEFAULT ''",
                    "shown_ts BIGINT NOT NULL DEFAULT 0",
                    "evidence TEXT NOT NULL DEFAULT ''"):
            try:
                self._exec(f"ALTER TABLE decisions ADD COLUMN {col}")
            except Exception:
                pass   # already there
        try:
            self._exec("ALTER TABLE decision_scans ADD COLUMN target TEXT NOT NULL DEFAULT ''")
        except Exception:
            pass
        self.fts = False
        if not self._pg:
            try:  # full-text search over 90 days of chat + shared documents
                self._exec("CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5("
                           "text, author_name, group_key UNINDEXED, msg_id UNINDEXED, ts UNINDEXED, "
                           "tokenize='unicode61 remove_diacritics 2')")
                self._exec("CREATE VIRTUAL TABLE IF NOT EXISTS documents_fts USING fts5("
                           "text, name, group_key UNINDEXED, doc_id UNINDEXED, tokenize='unicode61')")
                self.fts = True
            except sqlite3.OperationalError:
                self.fts = False

    # -- low level -----------------------------------------------------------
    def _sql(self, sql: str) -> str:
        return sql.replace("?", self._ph) if self._pg else sql

    def _exec(self, sql: str, params: Iterable[Any] = ()) -> int:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(self._sql(sql), tuple(params))
            if not self._pg:
                self._conn.commit()
            return cur.rowcount

    def _rows(self, sql: str, params: Iterable[Any] = ()) -> list[tuple]:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(self._sql(sql), tuple(params))
            return list(cur.fetchall())

    # -- messages ------------------------------------------------------------
    def add_message(self, m: Message) -> None:
        self._exec("INSERT INTO messages (id, group_key, platform, author_id, author_name, text, is_bot, ts, seq) "
                   "VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT (id) DO NOTHING",
                   (m.message_id, m.group_key, m.platform, m.author_id, m.author_name, m.text, int(m.is_bot), m.ts,
                    _seq()))
        self._index_message(m)

    def _index_message(self, m: Message) -> None:
        if self.fts and not m.is_bot and m.text.strip():
            self._exec("INSERT INTO messages_fts (text, author_name, group_key, msg_id, ts) VALUES (?,?,?,?,?)",
                       (m.text, m.author_name, m.group_key, m.message_id, m.ts))

    def recent_messages(self, group_key: str, limit: int = 40) -> list[Message]:
        rows = self._rows("SELECT id, platform, author_id, author_name, text, is_bot, ts FROM messages "
                          "WHERE group_key=? ORDER BY ts DESC, seq DESC LIMIT ?", (group_key, limit))
        out = []
        for mid, platform, aid, aname, text, is_bot, ts in reversed(rows):
            msg = Message(platform=platform, group_id="", author_id=aid, author_name=aname, text=text,
                          message_id=mid, is_bot=bool(is_bot), ts=ts)
            out.append(msg)
        return out

    def clear_messages(self, group_key: str) -> int:
        if self.fts:
            self._exec("DELETE FROM messages_fts WHERE group_key=?", (group_key,))
            self._exec("DELETE FROM documents_fts WHERE group_key=?", (group_key,))
        self._exec("DELETE FROM digests WHERE group_key=?", (group_key,))
        self._exec("DELETE FROM documents WHERE group_key=?", (group_key,))
        return self._exec("DELETE FROM messages WHERE group_key=?", (group_key,))

    def messages_between(self, group_key: str, start_ts: int, end_ts: int, limit: int = 5000,
                         include_bot: bool = True) -> list[Message]:
        q = ("SELECT id, platform, author_id, author_name, text, is_bot, ts FROM messages "
             "WHERE group_key=? AND ts>=? AND ts<=?" + ("" if include_bot else " AND is_bot=0") +
             " ORDER BY ts, seq LIMIT ?")
        return [Message(platform=p, group_id="", author_id=a, author_name=n, text=t, message_id=i,
                        is_bot=bool(b), ts=ts) for i, p, a, n, t, b, ts in
                self._rows(q, (group_key, start_ts, end_ts, limit))]

    def count_messages(self, group_key: str) -> int:
        return int(self._rows("SELECT COUNT(*) FROM messages WHERE group_key=?", (group_key,))[0][0])

    def last_message_by(self, group_key: str, author_id: str, before_ts: int) -> int:
        rows = self._rows("SELECT MAX(ts) FROM messages WHERE group_key=? AND author_id=? AND ts<?",
                          (group_key, author_id, before_ts))
        return int(rows[0][0] or 0)

    def search_messages(self, group_key: str, query: str, limit: int = 15, since_ts: int = 0) -> list[Message]:
        """Most relevant past messages for a query (BM25 full-text search; LIKE fallback)."""
        terms = [t for t in re.findall(r"[\w']{3,}", query.lower()) if t not in _STOP][:12]
        if not terms:
            return []
        if self.fts:
            match = " OR ".join(f'"{t}"' for t in terms)
            rows = self._rows("SELECT msg_id, author_name, text, ts FROM messages_fts WHERE messages_fts MATCH ? "
                              "AND group_key=? AND ts>=? ORDER BY bm25(messages_fts) LIMIT ?",
                              (match, group_key, since_ts, limit))
        else:
            like = " OR ".join(["LOWER(text) LIKE ?"] * len(terms))
            rows = self._rows(f"SELECT id, author_name, text, ts FROM messages WHERE group_key=? AND is_bot=0 "
                              f"AND ts>=? AND ({like}) ORDER BY ts DESC LIMIT ?",
                              (group_key, since_ts, *[f"%{t}%" for t in terms], limit))
        return [Message(platform="", group_id="", author_id="", author_name=n, text=t, message_id=i, ts=int(ts))
                for i, n, t, ts in rows]

    def prune(self, group_key: str, older_than_ts: int) -> int:
        """Retention: drop raw messages older than the window (digests keep the gist)."""
        if self.fts:
            self._exec("DELETE FROM messages_fts WHERE group_key=? AND ts<?", (group_key, older_than_ts))
        self._exec("DELETE FROM documents WHERE group_key=? AND ts<?", (group_key, older_than_ts))
        return self._exec("DELETE FROM messages WHERE group_key=? AND ts<?", (group_key, older_than_ts))

    # -- digests (long-term memory) -------------------------------------------
    def add_digest(self, group_key: str, start_ts: int, end_ts: int, count: int, summary: str) -> None:
        self._exec("INSERT INTO digests (id, group_key, start_ts, end_ts, message_count, summary, created_at) "
                   "VALUES (?,?,?,?,?,?,?)", (new_id(), group_key, start_ts, end_ts, count, summary, now()))

    def digests(self, group_key: str, since_ts: int = 0) -> list[dict]:
        return [{"start": a, "end": b, "count": c, "summary": s} for a, b, c, s in self._rows(
            "SELECT start_ts, end_ts, message_count, summary FROM digests WHERE group_key=? AND end_ts>=? "
            "ORDER BY end_ts", (group_key, since_ts))]

    def last_digest_end(self, group_key: str) -> int:
        return int(self._rows("SELECT MAX(end_ts) FROM digests WHERE group_key=?", (group_key,))[0][0] or 0)

    # -- shared documents and links --------------------------------------------
    def add_document(self, group_key: str, name: str, kind: str, text: str, source: str = "",
                     author_name: str = "", ts: int | None = None) -> str:
        did = new_id()
        ts = ts or now()
        self._exec("INSERT INTO documents (id, group_key, name, kind, source, author_name, text, ts) "
                   "VALUES (?,?,?,?,?,?,?,?)", (did, group_key, name[:200], kind, source[:500], author_name, text, ts))
        if self.fts:
            self._exec("INSERT INTO documents_fts (text, name, group_key, doc_id) VALUES (?,?,?,?)",
                       (text, name, group_key, did))
        return did

    def documents(self, group_key: str, limit: int = 10) -> list[dict]:
        return [{"id": i, "name": n, "kind": k, "source": s, "author": a, "text": t, "ts": ts} for i, n, k, s, a, t, ts in
                self._rows("SELECT id, name, kind, source, author_name, text, ts FROM documents WHERE group_key=? "
                           "ORDER BY ts DESC LIMIT ?", (group_key, limit))]

    def search_documents(self, group_key: str, query: str, limit: int = 3) -> list[dict]:
        terms = [t for t in re.findall(r"[\w']{3,}", query.lower()) if t not in _STOP][:12]
        if not terms or not self.fts:
            return []
        ids = [r[0] for r in self._rows("SELECT doc_id FROM documents_fts WHERE documents_fts MATCH ? AND group_key=? "
                                        "ORDER BY bm25(documents_fts) LIMIT ?",
                                        (" OR ".join(f'"{t}"' for t in terms), group_key, limit))]
        docs = {d["id"]: d for d in self.documents(group_key, 200)}
        return [docs[i] for i in ids if i in docs]

    # -- reminders -------------------------------------------------------------
    def add_reminder(self, group_key: str, platform: str, target: str, text: str, due_ts: int, created_by: str) -> str:
        rid = new_id()
        self._exec("INSERT INTO reminders (id, group_key, platform, target, text, due_ts, created_by, sent, created_at) "
                   "VALUES (?,?,?,?,?,?,?,0,?)", (rid, group_key, platform, target, text, due_ts, created_by, now()))
        return rid

    def due_reminders(self, platform: str, at_ts: int | None = None) -> list[dict]:
        rows = self._rows("SELECT id, group_key, target, text, due_ts, created_by FROM reminders "
                          "WHERE sent=0 AND platform=? AND due_ts<=? ORDER BY due_ts", (platform, at_ts or now()))
        return [{"id": i, "group_key": g, "target": t, "text": x, "due_ts": d, "created_by": c} for i, g, t, x, d, c in rows]

    def pending_reminders(self, group_key: str) -> list[dict]:
        return [{"id": i, "text": x, "due_ts": d} for i, x, d in self._rows(
            "SELECT id, text, due_ts FROM reminders WHERE group_key=? AND sent=0 ORDER BY due_ts", (group_key,))]

    def mark_reminder_sent(self, rid: str) -> None:
        self._exec("UPDATE reminders SET sent=1 WHERE id=?", (rid,))

    def list_groups(self) -> list[tuple[str, int, int]]:
        """(group_key, message_count, last_ts) for every group KREUU has seen."""
        return [tuple(r) for r in self._rows(
            "SELECT group_key, COUNT(*), MAX(ts) FROM messages GROUP BY group_key ORDER BY MAX(ts) DESC")]

    # -- decisions -----------------------------------------------------------
    def add_decision(self, d: Decision) -> None:
        self._exec("INSERT INTO decisions (id, group_key, text, decided_by, source_message_id, replaces, ts, active, "
                   "seq, confirmed, replaces_id, confirmed_by, shown_ts, evidence) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (d.id, d.group_key, d.text, d.decided_by, d.source_message_id, d.replaces, d.ts, int(d.active),
                    _seq(), int(d.confirmed), d.replaces_id, d.confirmed_by, d.shown_ts, d.evidence))

    _DCOLS = ("id, text, decided_by, source_message_id, replaces, ts, active, confirmed, replaces_id, confirmed_by, "
              "shown_ts, evidence")

    def _decision(self, group_key: str, row) -> Decision:
        i, t, b, s, r, ts, a, c, rid, cb, sh, ev = row
        return Decision(group_key=group_key, id=i, text=t, decided_by=b, source_message_id=s, replaces=r, ts=ts,
                        active=bool(a), confirmed=bool(c), replaces_id=rid or "", confirmed_by=cb or "",
                        shown_ts=sh or 0, evidence=ev or "")

    def decisions(self, group_key: str, include_inactive: bool = False) -> list[Decision]:
        q = f"SELECT {self._DCOLS} FROM decisions WHERE group_key=?"
        if not include_inactive:
            q += " AND active=1"
        return [self._decision(group_key, r) for r in self._rows(q + " ORDER BY ts, seq", (group_key,))]

    def decision(self, group_key: str, decision_id: str) -> Decision | None:
        rows = self._rows(f"SELECT {self._DCOLS} FROM decisions WHERE group_key=? AND id=?", (group_key, decision_id))
        return self._decision(group_key, rows[0]) if rows else None

    def confirm_decisions(self, group_key: str, ids: list[str] | None = None, older_than: int | None = None,
                          by: str = "") -> list[Decision]:
        """Mark KREUU's proposals as agreed: the given ones (confirmed by `by`), or, with `older_than`, any the
        group was SHOWN before that time without objecting. A confirmed replacement retires what it replaces,
        in the same step; until then the old decision stays in force."""
        with self._lock:
            if ids is not None:
                todo = [d for d in (self.decision(group_key, i) for i in ids) if d and d.active and not d.confirmed]
            else:
                rows = self._rows(f"SELECT {self._DCOLS} FROM decisions WHERE group_key=? AND confirmed=0 AND active=1 "
                                  "AND shown_ts>0 AND shown_ts<?", (group_key, older_than or 0))
                todo = [self._decision(group_key, r) for r in rows]
                by = "silence"
            for d in todo:
                self._exec("UPDATE decisions SET confirmed=1, confirmed_by=? WHERE group_key=? AND id=? AND confirmed=0",
                           (by[:80], group_key, d.id))
                if d.replaces_id:
                    self.deactivate_decision(group_key, d.replaces_id)
                d.confirmed, d.confirmed_by = True, by
            return todo

    def mark_shown(self, group_key: str, ids: list[str], ts: int) -> None:
        """The group really saw these proposals (the message was delivered): the 6-hour clock starts now."""
        for i in ids:
            self._exec("UPDATE decisions SET shown_ts=? WHERE group_key=? AND id=? AND confirmed=0 AND shown_ts=0",
                       (ts, group_key, i))

    def drop_decision(self, group_key: str, decision_id: str) -> bool:
        """Remove a proposal the group rejected. Nothing it would have replaced was ever retired."""
        return self._exec("DELETE FROM decisions WHERE group_key=? AND id=? AND confirmed=0",
                          (group_key, decision_id)) > 0

    def undo_silent_confirm(self, group_key: str, decision_id: str) -> bool:
        """A late "no" to a proposal that was only saved because nobody answered: take it back and
        put back whatever it replaced."""
        d = self.decision(group_key, decision_id)
        if not d or d.confirmed_by != "silence" or not d.active:
            return False
        with self._lock:
            self.deactivate_decision(group_key, d.id)
            if d.replaces_id:
                self._exec("UPDATE decisions SET active=1 WHERE group_key=? AND id=?", (group_key, d.replaces_id))
        return True

    def decision_scan(self, group_key: str) -> dict:
        rows = self._rows("SELECT last_ts, proposal, proposal_ts, target FROM decision_scans WHERE group_key=?",
                          (group_key,))
        return ({"last_ts": rows[0][0], "proposal": rows[0][1], "proposal_ts": rows[0][2], "target": rows[0][3]}
                if rows else {"last_ts": 0, "proposal": "", "proposal_ts": 0, "target": ""})

    def set_decision_scan(self, group_key: str, last_ts: int | None = None, proposal: str | None = None,
                          proposal_ts: int | None = None, target: str | None = None) -> None:
        """One atomic write: each field changes only if given, so overlapping updates can't undo each other."""
        sets, vals = [], []
        for col, v in (("last_ts", last_ts), ("proposal", proposal), ("proposal_ts", proposal_ts), ("target", target)):
            if v is not None:
                sets.append(f"{col}=excluded.{col}")
                vals.append(v)
            else:
                vals.append({"last_ts": 0, "proposal": "", "proposal_ts": 0, "target": ""}[col])
        if not sets:
            return
        self._exec("INSERT INTO decision_scans (group_key, last_ts, proposal, proposal_ts, target) VALUES (?,?,?,?,?) "
                   f"ON CONFLICT (group_key) DO UPDATE SET {', '.join(sets)}", (group_key, *vals))

    def groups_waiting_for_scan(self, before_ts: int, limit: int = 50) -> list[str]:
        """Groups with chat KREUU hasn't checked for decisions yet (for the background sweep)."""
        rows = self._rows("SELECT s.group_key FROM decision_scans s WHERE EXISTS (SELECT 1 FROM messages m "
                          "WHERE m.group_key=s.group_key AND m.is_bot=0 AND m.ts>s.last_ts AND m.ts<?) LIMIT ?",
                          (before_ts, limit))
        return [r[0] for r in rows]

    def update_message_text(self, group_key: str, message_id: str, text: str) -> int:
        """Someone edited a message: memory follows. Returns the message's time (0 if unknown)."""
        rows = self._rows("SELECT ts FROM messages WHERE group_key=? AND id=?", (group_key, message_id))
        if not rows:
            return 0
        self._exec("UPDATE messages SET text=? WHERE group_key=? AND id=?", (text, group_key, message_id))
        return rows[0][0]

    def delete_message(self, group_key: str, message_id: str) -> int:
        rows = self._rows("SELECT ts FROM messages WHERE group_key=? AND id=?", (group_key, message_id))
        self._exec("DELETE FROM messages WHERE group_key=? AND id=?", (group_key, message_id))
        return rows[0][0] if rows else 0

    # -- simple counters for the team site (no message content) ---------------
    def bump(self, name: str, n: int = 1, ms: int = 0) -> None:
        day = time.strftime("%Y-%m-%d", time.gmtime())
        self._exec("INSERT INTO metrics (day, name, count, total_ms, max_ms) VALUES (?,?,?,?,?) ON CONFLICT (day, name) "
                   "DO UPDATE SET count=metrics.count+excluded.count, total_ms=metrics.total_ms+excluded.total_ms, "
                   "max_ms=CASE WHEN excluded.max_ms>metrics.max_ms THEN excluded.max_ms ELSE metrics.max_ms END",
                   (day, name, n, ms, ms))

    def metrics(self, days: int = 7) -> list[tuple]:
        since = time.strftime("%Y-%m-%d", time.gmtime(time.time() - days * 86400))
        return self._rows("SELECT day, name, count, total_ms, max_ms FROM metrics WHERE day>=? ORDER BY day, name",
                          (since,))

    def deactivate_decision(self, group_key: str, decision_id: str) -> bool:
        return self._exec("UPDATE decisions SET active=0 WHERE group_key=? AND id=?", (group_key, decision_id)) > 0

    def clear_decisions(self, group_key: str) -> int:
        return self._exec("DELETE FROM decisions WHERE group_key=?", (group_key,))

    # -- action items --------------------------------------------------------
    def add_action_item(self, a: ActionItem) -> None:
        self._exec("INSERT INTO action_items (id, group_key, task, owner, due, done, ts, seq) VALUES (?,?,?,?,?,?,?,?)",
                   (a.id, a.group_key, a.task, a.owner, a.due, int(a.done), a.ts, _seq()))

    def action_items(self, group_key: str) -> list[ActionItem]:
        rows = self._rows("SELECT id, task, owner, due, done, ts FROM action_items WHERE group_key=? ORDER BY ts, seq",
                          (group_key,))
        return [ActionItem(group_key=group_key, id=i, task=t, owner=o, due=d, done=bool(dn), ts=ts)
                for i, t, o, d, dn, ts in rows]

    def clear_action_items(self, group_key: str) -> int:
        return self._exec("DELETE FROM action_items WHERE group_key=?", (group_key,))

    # -- group settings ------------------------------------------------------
    def get_settings(self, group_key: str) -> GroupSettings:
        rows = self._rows("SELECT data FROM group_settings WHERE group_key=?", (group_key,))
        if not rows and "#" in group_key:   # a private channel uses its server's settings until changed there
            rows = self._rows("SELECT data FROM group_settings WHERE group_key=?", (group_key.split("#", 1)[0],))
        if not rows:
            return GroupSettings(group_key=group_key)
        data = json.loads(rows[0][0])
        data["group_key"] = group_key
        known = GroupSettings.__dataclass_fields__
        return GroupSettings(**{k: v for k, v in data.items() if k in known})

    def save_settings(self, s: GroupSettings) -> None:
        payload = json.dumps(asdict(s))
        self._exec("INSERT INTO group_settings (group_key, data, updated_at) VALUES (?,?,?) "
                   "ON CONFLICT (group_key) DO UPDATE SET data=excluded.data, updated_at=excluded.updated_at",
                   (s.group_key, payload, now()))

    # -- website setups (the "get your link" flow) ----------------------------
    def create_setup(self, data: dict, platform: str = "discord") -> str:
        sid = new_id()[:12]
        self._exec("INSERT INTO setups (id, data, platform, status, created_at) VALUES (?,?,?,?,?)",
                   (sid, json.dumps(data), platform, "pending", now()))
        return sid

    def get_setup(self, setup_id: str) -> dict | None:
        rows = self._rows("SELECT data, platform, status, group_key, created_at FROM setups WHERE id=?", (setup_id,))
        if not rows:
            return None
        data, platform, status, group_key, created = rows[0]
        return {"id": setup_id, "data": json.loads(data), "platform": platform, "status": status,
                "group_key": group_key, "created_at": created}

    def complete_setup(self, setup_id: str, group_key: str, connected_name: str = "") -> None:
        setup = self.get_setup(setup_id)
        data = (setup or {}).get("data", {})
        if connected_name:
            data["connected_name"] = connected_name[:100]
        self._exec("UPDATE setups SET status='connected', group_key=?, data=? WHERE id=?",
                   (group_key, json.dumps(data), setup_id))

    # -- removal and automatic deletion (data protection) ---------------------
    def mark_removed(self, group_key: str, delete_after: int) -> None:
        """KREUU was removed from this group: its data is deleted at delete_after unless it's re-added."""
        self._exec("INSERT INTO group_lifecycle (group_key, removed_at, delete_after) VALUES (?,?,?) "
                   "ON CONFLICT (group_key) DO UPDATE SET removed_at=excluded.removed_at, "
                   "delete_after=excluded.delete_after", (group_key, now(), delete_after))

    def mark_present(self, group_key: str) -> bool:
        """KREUU is (back) in this group: cancel any scheduled deletion. True if one was cancelled."""
        return self._exec("DELETE FROM group_lifecycle WHERE group_key=?", (group_key,)) > 0

    def removed_groups(self) -> list[dict]:
        return [{"group_key": g, "removed_at": r, "delete_after": d} for g, r, d in self._rows(
            "SELECT group_key, removed_at, delete_after FROM group_lifecycle ORDER BY delete_after")]

    def due_deletions(self, at_ts: int) -> list[str]:
        return [r[0] for r in self._rows("SELECT group_key FROM group_lifecycle WHERE delete_after<=?", (at_ts,))]

    def purge_group(self, group_key: str) -> dict:
        """Delete everything KREUU holds about a group: chat, memory, files, decisions, tasks,
        reminders, usage and settings. The website sign-up record is kept, marked deleted."""
        counts = {"messages": self.clear_messages(group_key),
                  "decisions": self.clear_decisions(group_key),
                  "action_items": self.clear_action_items(group_key)}
        for table in ("reminders", "usage", "group_settings", "group_lifecycle", "group_shares", "decision_scans"):
            self._exec(f"DELETE FROM {table} WHERE group_key=?", (group_key,))
        self._exec("UPDATE setups SET status='deleted' WHERE group_key=?", (group_key,))
        return counts

    def known_groups(self) -> list[str]:
        """Every group with anything stored, for the retention sweep."""
        return [r[0] for r in self._rows(
            "SELECT group_key FROM messages UNION SELECT group_key FROM documents UNION "
            "SELECT group_key FROM group_settings")]

    # -- private manage links (the people's dashboard) -------------------------
    def add_manage_key(self, key_hash: str, setup_id: str) -> None:
        self._exec("INSERT INTO manage_keys (key_hash, setup_id, created_at) VALUES (?,?,?) "
                   "ON CONFLICT (key_hash) DO NOTHING", (key_hash, setup_id, now()))

    def setup_for_key(self, key_hash: str) -> str:
        rows = self._rows("SELECT setup_id FROM manage_keys WHERE key_hash=?", (key_hash,))
        return rows[0][0] if rows else ""

    def setups_for_email(self, email: str, limit: int = 50) -> list[str]:
        """Setup ids made with this email (newest first). Uses the stored JSON, so no schema change."""
        email = (email or "").strip().lower()
        out = []
        for sid, data in self._rows("SELECT id, data FROM setups ORDER BY created_at DESC LIMIT 2000"):
            try:
                if json.loads(data).get("email", "").lower() == email:
                    out.append(sid)
            except (ValueError, AttributeError):
                continue
            if len(out) >= limit:
                break
        return out

    def save_email_code(self, email: str, code_hash: str, expires_at: int) -> None:
        self._exec("INSERT INTO email_codes (email, code_hash, expires_at, attempts) VALUES (?,?,?,0) "
                   "ON CONFLICT (email) DO UPDATE SET code_hash=excluded.code_hash, "
                   "expires_at=excluded.expires_at, attempts=0", (email, code_hash, expires_at))

    def email_code(self, email: str) -> dict | None:
        rows = self._rows("SELECT code_hash, expires_at, attempts FROM email_codes WHERE email=?", (email,))
        return {"code_hash": rows[0][0], "expires_at": rows[0][1], "attempts": rows[0][2]} if rows else None

    def bump_code_attempts(self, email: str) -> None:
        self._exec("UPDATE email_codes SET attempts=attempts+1 WHERE email=?", (email,))

    def delete_email_code(self, email: str) -> None:
        self._exec("DELETE FROM email_codes WHERE email=?", (email,))

    # -- verified accounts and sessions ---------------------------------------
    def touch_account(self, email: str) -> bool:
        """Create the account on first sign-in; record the sign-in. True if it's new."""
        new = not self._rows("SELECT 1 FROM accounts WHERE email=?", (email,))
        if new:
            self._exec("INSERT INTO accounts (email, created_at, last_login_at) VALUES (?,?,?)", (email, now(), now()))
        else:
            self._exec("UPDATE accounts SET last_login_at=? WHERE email=?", (now(), email))
        return new

    def accounts(self, limit: int = 1000) -> list[dict]:
        return [{"email": e, "name": n, "created_at": c, "last_login_at": l} for e, n, c, l in self._rows(
            "SELECT email, name, created_at, last_login_at FROM accounts ORDER BY created_at DESC LIMIT ?", (limit,))]

    def add_session(self, token_hash: str, email: str, role: str, expires_at: int) -> None:
        self._exec("INSERT INTO sessions (token_hash, email, role, created_at, expires_at) VALUES (?,?,?,?,?)",
                   (token_hash, email, role, now(), expires_at))

    def session(self, token_hash: str) -> dict | None:
        rows = self._rows("SELECT email, role, expires_at FROM sessions WHERE token_hash=?", (token_hash,))
        if not rows or rows[0][2] < now():
            return None
        return {"email": rows[0][0], "role": rows[0][1]}

    def end_session(self, token_hash: str) -> None:
        self._exec("DELETE FROM sessions WHERE token_hash=?", (token_hash,))

    def end_sessions_for(self, email: str) -> int:
        return self._exec("DELETE FROM sessions WHERE email=?", (email,))

    def connected_setups_for_group(self, group_key: str) -> list[dict]:
        return [s for s in (self.get_setup(r[0]) for r in self._rows(
            "SELECT id FROM setups WHERE group_key=? AND status='connected'", (group_key,))) if s]

    def set_setup_status(self, setup_id: str, status: str) -> None:
        self._exec("UPDATE setups SET status=? WHERE id=?", (status, setup_id))

    def update_signup_data(self, signup_id: str, data: dict) -> None:
        self._exec("UPDATE signups SET data=? WHERE id=?", (json.dumps(data), signup_id))

    # -- read-only progress pages ---------------------------------------------------
    def share_token(self, group_key: str) -> str:
        rows = self._rows("SELECT token FROM group_shares WHERE group_key=?", (group_key,))
        return rows[0][0] if rows else ""

    def set_share_token(self, group_key: str, token: str) -> None:
        """A new token replaces the old one (old links stop working). '' switches sharing off."""
        self._exec("DELETE FROM group_shares WHERE group_key=?", (group_key,))
        if token:
            self._exec("INSERT INTO group_shares (group_key, token, created_at) VALUES (?,?,?)", (group_key, token, now()))

    def group_for_share(self, token: str) -> str:
        rows = self._rows("SELECT group_key FROM group_shares WHERE token=?", (token,))
        return rows[0][0] if rows else ""

    def update_setup_data(self, setup_id: str, data: dict) -> None:
        self._exec("UPDATE setups SET data=? WHERE id=?", (json.dumps(data), setup_id))

    # -- website forms -------------------------------------------------------
    def add_signup(self, kind: str, email: str, data: dict) -> str:
        sid = new_id()
        self._exec("INSERT INTO signups (id, kind, email, data, created_at) VALUES (?,?,?,?,?)",
                   (sid, kind, email.lower(), json.dumps(data), now()))
        return sid

    def signups(self, kind: str | None = None) -> list[dict]:
        q, p = "SELECT id, kind, email, data, created_at FROM signups", ()
        if kind:
            q, p = q + " WHERE kind=?", (kind,)
        return [{"id": i, "kind": k, "email": e, "data": json.loads(d), "created_at": c}
                for i, k, e, d, c in self._rows(q + " ORDER BY created_at", p)]

    def signup_exists(self, kind: str, email: str) -> bool:
        return bool(self._rows("SELECT 1 FROM signups WHERE kind=? AND email=?", (kind, email.lower())))

    # -- daily usage (AI replies per group per day) -----------------------------
    def usage(self, group_key: str, day: str) -> tuple[int, bool]:
        rows = self._rows("SELECT count, warned FROM usage WHERE group_key=? AND day=?", (group_key, day))
        return (int(rows[0][0]), bool(rows[0][1])) if rows else (0, False)

    def add_usage(self, group_key: str, day: str, n: int = 1) -> int:
        self._exec("INSERT INTO usage (group_key, day, count, warned) VALUES (?,?,?,0) "
                   "ON CONFLICT (group_key, day) DO UPDATE SET count=usage.count+excluded.count",
                   (group_key, day, n))
        return self.usage(group_key, day)[0]

    def mark_usage_warned(self, group_key: str, day: str) -> None:
        self._exec("UPDATE usage SET warned=1 WHERE group_key=? AND day=?", (group_key, day))

    def usage_report(self, day: str) -> list[tuple[str, int]]:
        return [(g, int(c)) for g, c in self._rows("SELECT group_key, count FROM usage WHERE day=? ORDER BY count DESC",
                                                     (day,))]

    def all_settings(self) -> list[dict]:
        return [{"group_key": g, **json.loads(d), "updated_at": u} for g, d, u in
                self._rows("SELECT group_key, data, updated_at FROM group_settings ORDER BY updated_at DESC")]

    def setups(self, limit: int = 500) -> list[dict]:
        return [{"id": i, **json.loads(d), "platform": p, "status": st, "group_key": g, "created_at": c}
                for i, d, p, st, g, c in self._rows(
                    "SELECT id, data, platform, status, group_key, created_at FROM setups ORDER BY created_at DESC LIMIT ?",
                    (limit,))]

    def users(self, limit: int = 500) -> list[dict]:
        return [{"id": i, "email": e, "name": n, "preferences": json.loads(p or "{}"), "created_at": c}
                for i, e, n, p, c in self._rows(
                    "SELECT id, email, name, preferences, created_at FROM users ORDER BY created_at DESC LIMIT ?", (limit,))]

    # -- users (dashboard) ---------------------------------------------------
    def create_user(self, email: str, name: str, password_hash: str) -> str:
        uid = new_id()
        self._exec("INSERT INTO users (id, email, name, password_hash, preferences, created_at) VALUES (?,?,?,?,?,?)",
                   (uid, email.lower(), name, password_hash, "{}", now()))
        return uid

    def user_by_email(self, email: str) -> dict | None:
        rows = self._rows("SELECT id, email, name, password_hash, preferences, created_at FROM users WHERE email=?",
                          (email.lower(),))
        return self._user(rows[0]) if rows else None

    def user_by_id(self, uid: str) -> dict | None:
        rows = self._rows("SELECT id, email, name, password_hash, preferences, created_at FROM users WHERE id=?", (uid,))
        return self._user(rows[0]) if rows else None

    @staticmethod
    def _user(r: tuple) -> dict:
        return {"id": r[0], "email": r[1], "name": r[2], "password_hash": r[3],
                "preferences": json.loads(r[4] or "{}"), "created_at": r[5]}

    def update_preferences(self, uid: str, prefs: dict) -> dict:
        user = self.user_by_id(uid) or {"preferences": {}}
        merged = {**user["preferences"], **prefs}
        self._exec("UPDATE users SET preferences=? WHERE id=?", (json.dumps(merged), uid))
        return merged

    def add_assistant_request(self, uid: str, task_type: str, prompt: str, response: str) -> str:
        rid = new_id()
        self._exec("INSERT INTO assistant_requests (id, user_id, task_type, prompt, response, created_at) "
                   "VALUES (?,?,?,?,?,?)", (rid, uid, task_type, prompt, response, now()))
        return rid

    def assistant_requests(self, uid: str, limit: int = 20) -> list[dict]:
        rows = self._rows("SELECT id, task_type, prompt, response, created_at FROM assistant_requests "
                          "WHERE user_id=? ORDER BY created_at DESC, id DESC LIMIT ?", (uid, limit))
        return [{"id": i, "task_type": t, "prompt": p, "response": r, "created_at": c} for i, t, p, r, c in rows]
