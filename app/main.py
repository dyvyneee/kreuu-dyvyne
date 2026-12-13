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
async def start_telegram_reminders():
    """Register Telegram's webhook and send due reminders from the API process."""
    settings = container.settings
    if not settings.telegram_bot_token:
        return
    import asyncio
    from app.integrations.telegram.adapter import register_webhook, send_due_reminders
    log = logging.getLogger("kreuu.telegram")

    if settings.telegram_webhook_secret:
        try:
            result = await asyncio.to_thread(
                register_webhook,
                settings.telegram_bot_token,
                settings.public_base_url,
                settings.telegram_webhook_secret,
            )
        except Exception as exc:
            log.error("Webhook registration failed (%s); check the Telegram token, secret, and public HTTPS URL.",
                      type(exc).__name__)
        else:
            if result.get("ok"):
                log.info("Telegram webhook registered.")
            else:
                log.error("Telegram rejected webhook registration: %s", result.get("description", "unknown error"))
    else:
        log.warning("Telegram bot token is set but TELEGRAM_WEBHOOK_SECRET is empty; webhook not registered.")

    async def loop():
        while True:
            try:
                await asyncio.to_thread(send_due_reminders, container)
            except Exception:
                logging.getLogger("kreuu.telegram").exception("reminder loop")
            await asyncio.sleep(30)

    asyncio.create_task(loop())
