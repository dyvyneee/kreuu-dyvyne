"""HTTP API (FastAPI).

Website (public, no login)       POST /api/v1/waitlist | /partners | /feedback | /setups
Setup status (connect page)      GET  /api/v1/setups/{id}
Branded connect page             GET  /connect/{id}       short links: GET /go/{id}/discord | /go/{id}/telegram
Discord install callback         GET  /api/v1/discord/callback?code=..&guild_id=..&state=<setup_id>
Personalities                    GET  /api/v1/personas
Dashboard (Bearer token)         POST /auth/register | /auth/login     GET /me
                                 GET/PATCH /me/preferences
                                 POST /assistant/requests              GET /assistant/requests
Group memory (Bearer token)      GET  /groups/{group_key}/decisions | /action-items
Telegram webhook                 POST /webhooks/telegram/{secret}

Errors always look like: {"error": "Human-readable message"}.
"""
from __future__ import annotations

import html
import re
from typing import Any

from pathlib import Path

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse

from app.api.pages import connect_page, message_page
from app.core.ai import personas

from app.core.ai.types import Action
from app.core.container import Container, get_container
from app.services.auth import AuthError, public_user
from app.services.website import FormError

router = APIRouter()

TASKS = {"chat": Action.CHAT, "research": Action.RESEARCH, "brainstorm": Action.BRAINSTORM,
         "challenge": Action.CHALLENGE, "business_feedback": Action.CHALLENGE, "writing": Action.CHAT,
         "summarise": Action.SUMMARISE, "other": Action.CHAT}


