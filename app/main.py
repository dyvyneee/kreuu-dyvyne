"""KREUU API server.  Run:  uvicorn app.main:app --reload"""
from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.routes import router
from app.core.reliability import SLOW_MS, alerts_for, new_request_id
from app.core.container import get_container
from app.services.auth import AuthError

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

container = get_container()
app = FastAPI(title="KREUU API", version="0.1.0",
              description="KREUU Core: the AI teammate for group chats.")
_own = {container.settings.public_base_url.rstrip("/"), "https://kreuu.org", "https://www.kreuu.org",
        "https://kreuu-dyvyne-production.up.railway.app"}
if container.settings.admin_host:
    _own.add("https://" + container.settings.admin_host)
app.add_middleware(CORSMiddleware, allow_origins=sorted(set(container.settings.cors_origins) | _own),
                   allow_methods=["GET", "POST", "PATCH", "OPTIONS"],
                   allow_headers=["authorization", "content-type", "x-admin-key"])

# Pages run only our own code: scripts, fonts and styles come from kreuu.org itself (inline is allowed because
# the site is one self-contained page). Nobody can frame the site, and browsers are told to always use HTTPS.
CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' data: blob: https:; font-src 'self' data:; connect-src 'self'; media-src 'self' blob: https:; "
       "frame-ancestors 'none'; base-uri 'self'; form-action 'self'; object-src 'none'")
SECURITY_HEADERS = {"content-security-policy": CSP, "x-content-type-options": "nosniff",
                    "x-frame-options": "DENY", "referrer-policy": "strict-origin-when-cross-origin",
                    "permissions-policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
                    "cross-origin-opener-policy": "same-origin"}


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    for k, v in SECURITY_HEADERS.items():
        response.headers.setdefault(k, v)
    if container.settings.public_base_url.startswith("https://"):
        response.headers.setdefault("strict-transport-security", "max-age=31536000; includeSubDomains")
    return response


@app.exception_handler(AuthError)
async def auth_error(_: Request, exc: AuthError):
    return JSONResponse({"error": str(exc)}, status_code=exc.status)


alerts = alerts_for(container.notifier)


@app.exception_handler(Exception)
async def unexpected(request: Request, exc: Exception):
    rid = getattr(request.state, "request_id", "")
    logging.getLogger("kreuu.api").exception("unhandled error (request %s)", rid)
    alerts.report(request.url.path, exc, rid)
    return JSONResponse({"error": "Something went wrong on our side. Please try again.", "request_id": rid},
                        status_code=500)


@app.middleware("http")
async def request_ids(request: Request, call_next):
    """Every request gets an id (in the X-Request-Id header and the logs) and is timed."""
    import time as _t
    rid = new_request_id()
    request.state.request_id = rid
    started = _t.monotonic()
    response = await call_next(request)
    ms = int((_t.monotonic() - started) * 1000)
    response.headers["x-request-id"] = rid
    if ms >= SLOW_MS:
        logging.getLogger("kreuu.ops").warning("slow request %s %s took %dms (request %s)", request.method,
                                               request.url.path, ms, rid)
        container.store.bump("slow_request", ms=ms)
    return response


app.include_router(router)


@app.on_event("startup")
async def purge_mixed_discord_memory():
    """Only if KREUU_PURGE_MIXED_DISCORD_MEMORY=1 is set in Railway; runs once, ever."""
    import os
    if os.environ.get("KREUU_PURGE_MIXED_DISCORD_MEMORY") == "1":
        n = container.store.purge_mixed_discord_memory()
        logging.getLogger("kreuu.privacy").warning("deleted %d pre-fix server-wide Discord messages", n)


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
