"""How much chat can one KREUU server handle? (KREUU's own work only: memory, search, decision checks.)

    python -m scripts.load_test --groups 200 --messages 50 --threads 16 [--database postgresql://...]

The AI is replaced by an instant stand-in that still answers decision checks, so the numbers show
KREUU's own speed. Real replies add the AI provider's time on top (usually 1-4 seconds).
"""
from __future__ import annotations

import argparse
import random
import statistics
import time
from concurrent.futures import ThreadPoolExecutor

from app.core.ai.engine import KreuuEngine
from app.core.ai.providers import MockProvider
from app.core.ai.types import GroupSettings, Message
from app.core.store.sql import SQLStore

LINES = ["what time is the meeting?", "let's go with friday for the demo", "fine by me 👍", "I'll do the slides",
         "has anyone read the brief?", "budget 2000 ok?", "ok deal", "lol", "send the link pls", "on it"]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--groups", type=int, default=200)
    ap.add_argument("--messages", type=int, default=50)
    ap.add_argument("--threads", type=int, default=16)
    ap.add_argument("--database", default="sqlite:////tmp/kreuu-load.db")
    a = ap.parse_args()
    store = SQLStore(a.database)
    eng = KreuuEngine(store, MockProvider(), spam_user_per_min=10_000, spam_group_per_min=10_000)
    t0 = int(time.time())
    for g in range(a.groups):
        store.save_settings(GroupSettings(group_key=f"discord:load{g}", reply_mode="smart", suggest_decisions=True))
    jobs = []
    for i in range(a.messages):
        for g in range(a.groups):
            who = random.choice(["Ada", "Bola", "Chidi", "Dami", "Efe"])
            text = ("@KREUU what did we decide?" if i % 25 == 24 else random.choice(LINES))
            jobs.append(Message(platform="discord", group_id=f"load{g}", author_id=who.lower(), author_name=who,
                                text=text, ts=t0 + i * 20 + g % 20))
    times: list[float] = []

    def one(m):
        s = time.perf_counter()
        eng.receive(m)
        times.append((time.perf_counter() - s) * 1000)

    started = time.perf_counter()
    with ThreadPoolExecutor(a.threads) as pool:
        list(pool.map(one, jobs))
    total = time.perf_counter() - started
    times.sort()
    p = lambda q: times[min(len(times) - 1, int(len(times) * q))]
    print(f"{len(jobs):,} messages in {a.groups} groups, {a.threads} at a time, database: {a.database.split(':')[0]}")
    print(f"throughput: {len(jobs) / total:,.0f} messages/second")
    print(f"KREUU's own time per message: median {statistics.median(times):.1f} ms, p95 {p(.95):.1f} ms, "
          f"p99 {p(.99):.1f} ms")
    print(f"decisions found: {sum(len(store.decisions(f'discord:load{g}')) for g in range(a.groups)):,}")


if __name__ == "__main__":
    main()