def err(message: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


async def body(request: Request) -> dict[str, Any]:
    try:
        data = await request.json()
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


ADULT_ONLY = "KREUU is for people aged 18 or over. Tick the box to confirm you're 18 or older."


def client_ip(request: Request) -> str:
    """The visitor's real address, for rate limits. Railway's proxy APPENDS the address it saw to
    X-Forwarded-For, so only the LAST entry is trustworthy: anything before it was typed by the visitor.
    (Cloudflare is DNS-only for kreuu.org, so a CF-Connecting-IP header is also just visitor input.)"""
    xff = [p.strip() for p in request.headers.get("x-forwarded-for", "").split(",") if p.strip()]
    return (xff[-1] if xff else "") or (request.client.host if request.client else "") or "anon"


def legacy_accounts(c: Container) -> None:
    """The old password accounts never verified an email and gave unlimited AI answers. Off unless
    KREUU_LEGACY_ACCOUNTS=1 (nothing on the website uses them)."""
    if not c.settings.legacy_accounts:
        raise AuthError("This sign-in has been retired. Sign in at kreuu.org with a code sent to your email.", 410)


def current_user(authorization: str = Header(default=""), c: Container = Depends(get_container)) -> dict:
    legacy_accounts(c)
    token = authorization.removeprefix("Bearer ").strip()
    return c.auth.user_from_token(token)  # raises AuthError -> 401 via handler in main.py


# ---------------------------------------------------------------- website + health
SITE = Path(__file__).resolve().parents[2] / "frontend" / "index.html"


def _host(request: Request) -> str:
    return (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").split(":")[0].lower()


def on_admin_host(request: Request, c: Container) -> bool:
    return bool(c.settings.admin_host) and _host(request) == c.settings.admin_host


@router.get("/", response_class=HTMLResponse)
def website(request: Request, c: Container = Depends(get_container)):
    """The KREUU website, already connected to this API (same address).
    On the team's admin address (KREUU_ADMIN_HOST) the team site is shown instead."""
    if on_admin_host(request, c):
        from app.api.pages import admin_html
        return HTMLResponse(admin_html(), headers=ADMIN_HEADERS)
    if not SITE.exists():
        return message_page("KREUU is running", "The API is online. Add frontend/index.html to show the website here.")
    html = SITE.read_text(encoding="utf-8")
    return html.replace("API_BASE: '',", "API_BASE: location.origin,", 1)


@router.get("/terms")
def terms_page():
    return RedirectResponse("/#/terms", status_code=302)


@router.get("/privacy")
def privacy_page():
    return RedirectResponse("/#/privacy", status_code=302)


@router.get("/invite/discord")
def invite_discord(c: Container = Depends(get_container)):
    """Plain 'add KREUU to my server' link, no setup needed."""
    from app.core.container import STATUS
    client_id = c.settings.discord_client_id or STATUS.get("discord_app_id", "")
    if not client_id:
        return HTMLResponse(message_page("Discord isn't ready", "KREUU's Discord bot isn't online yet.", ok=False),
                            status_code=503)
    return RedirectResponse("https://discord.com/oauth2/authorize?client_id=" + client_id +
                            "&scope=bot+applications.commands&permissions=" + c.settings.discord_permissions,
                            status_code=302)


@router.get("/health/ready")
def ready(c: Container = Depends(get_container)):
    """Deep check for uptime monitors: the database answers and the AI isn't out of allowance everywhere."""
    from app.core.container import STATUS
    problems = []
    try:
        c.store._rows("SELECT 1")
    except Exception:
        problems.append("database")
    if c.settings.discord_bot_token and not str(STATUS.get("discord", "")).startswith("online"):
        problems.append("discord")
    body_ = {"status": "ok" if not problems else "degraded", "problems": problems}
    return JSONResponse(body_, status_code=200 if not problems else 503,
                        headers={"cache-control": "no-store"})


@router.get("/health")
def health(c: Container = Depends(get_container)):
    from app.core.container import STATUS
    return {"status": "ok", "ai_provider": c.engine.provider.name,
            "database": "postgresql" if c.settings.database_url.startswith("postgres") else "sqlite",
            "storage": storage_state(c),
            "discord_bot": STATUS.get("discord", "off"),
            "telegram": STATUS.get("telegram", "on" if c.settings.telegram_bot_token else "off"),
            "email_alerts": "on" if c.notifier.email_on else "off",
            "email": c.notifier.email_state(),
            "sheet_alerts": "on" if c.notifier.sheet_on else "off",
            "discord_connect": discord_connect_mode(c),
            "email_verification": "on" if c.settings.require_verified_email else "off"}


def discord_connect_mode(c: Container) -> str:
    if c.settings.discord_redirect_uri and c.settings.discord_client_secret:
        return "automatic (Discord confirms the server and who added KREUU)"
    if c.settings.discord_redirect_uri:
        return "automatic, but unverified (add DISCORD_CLIENT_SECRET)"
    return "manual: set DISCORD_REDIRECT_URI and DISCORD_CLIENT_SECRET so the website knows when KREUU joins"


def storage_state(c: Container) -> str:
    """Is the database on a disk that survives redeploys? (Railway volume mounted at DATA_DIR)"""
    import os
    if c.settings.database_url.startswith("postgres"):
        return "persistent"
    data_dir = os.environ.get("DATA_DIR", "")
    if data_dir and os.path.ismount(data_dir):
        return "persistent"
    return "temporary (sign-ups are lost on redeploy: add a Railway volume at /data)" if data_dir else "local"


# ---------------------------------------------------------------- support chat
@router.post("/api/v1/support")
async def support(request: Request, c: Container = Depends(get_container)):
    d = await body(request)
    visitor = client_ip(request)
    try:
        return c.support.reply(d.get("messages") or [], visitor, str(d.get("email", ""))[:200], str(d.get("name", ""))[:80])
    except ValueError as e:
        return err(str(e), 422)


# ---------------------------------------------------------------- verified accounts
def bearer(request: Request) -> str:
    h = request.headers.get("authorization", "")
    return h[7:].strip() if h.lower().startswith("bearer ") else ""


@router.post("/api/v1/account/code")
async def account_code(request: Request, c: Container = Depends(get_container)):
    d = await body(request)
    if d.get("adult") is not True:
        return err(ADULT_ONLY, 422)
    try:
        out = c.accounts.send_code(str(d.get("email", ""))[:250], _visitor(request))
        c.store.record_age_check(str(d.get("email", ""))[:250].strip().lower(), "account_18_plus")
        return out
    except FormError as e:
        return err(str(e), 422)


@router.post("/api/v1/account/verify")
async def account_verify(request: Request, c: Container = Depends(get_container)):
    d = await body(request)
    try:
        return c.accounts.verify(str(d.get("email", ""))[:250], str(d.get("code", ""))[:12])
    except FormError as e:
        return err(str(e), 422)


def _me(request: Request, c: Container) -> dict | None:
    return c.accounts.who(bearer(request))


@router.post("/api/v1/account/me")
async def account_me(request: Request, c: Container = Depends(get_container)):
    me = _me(request, c)
    if not me:
        return err("Please sign in again.", 401)
    return {"email": me["email"], "groups": c.manage.groups_for(me["email"])}


@router.post("/api/v1/account/groups/{setup_id}")
async def account_group_update(setup_id: str, request: Request, c: Container = Depends(get_container)):
    me = _me(request, c)
    if not me:
        return err("Please sign in again.", 401)
    d = await body(request)
    try:
        return c.manage.update_setup(c.manage.owned(me["email"], setup_id), d.get("changes") or {})
    except FormError as e:
        return err(str(e), 422)


@router.post("/api/v1/account/groups/{setup_id}/forget")
async def account_group_forget(setup_id: str, request: Request, c: Container = Depends(get_container)):
    me = _me(request, c)
    if not me:
        return err("Please sign in again.", 401)
    try:
        d = await body(request)
        return c.manage.forget_setup(c.manage.owned(me["email"], setup_id), str(d.get("confirm", "")))
    except FormError as e:
        return err(str(e), 422)


@router.post("/api/v1/account/groups/{setup_id}/progress")
async def account_group_progress(setup_id: str, request: Request, c: Container = Depends(get_container)):
    me = _me(request, c)
    if not me:
        return err("Please sign in again.", 401)
    try:
        return c.manage.progress_setup(c.manage.owned(me["email"], setup_id))
    except FormError as e:
        return err(str(e), 422)


@router.post("/api/v1/account/groups/{setup_id}/share")
async def account_group_share(setup_id: str, request: Request, c: Container = Depends(get_container)):
    me = _me(request, c)
    if not me:
        return err("Please sign in again.", 401)
    d = await body(request)
    try:
        return c.manage.share_setup(c.manage.owned(me["email"], setup_id), bool(d.get("on", True)))
    except FormError as e:
        return err(str(e), 422)


@router.post("/api/v1/manage/progress")
async def manage_progress(request: Request, c: Container = Depends(get_container)):
    d = await body(request)
    try:
        s = c.manage._setup(str(d.get("key", "")))
        return c.manage.share_setup(s, bool(d["on"])) if "on" in d else c.manage.progress_setup(s)
    except FormError as e:
        return err(str(e), 422)


@router.get("/p/{token}", response_class=HTMLResponse, include_in_schema=False)
def progress_page(token: str, c: Container = Depends(get_container)):
    """Read-only decisions & progress page a group's owner chose to share."""
    from app.services import progress
    gk = c.store.group_for_share(token) if 16 <= len(token) <= 64 else ""
    if not gk:
        return HTMLResponse("<!doctype html><meta name=robots content=noindex><title>KREUU</title>"
                            "<p style='font:16px system-ui;padding:40px'>This page isn't shared any more. "
                            "Ask the group's owner for a new link.</p>", status_code=404)
    name = next((s.get("connected_name") or s.get("group_name", "") for s in c.store.setups(2000)
                 if s.get("group_key") == gk and s.get("status") == "connected"), "")
    return HTMLResponse(progress.to_page(progress.build(c.store, gk, name)),
                        headers={"x-robots-tag": "noindex, nofollow", "cache-control": "no-store",
                                 "referrer-policy": "no-referrer"})


@router.post("/api/v1/account/signout")
async def account_signout(request: Request, c: Container = Depends(get_container)):
    c.accounts.sign_out(bearer(request))
    return {"ok": True}


# ---------------------------------------------------------------- people's dashboard (private links)
def _visitor(request: Request) -> str:
    return client_ip(request)


@router.post("/api/v1/manage/view")
async def manage_view(request: Request, c: Container = Depends(get_container)):
    d = await body(request)
    keys = [k for k in (d.get("keys") or ([d.get("key")] if d.get("key") else [])) if isinstance(k, str)][:20]
    groups, bad = [], []
    for k in keys:
        try:
            groups.append({"key": k, **c.manage.view(k)})
        except FormError:
            bad.append(k)
    return {"groups": groups, "invalid": bad}


@router.post("/api/v1/manage/update")
async def manage_update(request: Request, c: Container = Depends(get_container)):
    d = await body(request)
    try:
        return {"key": d.get("key", ""), **c.manage.update(str(d.get("key", "")), d.get("changes") or {})}
    except FormError as e:
        return err(str(e), 422)


@router.post("/api/v1/manage/forget")
async def manage_forget(request: Request, c: Container = Depends(get_container)):
    d = await body(request)
    try:
        return c.manage.forget(str(d.get("key", "")), str(d.get("confirm", "")))
    except FormError as e:
        return err(str(e), 422)


# ---------------------------------------------------------------- admin (private)
ADMIN_HEADERS = {"x-robots-tag": "noindex, nofollow", "cache-control": "no-store",
                 "x-frame-options": "DENY", "referrer-policy": "no-referrer"}


def admin_who(request: Request, c: Container) -> str:
    """The team member making this request ('' if none). Signed in by email code, or the emergency key."""
    import hmac
    if c.settings.admin_host and not on_admin_host(request, c):
        return ""                                   # the team site only answers on its own address
    me = c.accounts.who(bearer(request) or request.query_params.get("token", ""), role="admin")
    if me:
        return me["email"]
    given = request.headers.get("x-admin-key") or request.query_params.get("key", "")
    if c.settings.admin_key and given and hmac.compare_digest(given.encode(), c.settings.admin_key.encode()):
        return "admin-key"
    return ""


def admin_ok(request: Request, c: Container) -> JSONResponse | None:
    if c.settings.admin_host and not on_admin_host(request, c):
        return err("Not found.", 404)
    if not admin_who(request, c):
        return err("Please sign in to the KREUU team site.", 401)
    return None


def audit(c: Container, who: str, action: str, **details) -> None:
    c.store.add_signup("audit", who, {"action": action, **{k: str(v)[:200] for k, v in details.items()}})


@router.get("/admin", response_class=HTMLResponse)
def admin_page(request: Request, c: Container = Depends(get_container)):
    if c.settings.admin_host and not on_admin_host(request, c):
        return RedirectResponse(f"https://{c.settings.admin_host}/", status_code=307)
    from app.api.pages import admin_html
    return HTMLResponse(admin_html(), headers=ADMIN_HEADERS)


@router.post("/api/v1/admin/code")
async def admin_code(request: Request, c: Container = Depends(get_container)):
    if c.settings.admin_host and not on_admin_host(request, c):
        return err("Not found.", 404)
    d = await body(request)
    try:
        return c.accounts.send_code(str(d.get("email", ""))[:250], _visitor(request), purpose="admin")
    except FormError as e:
        return err(str(e), 422)


@router.post("/api/v1/admin/verify")
async def admin_verify(request: Request, c: Container = Depends(get_container)):
    if c.settings.admin_host and not on_admin_host(request, c):
        return err("Not found.", 404)
    d = await body(request)
    try:
        out = c.accounts.verify(str(d.get("email", ""))[:250], str(d.get("code", ""))[:12], purpose="admin")
    except FormError as e:
        return err(str(e), 422)
    audit(c, out["email"], "signed in")
    return out


@router.post("/api/v1/admin/action")
async def admin_action(request: Request, c: Container = Depends(get_container)):
    if (bad := admin_ok(request, c)):
        return bad
    who = admin_who(request, c)
    d = await body(request)
    act = str(d.get("action", ""))
    try:
        if act == "link":                       # a fresh private dashboard link for one group
            s = c.store.get_setup(str(d.get("setup_id", "")))
            if not s:
                return err("No such group setup.", 404)
            audit(c, who, "made dashboard link", setup=s["id"], group=s["data"].get("group_name", ""))
            return {"ok": True, "link": c.manage.link(c.manage.new_key(s["id"]))}
        if act == "send_code":                  # email a sign-in code to a person
            out = c.accounts.send_code(str(d.get("email", "")), "team", purpose="user")
            audit(c, who, "sent sign-in code", email=d.get("email", ""))
            return out
        if act == "resolve":                    # mark a complaint resolved / reopen it
            sid = str(d.get("signup_id", ""))
            row = next((r for r in c.store.signups("support") if r["id"] == sid), None)
            if not row:
                return err("No such complaint.", 404)
            data = {**row["data"], "resolved": bool(d.get("resolved", True)), "resolved_by": who,
                    "note": str(d.get("note", row["data"].get("note", "")))[:1000]}
            c.store.update_signup_data(sid, data)
            audit(c, who, "resolved complaint" if data["resolved"] else "reopened complaint", email=row["email"])
            return {"ok": True}
        if act == "sign_out_user":              # end every session for a person (e.g. lost phone)
            n = c.store.end_sessions_for(str(d.get("email", "")).lower())
            audit(c, who, "signed out user", email=d.get("email", ""))
            return {"ok": True, "ended": n}
        if act == "forget_group":               # clear a group's memory, keep settings
            gk = str(d.get("group_key", ""))
            counts = {"messages": c.store.clear_messages(gk), "decisions": c.store.clear_decisions(gk),
                      "action_items": c.store.clear_action_items(gk)}
            audit(c, who, "cleared group memory", group=gk)
            return {"ok": True, "cleared": counts}
        if act == "delete_group":               # delete everything about a group now
            gk = str(d.get("group_key", ""))
            counts = c.store.purge_group(gk)
            audit(c, who, "deleted group data", group=gk)
            return {"ok": True, "deleted": counts}
    except FormError as e:
        return err(str(e), 422)
    return err("Unknown action.", 400)


@router.get("/api/v1/admin/summary")
def admin_summary(request: Request, c: Container = Depends(get_container)):
    if (bad := admin_ok(request, c)):
        return bad
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from app.core.container import STATUS
    today = datetime.now(ZoneInfo("Africa/Lagos")).strftime("%Y-%m-%d")
    lists = {k: c.store.signups(k)[::-1] for k in ("waitlist", "partner", "feedback", "support")}
    used = dict(c.store.usage_report(today))
    removed = {r["group_key"]: r for r in c.store.removed_groups()}
    setups = c.store.setups(1000)
    groups_per_email: dict[str, int] = {}
    for s in setups:
        if s["status"] == "connected":
            groups_per_email[s.get("email", "")] = groups_per_email.get(s.get("email", ""), 0) + 1
    groups = []
    for s in setups:
        gk = s.get("group_key", "")
        g = c.store.get_settings(gk) if gk else None
        groups.append({"setup_id": s["id"], "owner": s.get("email", ""), "group_name": s.get("group_name", ""),
                       "connected_to": s.get("connected_name", ""), "app": s["platform"], "status": s["status"],
                       "group_key": gk, "installer": s.get("installer") or {}, "persona": g.persona if g else s.get("persona", ""),
                       "reply_mode": g.reply_mode if g else "", "used_today": used.get(gk, 0),
                       "messages": c.store.count_messages(gk) if gk else 0,
                       "delete_after": (removed.get(gk) or {}).get("delete_after", 0),
                       "created_at": s["created_at"], "connected_at": s.get("connected_at", 0)})
    accounts = [{**a, "groups": groups_per_email.get(a["email"], 0)} for a in c.store.accounts()]
    open_complaints = sum(1 for r in lists["support"] if not r["data"].get("resolved"))
    health = {}   # counts and timings only, never message text
    for day, name, count, total_ms, max_ms in c.store.metrics(7):
        h = health.setdefault(name, {"count": 0, "total_ms": 0, "max_ms": 0})
        h["count"] += count
        h["total_ms"] += total_ms
        h["max_ms"] = max(h["max_ms"], max_ms)
    for name, h in health.items():
        if h["total_ms"]:
            h["avg_ms"] = h["total_ms"] // max(h["count"], 1)
    return {"me": admin_who(request, c), "health_7_days": health,
            "counts": {**{k: len(v) for k, v in lists.items()}, "open_complaints": open_complaints,
                       "accounts": len(accounts), "setups": len(setups),
                       "connected": sum(1 for g in groups if g["status"] == "connected"), "removed": len(removed)},
            **lists, "accounts": accounts, "groups": groups, "removed": list(removed.values()),
            "audit": c.store.signups("audit")[::-1][:300], "daily_limit": c.settings.daily_group_limit,
            "removed_days": c.settings.removed_group_days,
            "status": {"storage": storage_state(c), "email": c.notifier.email_on, "email_state": c.notifier.email_state(),
                       "sheet": c.notifier.sheet_on,
                       "discord": STATUS.get("discord", "offline"), "telegram": STATUS.get("telegram", "off"),
                       "discord_connect": discord_connect_mode(c)}}


@router.get("/api/v1/admin/export/{kind}.csv")
def admin_export(kind: str, request: Request, c: Container = Depends(get_container)):
    if (bad := admin_ok(request, c)):
        return bad
    import csv
    import io
    from datetime import datetime, timezone
    from fastapi.responses import Response
    if kind in ("waitlist", "partner", "feedback", "support"):
        rows = [{"email": r["email"], "date": datetime.fromtimestamp(r["created_at"], timezone.utc).strftime("%Y-%m-%d %H:%M"),
                 **r["data"]} for r in c.store.signups(kind)]
    elif kind == "setups":
        rows = [{k: v for k, v in r.items() if k != "helps"} for r in c.store.setups(5000)]
    elif kind == "users":
        rows = [{"email": r["email"], "name": r["name"], "created_at": r["created_at"]} for r in c.store.users(5000)]
    else:
        return err("Unknown list.", 404)
    buf = io.StringIO()
    fields = sorted({k for r in rows for k in r}, key=lambda k: (k not in ("email", "date", "name"), k))
    w = csv.DictWriter(buf, fieldnames=fields or ["email"])
    w.writeheader()
    for r in rows:
        w.writerow({k: (", ".join(v) if isinstance(v, list) else v) for k, v in r.items()})
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"content-disposition": f'attachment; filename="kreuu-{kind}.csv"'})


