"""KREUU API server.  Run:  uvicorn app.main:app --reload"""
from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.routes import router
from app.core.container import get_container
from app.services.auth import AuthError

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

container = get_container()
app = FastAPI(title="KREUU API", version="0.1.0",
              description="KREUU Core: the AI teammate for group chats.")
app.add_middleware(CORSMiddleware, allow_origins=list(container.settings.cors_origins),
                   allow_methods=["GET", "POST", "PATCH", "OPTIONS"], allow_headers=["*"])


@app.exception_handler(AuthError)
async def auth_error(_: Request, exc: AuthError):
    return JSONResponse({"error": str(exc)}, status_code=exc.status)


@app.exception_handler(Exception)
async def unexpected(_: Request, exc: Exception):
    logging.getLogger("kreuu.api").exception("unhandled error")
    return JSONResponse({"error": "Something went wrong on our side. Please try again."}, status_code=500)


app.include_router(router)


@app.on_event("startup")
async def start_data_sweep():
    """Hourly: delete data of groups KREUU left 30+ days ago, and trim chat older than 90 days."""
    import asyncio

    async def loop():
        while True:
            try:
                result = await asyncio.to_thread(container.lifecycle.sweep)
                if result["purged"] or result["pruned_messages"]:
                    logging.getLogger("kreuu.lifecycle").info("sweep: %s", result)
            except Exception:
                logging.getLogger("kreuu.lifecycle").exception("data sweep")
            await asyncio.sleep(3600)

    asyncio.create_task(loop())


@app.on_event("startup")
async def start_telegram_reminders():
    """Telegram has no long-running bot process here, so the API sends due reminders."""
    if not container.settings.telegram_bot_token:
        return
    import asyncio
    from app.integrations.telegram.adapter import bootstrap, send_due_reminders
    await asyncio.to_thread(bootstrap, container)   # username, webhook, /commands, privacy check

    async def loop():
        while True:
            try:
                await asyncio.to_thread(send_due_reminders, container)
            except Exception:
                logging.getLogger("kreuu.telegram").exception("reminder loop")
            await asyncio.sleep(30)

    asyncio.create_task(loop())
