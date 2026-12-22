"""Team review screen (``/admin``): approve plans before they are sent, forward them by hand in
assisted mode, log replies, watch alerts and logger health.

Security: disabled (404) unless ``SIMMMER_ADMIN_TOKEN`` is set. Login sets a signed, expiring,
HttpOnly, SameSite=Strict cookie; every form carries a CSRF token derived from that cookie;
repeated failed logins from one address are locked out for a while. Keep this on the API host,
never on the public scoreboard host.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import time
from collections import defaultdict
from pathlib import Path

import pandas as pd
import sqlalchemy as sa
from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response

from . import db, health, messaging, web
from .alerts import acknowledge, open_alerts
from .config import Settings
from .jobs import active_sites, ensure_media, is_working_day
from .plan import language_reviewed
from .voice import is_placeholder_set

COOKIE = "simmmer_admin"
SESSION_HOURS = 12
MAX_FAILS, LOCKOUT_S = 5, 15 * 60

_env = web.environment("admin")
_env.globals["static"] = "/static"


def _sign(token: str, msg: str) -> str:
    return hmac.new(token.encode(), msg.encode(), hashlib.sha256).hexdigest()


def make_router(engine, settings: Settings, clock) -> APIRouter:
    r = APIRouter(prefix="/admin", include_in_schema=False)
    fails: dict[str, list[float]] = defaultdict(list)
    token = settings.admin_token

    def now():
        return db.to_utc_naive(clock())

    def local_today() -> dt.date:
        return pd.Timestamp(now()).tz_localize("UTC").tz_convert(settings.tz).date()

    def local(t) -> pd.Timestamp:
        """A stored UTC time on the clock of the team that reads it."""
        return pd.Timestamp(t).tz_localize("UTC").tz_convert(settings.tz)

    def session_ok(request: Request) -> str | None:
        if not token:
            raise HTTPException(404)
        c = request.cookies.get(COOKIE, "")
        exp, _, sig = c.partition(".")
        if not exp.isdigit() or int(exp) < time.time():
            return None
        return c if hmac.compare_digest(sig, _sign(token, f"session:{exp}")) else None

    def csrf_for(cookie: str) -> str:
        return _sign(token, f"csrf:{cookie}")[:32]

    def require(request: Request, csrf: str | None = None) -> str:
        c = session_ok(request)
        if not c:
            raise HTTPException(303, headers={"Location": "/admin/login"})
        if csrf is not None and not hmac.compare_digest(csrf, csrf_for(c)):
            raise HTTPException(403, "bad CSRF token: reload the page")
        return c

    def page(name: str, request: Request, **ctx) -> HTMLResponse:
        c = session_ok(request) if token else None
        html = _env.get_template(name).render(csrf=csrf_for(c) if c else "", channel=settings.channel,
                                              local=local, tz=settings.tz, **ctx)
        return HTMLResponse(html, headers={**web.HEADERS, "Cache-Control": "no-store",
                                           "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer"})

    # --------------------------------------------------------------- login
    @r.get("/login", response_class=HTMLResponse)
    def login_form(request: Request):
        if not token:
            raise HTTPException(404)
        return page("login.html", request, error=None)

    @r.post("/login")
    def login(request: Request, admin_token: str = Form(...)):
        if not token:
            raise HTTPException(404)
        ip = request.client.host if request.client else "?"
        fails[ip] = [t for t in fails[ip] if t > time.time() - LOCKOUT_S]
        if len(fails[ip]) >= MAX_FAILS:
            return page("login.html", request, error="Too many attempts. Try again in 15 minutes.")
        if not hmac.compare_digest(admin_token.encode(), token.encode()):
            fails[ip].append(time.time())
            return page("login.html", request, error="Wrong token.")
        fails.pop(ip, None)
        exp = str(int(time.time()) + SESSION_HOURS * 3600)
        resp = RedirectResponse("/admin/", status_code=303)
        secure = request.url.scheme == "https"
        resp.set_cookie(COOKIE, f"{exp}.{_sign(token, f'session:{exp}')}", max_age=SESSION_HOURS * 3600,
                        httponly=True, samesite="strict", secure=secure, path="/admin")
        return resp

    @r.post("/logout")
    def logout(request: Request, csrf: str = Form(...)):
        require(request, csrf)
        resp = RedirectResponse("/admin/login", status_code=303)
        resp.delete_cookie(COOKIE, path="/admin")
        return resp

    # --------------------------------------------------------------- dashboard
    @r.get("/", response_class=HTMLResponse)
    def dashboard(request: Request, date: str | None = None):
        require(request)
        day = local_today() + dt.timedelta(days=1)
        if date:
            try:
                day = dt.date.fromisoformat(date)
            except ValueError:
                raise HTTPException(404, "not a date") from None
        with engine.connect() as conn:
            plans = conn.execute(
                sa.select(db.plan.c.id, db.plan.c.site_id, db.plan.c.level_max, db.plan.c.status,
                          db.plan.c.language, db.plan.c.voice_path, db.plan.c.approved_by,
                          db.site.c.alias, db.site.c.site_type)
                .join(db.site, db.site.c.site_id == db.plan.c.site_id)
                .where(db.plan.c.for_date == day).order_by(db.site.c.alias)).mappings().all()
            order = {"high": 0, "caution": 1}          # plans to review first, hottest first
            plans = sorted(plans, key=lambda p: (p["status"] != "pending_review", order.get(p["level_max"], 2)))
            replies = defaultdict(dict)
            for rp in conn.execute(sa.select(db.reply).where(db.reply.c.plan_id.in_([p["id"] for p in plans]))):
                replies[rp.plan_id][rp.phase] = rp.value
            planned = {p["site_id"] for p in plans}
            day_start = pd.Timestamp(day).tz_localize(settings.tz)
            missing = [sid for sid in active_sites(conn, day_start)
                       if sid not in planned and is_working_day(conn, sid, day)]
            stats = _follow_stats(conn, local_today())
            ctx = dict(day=day, prev=day - dt.timedelta(days=1), next=day + dt.timedelta(days=1),
                       plans=[{**p, "draft": not language_reviewed(p["language"] or "en"),
                               "replies": replies.get(p["id"], {})} for p in plans],
                       missing=missing, alerts=open_alerts(conn),
                       devices=health.device_status(conn, now()), stats=stats)
        return page("dashboard.html", request, **ctx)

    @r.post("/alerts/{alert_id}/ack")
    def ack(request: Request, alert_id: int, csrf: str = Form(...), who: str = Form("team")):
        require(request, csrf)
        with engine.begin() as conn:
            acknowledge(conn, alert_id, who or "team", now())
        return RedirectResponse(request.headers.get("referer") or "/admin/", status_code=303)

    # --------------------------------------------------------------- plan
    def _plan(conn, plan_id):
        p = conn.execute(sa.select(db.plan, db.site.c.alias, db.site.c.site_type, db.site.c.shift_start, db.site.c.shift_end)
                         .join(db.site, db.site.c.site_id == db.plan.c.site_id)
                         .where(db.plan.c.id == plan_id)).mappings().first()
        if p is None:
            raise HTTPException(404)
        return dict(p)

    @r.get("/plans/{plan_id}", response_class=HTMLResponse)
    def plan_page(request: Request, plan_id: int, msg: str | None = None):
        require(request)
        with engine.connect() as conn:
            p = _plan(conn, plan_id)
            out = conn.execute(sa.select(db.outbound_message).where(db.outbound_message.c.plan_id == plan_id)
                               .order_by(db.outbound_message.c.id)).mappings().all()
            reps = conn.execute(sa.select(db.reply).where(db.reply.c.plan_id == plan_id)
                                .order_by(db.reply.c.phase)).mappings().all()
        lang = p["language"] or "en"
        hourly = [(pd.Timestamp(ts), lvl, v) for ts, lvl, v in (p["detail"] or {}).get("hourly", [])]
        return page("plan.html", request, p=p, outbound=out, replies=reps, hourly=hourly, msg=msg,
                    draft=not language_reviewed(lang),
                    placeholder_voice=bool(p["voice_path"]) and is_placeholder_set(lang, settings.voice_dir))

    def _back(plan_id, msg):
        return RedirectResponse(f"/admin/plans/{plan_id}?msg={msg}", status_code=303)

    @r.post("/plans/{plan_id}/text")
    def save_text(request: Request, plan_id: int, csrf: str = Form(...), message_text: str = Form(...)):
        require(request, csrf)
        with engine.begin() as conn:
            p = _plan(conn, plan_id)
            if p["status"] != "pending_review":
                return _back(plan_id, "Only plans waiting for review can be edited.")
            text = message_text.replace("\r\n", "\n").strip()[:3000]
            conn.execute(sa.update(db.plan).where(db.plan.c.id == plan_id)
                         .values(message_text=text, edited=text != p["message_text"] or p["edited"]))
        return _back(plan_id, "Text saved.")

    @r.post("/plans/{plan_id}/approve")
    def approve(request: Request, plan_id: int, csrf: str = Form(...), who: str = Form(...)):
        require(request, csrf)
        who = who.strip()[:40]
        if not who:
            return _back(plan_id, "Enter your initials to approve.")
        with engine.begin() as conn:
            res = conn.execute(sa.update(db.plan).where(db.plan.c.id == plan_id)
                               .where(db.plan.c.status == "pending_review")
                               .values(status="approved", approved_by=who, approved_ts=now()))
        return _back(plan_id, "Approved." if res.rowcount else "Not waiting for review.")

    @r.post("/plans/{plan_id}/reject")
    def reject(request: Request, plan_id: int, csrf: str = Form(...), note: str = Form(""),
               who: str = Form("")):
        require(request, csrf)
        with engine.begin() as conn:
            conn.execute(sa.update(db.plan).where(db.plan.c.id == plan_id)
                         .where(db.plan.c.status.in_(("pending_review", "approved")))
                         .values(status="rejected", review_note=note[:500] or None,
                                 approved_by=who[:40] or None, approved_ts=now()))
        return _back(plan_id, "Rejected: it will not be sent.")

    @r.post("/plans/{plan_id}/send")
    def send_now(request: Request, plan_id: int, csrf: str = Form(...)):
        require(request, csrf)
        with engine.begin() as conn:
            res = messaging.send_plan(conn, settings, plan_id, now())
        return _back(plan_id, f"Send: {res.get('status') or res.get('error')}")

    @r.post("/plans/{plan_id}/forwarded")
    def forwarded(request: Request, plan_id: int, csrf: str = Form(...), kind: str = Form("plan"),
                  who: str = Form("team")):
        require(request, csrf)
        if kind not in ("plan", "voice", "post_shift"):
            raise HTTPException(400)
        with engine.begin() as conn:
            p = _plan(conn, plan_id)
            if p["status"] not in ("approved", "sent"):
                return _back(plan_id, "Approve the plan before forwarding it.")
            messaging.mark_forwarded(conn, plan_id, kind, now(), who or "team")
        return _back(plan_id, "Marked as forwarded.")

    @r.post("/plans/{plan_id}/reply")
    def log_reply(request: Request, plan_id: int, csrf: str = Form(...), phase: str = Form(...),
                  value: str = Form(...), reason: str = Form("")):
        require(request, csrf)
        with engine.begin() as conn:
            _plan(conn, plan_id)
            try:
                messaging.record_reply(conn, plan_id, phase, value, now(), reason=reason.strip(), source="manual")
            except ValueError as e:
                return _back(plan_id, str(e))
        return _back(plan_id, "Reply logged.")

    @r.get("/media/{plan_id}/{kind}")
    def media(request: Request, plan_id: int, kind: str):
        require(request)
        if kind not in ("chart", "voice"):
            raise HTTPException(404)
        with engine.begin() as conn:
            _plan(conn, plan_id)
            paths = ensure_media(conn, plan_id, settings.media_dir, settings.voice_dir)
        path = paths[f"{kind}_path"]
        if not path or not Path(path).is_file():
            raise HTTPException(404)
        return FileResponse(path, headers={"Cache-Control": "no-store"})

    return r


def _follow_stats(conn, today: dt.date, days: int = 14) -> dict:
    since = today - dt.timedelta(days=days)
    sent = conn.execute(sa.select(sa.func.count()).select_from(db.plan)
                        .where(db.plan.c.status == "sent").where(db.plan.c.for_date > since)).scalar()
    rows = conn.execute(sa.select(db.reply.c.phase, db.reply.c.value, sa.func.count())
                        .join(db.plan, db.plan.c.id == db.reply.c.plan_id)
                        .where(db.plan.c.for_date > since)
                        .group_by(db.reply.c.phase, db.reply.c.value)).all()
    counts = {f"{p}_{v}": n for p, v, n in rows}
    return {"days": days, "sent": sent, **counts}