# ---------------------------------------------------------------- website
@router.post("/api/v1/waitlist", status_code=201)
async def waitlist(request: Request, c: Container = Depends(get_container)):
    try:
        return c.website.waitlist(await body(request))
    except FormError as e:
        return err(str(e), 422)


@router.post("/api/v1/partners", status_code=201)
async def partners(request: Request, c: Container = Depends(get_container)):
    try:
        return c.website.partner(await body(request))
    except FormError as e:
        return err(str(e), 422)


@router.post("/api/v1/feedback", status_code=201)
async def feedback(request: Request, c: Container = Depends(get_container)):
    try:
        return c.website.feedback(await body(request))
    except FormError as e:
        return err(str(e), 422)


@router.post("/api/v1/setups", status_code=201)
async def setups(request: Request, c: Container = Depends(get_container)):
    d = await body(request)
    if d.get("adult") is not True:
        return err(ADULT_ONLY, 422)
    if d.get("members_18") is not True:
        return err("Everyone in the group needs to be 18 or older, and to know KREUU is there. Tick the box to "
                   "confirm.", 422)
    if c.settings.require_verified_email:
        me = c.accounts.who(bearer(request))
        if not me:
            return JSONResponse({"error": "Please confirm your email first. We'll send you a 6-digit code.",
                                 "needs_verification": True}, status_code=401)
        d["email"] = me["email"]   # the group belongs to the verified account, whatever the form said
    try:
        return c.website.create_setup(d)
    except FormError as e:
        return err(str(e), 422)


