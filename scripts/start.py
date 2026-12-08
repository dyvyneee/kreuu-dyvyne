"""Start everything in one process: the API (website, links, Telegram) and the Discord bot.

    python -m scripts.start

Used by Railway/Render/Docker. The Discord bot starts only if DISCORD_BOT_TOKEN is set.
The database lives in DATA_DIR (default ./data) so a hosting "volume" can keep it safe.
"""
from __future__ import annotations

import asyncio
import logging
import os

import uvicorn

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("kreuu.start")

data_dir = os.environ.get("DATA_DIR", "data")
os.makedirs(data_dir, exist_ok=True)
os.environ.setdefault("DATABASE_URL", f"sqlite:///{os.path.abspath(data_dir)}/kreuu.db")


async def main() -> None:
    from app.core.container import get_container
    from app.main import app

    c = get_container()
    port = int(os.environ.get("PORT", "8000"))
    server = uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=port, log_level="info"))
    tasks = [asyncio.create_task(server.serve())]
    if c.settings.discord_bot_token:
        from app.core.container import STATUS
        from app.integrations.discord.bot import KreuuBot
        bot = KreuuBot(c)
        STATUS["discord"] = "starting"

        async def run_bot():
            try:
                await bot.start(c.settings.discord_bot_token)
            except Exception as exc:  # a bad token must not take the website/API down
                STATUS["discord"] = f"error: {str(exc)[:120]}"
                log.error("Discord bot stopped: %s. Check DISCORD_BOT_TOKEN and the Message Content Intent.", exc)

        tasks.append(asyncio.create_task(run_bot()))
        log.info("Starting API on port %s and the Discord bot", port)
    else:
        log.info("Starting API on port %s (no DISCORD_BOT_TOKEN, so the Discord bot is off)", port)
    log.info("AI provider: %s", c.engine.provider.name)
    await tasks[0]  # the API keeps running even if the bot stops


if __name__ == "__main__":
    asyncio.run(main())