@router.get("/api/v1/setups/{setup_id}")
def setup_status(setup_id: str, c: Container = Depends(get_container)):
    try:
        return c.website.setup_view(setup_id)
    except FormError as e:
        return err(str(e), 404)


@router.get("/api/v1/personas")
def list_personas():
    return {"items": [{"key": p.key, "name": p.name, "emoji": p.emoji, "tagline": p.tagline,
                       "avatar": f"/static/avatars/{p.key}.png"} for p in personas.PERSONAS.values()]}


@router.get("/connect/{setup_id}", response_class=HTMLResponse)
def connect(setup_id: str, c: Container = Depends(get_container)):
    try:
        view = c.website.setup_view(setup_id)
    except FormError as e:
        return HTMLResponse(message_page("This link isn't working", str(e), ok=False), status_code=404)
    return connect_page(view, c.settings.public_base_url.rstrip("/"))


@router.get("/go/{setup_id}/{app}")
def go(setup_id: str, app: str, c: Container = Depends(get_container)):
    try:
        view = c.website.setup_view(setup_id)
    except FormError as e:
        return HTMLResponse(message_page("This link isn't working", str(e), ok=False), status_code=404)
    url = view.get(f"{app}_url", "")
    if not url.startswith("https://discord.com/") and not url.startswith("https://t.me/"):
        return HTMLResponse(message_page("Not available yet", f"KREUU on {app.title()} isn't switched on yet.",
                                         ok=False), status_code=404)
    return RedirectResponse(url, status_code=302)


@router.get("/api/v1/discord/callback", response_class=HTMLResponse)
def discord_callback(state: str = "", guild_id: str = "", code: str = "", error: str = "",
                     c: Container = Depends(get_container)):
    # Discord sends ?code=&guild_id=&state= after "Add to server". With DISCORD_CLIENT_SECRET set,
    # the code is exchanged with Discord to confirm the real server before applying settings.
    if error:
        return message_page("KREUU wasn't added", "Discord said: " + html.escape(error[:120]) + ". You can try the link again.",
                            ok=False)
    try:
        c.website.complete_discord_setup(state, guild_id, code)
    except FormError as e:
        c.notifier.event("setup_problem", {"app": "discord", "problem": str(e)[:300], "setup": state[:20],
                                           "server": guild_id[:25]})
        code_hint = (f" If KREUU is already in your server, type <b>@KREUU connect {html.escape(state[:20])}</b> in any "
                     "channel and it will link itself." if re.fullmatch(r"[a-f0-9]{6,20}", state or "") else "")
        return message_page("Almost there", html.escape(str(e)) + code_hint, ok=False)
    return RedirectResponse(f"/connect/{state}?connected=1", status_code=303)


@router.get("/static/avatars/{name}")
def avatar(name: str):
    path = Path(__file__).resolve().parent.parent / "static" / "avatars" / name
    if not name.endswith(".png") or "/" in name or not path.exists():
        return err("Not found.", 404)
    return FileResponse(path, media_type="image/png", headers={"cache-control": "public, max-age=86400"})


# ---------------------------------------------------------------- auth + dashboard
@router.post("/auth/register", status_code=201)
async def register(request: Request, c: Container = Depends(get_container)):
    legacy_accounts(c)
    d = await body(request)
    return c.auth.register(d.get("email", ""), d.get("password", ""), d.get("name", ""))


@router.post("/auth/login")
async def login(request: Request, c: Container = Depends(get_container)):
    legacy_accounts(c)
    d = await body(request)
    return c.auth.login(d.get("email", ""), d.get("password", ""))


@router.post("/auth/forgot-password", status_code=202)
async def forgot_password(request: Request):
    # Always the same answer, so attackers can't learn which emails have accounts.
    # TODO(backend): send a reset email once the kreuu.org mailbox is set up.
    return {"ok": True, "message": "If that email has an account, we've sent reset instructions."}


@router.get("/me")
def me(user: dict = Depends(current_user)):
    return public_user(user)


@router.get("/me/preferences")
def get_prefs(user: dict = Depends(current_user)):
    return user.get("preferences", {})


@router.patch("/me/preferences")
async def patch_prefs(request: Request, user: dict = Depends(current_user), c: Container = Depends(get_container)):
    allowed = {"purposes", "primary_purpose", "onboarding_complete", "response_length"}
    updates = {k: v for k, v in (await body(request)).items() if k in allowed}
    return c.store.update_preferences(user["id"], updates)


@router.post("/assistant/requests", status_code=201)
async def ask(request: Request, user: dict = Depends(current_user), c: Container = Depends(get_container)):
    d = await body(request)
    task = str(d.get("task_type", "chat"))
    prompt = str(d.get("prompt", "")).strip()
    if not prompt:
        return err("Describe what you'd like KREUU to help with.", 422)
    if len(prompt) > 6000:
        return err("That's a bit long. Keep it under 6,000 characters.", 422)
    fields = d.get("fields") or {}
    if isinstance(fields, dict) and fields:
        prompt += "\n\nDetails:\n" + "\n".join(f"- {k}: {str(v)[:500]}" for k, v in list(fields.items())[:12])
    answer = c.engine.ask(prompt, TASKS.get(task, Action.CHAT), user.get("name") or "the user",
                          persona=str(d.get("persona", "")))
    rid = c.store.add_assistant_request(user["id"], task, prompt, answer)
    return {"id": rid, "task_type": task, "response": answer}


@router.get("/assistant/requests")
def my_requests(user: dict = Depends(current_user), c: Container = Depends(get_container)):
    return {"items": c.store.assistant_requests(user["id"])}


def _owns_group(c: Container, user: dict | None, group_key: str) -> bool:
    """Only the verified account that set KREUU up in a group (or a KREUU admin) may read its record.
    Verified = signed in with a code sent to that email; the old password accounts never proved their email."""
    email = ((user or {}).get("email") or "").lower()
    if not email or not group_key:
        return False
    if email in {e.lower() for e in c.settings.admin_emails}:
        return True
    for sid in c.store.setups_for_email(email):
        s = c.store.get_setup(sid)
        if s and s.get("group_key") == group_key and s.get("status") == "connected" \
                and s["data"].get("email", "").lower() == email:
            return True
    return False


@router.get("/groups/{group_key}/decisions")
def group_decisions(group_key: str, request: Request, c: Container = Depends(get_container)):
    if not _owns_group(c, _me(request, c), group_key):
        return err("Group not found.", 404)     # same answer whether it exists or not
    return {"items": [d.__dict__ for d in c.store.decisions(group_key)]}


@router.get("/groups/{group_key}/action-items")
def group_actions(group_key: str, request: Request, c: Container = Depends(get_container)):
    if not _owns_group(c, _me(request, c), group_key):
        return err("Group not found.", 404)
    return {"items": [a.__dict__ for a in c.store.action_items(group_key)]}


# ---------------------------------------------------------------- Telegram
@router.post("/webhooks/telegram/{secret}")
async def telegram_webhook(secret: str, request: Request, c: Container = Depends(get_container)):
    import asyncio
    import hmac
    from app.integrations.telegram.adapter import accept_update, handle_update, webhook_secret
    token = c.settings.telegram_bot_token
    expected = webhook_secret(token, c.settings.telegram_webhook_secret) if token else ""
    header = request.headers.get("x-telegram-bot-api-secret-token", "")
    # Both the secret address AND Telegram's secret header must match (the header is never in access logs).
    if not expected or not hmac.compare_digest(secret, expected) or not hmac.compare_digest(header, expected):
        return err("Not found.", 404)
    update = await body(request)
    if accept_update(update):
        # Reply in the background so Telegram gets its "OK" instantly and never re-sends the message.
        asyncio.get_running_loop().run_in_executor(None, _safe_handle, handle_update, update, c)
    return {"ok": True}


def _safe_handle(fn, update, c):
    import logging
    try:
        fn(update, c)
    except Exception as exc:
        logging.getLogger("kreuu.telegram").exception("update failed")
        from app.core.reliability import alerts_for
        alerts_for(c.notifier).report("telegram message", exc)


# ---------------------------------------------------------------- icons, link previews, SEO
ASSETS = Path(__file__).resolve().parents[2] / "frontend" / "assets"
PUBLIC_FILES = {"og.png": "image/png", "icon-512.png": "image/png", "icon-192.png": "image/png",
                "apple-touch-icon.png": "image/png", "favicon-32.png": "image/png", "favicon.ico": "image/x-icon"}


VENDOR = ASSETS / "vendor"
VENDOR_TYPES = {".css": "text/css", ".js": "application/javascript", ".woff2": "font/woff2", ".txt": "text/plain"}


@router.get("/vendor/{name}", include_in_schema=False)
def vendor_file(name: str):
    """Fonts and libraries served from kreuu.org itself: no third party sees our visitors, and nobody else's
    server can change the code our pages run."""
    path = VENDOR / name
    kind = VENDOR_TYPES.get(Path(name).suffix)
    if not kind or "/" in name or ".." in name or not path.is_file():
        return err("Not found.", 404)
    return FileResponse(path, media_type=kind, headers={"cache-control": "public, max-age=31536000, immutable",
                                                         "access-control-allow-origin": "*"})


@router.get("/{name}", include_in_schema=False)
def public_file(name: str, c: Container = Depends(get_container)):
    """Favicon, app icons and the link-preview image (og.png), plus robots.txt, sitemap.xml and the web manifest."""
    from fastapi.responses import PlainTextResponse, Response
    base = c.settings.public_base_url.rstrip("/")
    if name == "robots.txt":
        return PlainTextResponse("User-agent: *\nAllow: /\nDisallow: /admin\nDisallow: /api/\nDisallow: /connect/\n"
                                 f"Disallow: /go/\nDisallow: /p/\n\nSitemap: {base}/sitemap.xml\n")
    if name == "sitemap.xml":
        pages = ["", "privacy", "terms"]
        urls = "".join(f"<url><loc>{base}/{p}</loc></url>" for p in pages)
        return Response('<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                        + urls + "</urlset>", media_type="application/xml")
    if name == "site.webmanifest":
        return JSONResponse({"name": "KREUU", "short_name": "KREUU", "start_url": "/", "display": "standalone",
                             "background_color": "#17162F", "theme_color": "#17162F",
                             "icons": [{"src": "/icon-192.png", "sizes": "192x192", "type": "image/png"},
                                       {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png"}]},
                            headers={"content-type": "application/manifest+json"})
    if name in PUBLIC_FILES and (ASSETS / name).exists():
        return FileResponse(ASSETS / name, media_type=PUBLIC_FILES[name],
                            headers={"cache-control": "public, max-age=604800"})
    return err("Not found.", 404)
