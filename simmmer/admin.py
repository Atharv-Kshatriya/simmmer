"""Team review screen (``/admin``): approve plans before they are sent, forward them by hand in
assisted mode, log replies, watch alerts and logger health. Owners also manage the team's accounts.

Security: disabled (404) unless ``SIMMMER_ADMIN_TOKEN`` is set. Each person has an account
(``accounts.py``); every request looks up the session in the database, so removed people are out
at once. The cookie is HttpOnly and SameSite=Strict; every form carries a CSRF token derived from
it; repeated failed logins are locked out per account and per address. Keep this on the API host,
never on the public scoreboard host.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import os
from collections import defaultdict
from pathlib import Path
from urllib.parse import quote

import pandas as pd
import sqlalchemy as sa
from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse

from . import accounts, db, health, messaging, plan as plan_mod, relief, web, worker_pilot
from .accounts import AccountError, Member
from .alerts import acknowledge, open_alerts
from .config import Settings
from .jobs import active_sites, ensure_media, is_working_day
from .plan import language_reviewed, load_thresholds
from .voice import is_placeholder_set

COOKIE = "simmmer_admin"
LOCKED = "Too many attempts. Try again in 15 minutes."

_env = web.environment("admin")
_env.globals["static"] = "/static"


def _sign(token: str, msg: str) -> str:
    return hmac.new(token.encode(), msg.encode(), hashlib.sha256).hexdigest()


def _to(path: str) -> RedirectResponse:
    return RedirectResponse(path, status_code=303)


def make_router(engine, settings: Settings, clock) -> APIRouter:
    r = APIRouter(prefix="/admin", include_in_schema=False)
    by_account, by_address, by_change = accounts.Throttle(5), accounts.Throttle(20), accounts.Throttle(5)
    token = settings.admin_token

    def now():
        return db.to_utc_naive(clock())

    def local_today() -> dt.date:
        return pd.Timestamp(now()).tz_localize("UTC").tz_convert(settings.tz).date()

    def local(t) -> pd.Timestamp:
        """A stored UTC time on the clock of the team that reads it."""
        return pd.Timestamp(t).tz_localize("UTC").tz_convert(settings.tz)

    def session(request: Request) -> Member | None:
        """The person behind this request, looked up once per request."""
        if not token:
            raise HTTPException(404)
        if not hasattr(request.state, "member"):
            with engine.connect() as conn:
                request.state.member = accounts.find_session(conn, request.cookies.get(COOKIE, ""), now())
        return request.state.member

    def csrf_for(request: Request) -> str:
        return _sign(token, f"csrf:{request.cookies.get(COOKIE, '')}")[:32]

    def require(request: Request, csrf: str | None = None, *, owner: bool = False,
                temporary_ok: bool = False) -> Member:
        """Every page and action goes through here. No rule met means no access."""
        me = session(request)
        if me is None:
            raise HTTPException(303, headers={"Location": "/admin/login"})
        if csrf is not None and not hmac.compare_digest(csrf.encode(), csrf_for(request).encode()):
            raise HTTPException(403, "bad CSRF token: reload the page")
        if me.temporary and not temporary_ok:
            raise HTTPException(303, headers={"Location": "/admin/password"})
        if owner and not me.owner:
            raise HTTPException(404)
        return me

    def page(template: str, request: Request, /, **ctx) -> HTMLResponse:
        me = session(request)
        html = _env.get_template(template).render(me=me, csrf=csrf_for(request) if me else "", channel=settings.channel,
                                              local=local, tz=settings.tz, **ctx)
        return HTMLResponse(html, headers={**web.HEADERS, "Cache-Control": "no-store",
                                           "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer"})

    def logged_in(request: Request, session_token: str, to: str = "/admin/") -> RedirectResponse:
        resp = _to(to)
        resp.set_cookie(COOKIE, session_token, max_age=accounts.SESSION_HOURS * 3600,
                        httponly=True, samesite="strict", secure=request.url.scheme == "https", path="/admin")
        return resp

    def address(request: Request) -> str:
        """Who is asking. On Render a visitor can fake X-Forwarded-For, but Cloudflare, which every
        request there passes, always sets its own header. Elsewhere that header proves nothing."""
        real = request.headers.get("cf-connecting-ip") if os.environ.get("RENDER") else None
        return (real or (request.client.host if request.client else "?"))[:64]

    # --------------------------------------------------------------- login
    @r.get("/login", response_class=HTMLResponse)
    def login_form(request: Request):
        if session(request):
            return _to("/admin/")
        with engine.connect() as conn:
            if not accounts.any_member(conn):
                return _to("/admin/setup")
        return page("login.html", request, error=None, username="")

    @r.post("/login")
    def login(request: Request, username: str = Form(""), password: str = Form("")):
        session(request)
        who = accounts.clean_username(username)[:60]
        if not (by_address.allow(address(request)) and by_account.allow(who)):
            return page("login.html", request, error=LOCKED, username=who)
        try:
            resp = logged_in(request, accounts.log_in(engine, who, password, now()))
        except AccountError as e:
            if isinstance(e, accounts.Busy):
                by_account.forgive(who)
                by_address.forgive(address(request))
            return page("login.html", request, error=str(e), username=who)
        by_account.forgive(who, everything=True)
        by_address.forgive(address(request))
        return resp

    @r.post("/logout")
    def logout(request: Request, csrf: str = Form(...)):
        require(request, csrf, temporary_ok=True)
        with engine.begin() as conn:
            accounts.end_session(conn, request.cookies.get(COOKIE, ""))
        resp = _to("/admin/login")
        resp.delete_cookie(COOKIE, path="/admin")
        return resp

    # The team token makes the first owner account. Later it only lets an owner who forgot the
    # password choose a new one.
    @r.get("/setup", response_class=HTMLResponse)
    def setup_form(request: Request):
        session(request)
        with engine.connect() as conn:
            return page("setup.html", request, first=not accounts.any_member(conn), error=None, name="", username="")

    @r.post("/setup")
    def setup(request: Request, admin_token: str = Form(""), name: str = Form(""), username: str = Form(""),
              password: str = Form("")):
        session(request)
        username = accounts.clean_username(username)[:60]
        with engine.connect() as conn:
            first = not accounts.any_member(conn)
        try:
            if not by_address.allow(address(request)):
                raise AccountError(LOCKED)
            if not hmac.compare_digest(admin_token.encode(), token.encode()):
                raise AccountError("Wrong team token.")
            by_address.forgive(address(request))
            with engine.begin() as conn:
                if first:
                    mid, _ = accounts.create(conn, name, username, "owner", now(), password)
                    accounts.record(conn, None, "Created the first owner account", now(), note=" ".join(name.split()))
                else:
                    mid = conn.execute(sa.select(db.member.c.id).where(db.member.c.username == username)
                                       .where(db.member.c.role == "owner").where(db.member.c.active)).scalar()
                    if mid is None:
                        raise AccountError("No owner has that username.")
                    accounts.set_password(conn, mid, password)
                    accounts.record(conn, None, "Set a new owner password", now(), note=username)
                resp = logged_in(request, accounts.start_session(conn, mid, now()), "/admin/team" if first else "/admin/")
        except AccountError as e:
            return page("setup.html", request, first=first, error=str(e), name=name[:60], username=username)
        by_account.forgive(username, everything=True)
        return resp

    @r.get("/password", response_class=HTMLResponse)
    def password_form(request: Request):
        require(request, temporary_ok=True)
        return page("password.html", request, error=None)

    @r.post("/password")
    def change_password(request: Request, csrf: str = Form(...), current: str = Form(""), password: str = Form("")):
        me = require(request, csrf, temporary_ok=True)
        try:
            if not by_change.allow(me.username):        # apart from logins: others can fail those on purpose
                raise AccountError(LOCKED)
            with engine.connect() as conn:
                stored = accounts.get(conn, me.id)["password_hash"]
            if not accounts.verify_password(current, stored):
                raise AccountError("That is not your current password.")
            by_change.forgive(me.username, everything=True)
            if current == password:
                raise AccountError("Choose a password you are not using now.")
            with engine.begin() as conn:
                accounts.set_password(conn, me.id, password, was=stored)
                accounts.record(conn, me, "Changed their password", now())
                return logged_in(request, accounts.start_session(conn, me.id, now()))
        except AccountError as e:
            return page("password.html", request, error=str(e))

    # --------------------------------------------------------------- team (owners only)
    def team_page(request: Request, **ctx) -> HTMLResponse:
        with engine.connect() as conn:
            return page("team.html", request, people=accounts.everyone(conn), log=accounts.history(conn), now=now(),
                        **{"msg": None, "error": None, "fresh": None, "form": {}, **ctx})

    def person(conn, member_id: int):
        m = accounts.get(conn, member_id)
        if m is None:
            raise HTTPException(404)
        return m

    @r.get("/team", response_class=HTMLResponse)
    def team(request: Request, msg: str | None = None):
        require(request, owner=True)
        return team_page(request, msg=msg)

    @r.post("/team")
    def add_person(request: Request, csrf: str = Form(...), name: str = Form(""), username: str = Form(""),
                   role: str = Form("member")):
        me = require(request, csrf, owner=True)
        try:
            with engine.begin() as conn:
                mid, password = accounts.create(conn, name, username, role, now())
                m = accounts.get(conn, mid)
                accounts.record(conn, me, "Added an owner" if role == "owner" else "Added a member", now(), note=m["name"])
        except AccountError as e:
            return team_page(request, error=str(e), form={"name": name[:60], "username": username[:60], "role": role})
        return team_page(request, fresh={"name": m["name"], "username": m["username"], "password": password})

    @r.post("/team/{member_id}/reset")
    def reset_person(request: Request, member_id: int, csrf: str = Form(...)):
        me = require(request, csrf, owner=True)
        if member_id == me.id:
            return _to("/admin/password")
        try:
            with engine.begin() as conn:
                m = person(conn, member_id)
                password = accounts.reset_password(conn, member_id, now())
                accounts.record(conn, me, "Gave a new temporary password", now(), note=m["name"])
        except AccountError as e:
            return team_page(request, error=str(e))
        by_account.forgive(m["username"], everything=True)
        return team_page(request, fresh={"name": m["name"], "username": m["username"], "password": password})

    @r.post("/team/{member_id}/access")
    def set_access(request: Request, member_id: int, csrf: str = Form(...), active: bool = Form(...)):
        me = require(request, csrf, owner=True)
        if member_id == me.id:
            return team_page(request, error="You cannot remove your own access. Ask another owner.")
        try:
            with engine.begin() as conn:
                m = person(conn, member_id)
                accounts.change(conn, member_id, active=active)
                accounts.record(conn, me, "Gave access back" if active else "Removed access", now(), note=m["name"])
        except AccountError as e:
            return team_page(request, error=str(e))
        return _to("/admin/team?msg=" + quote(f"{m['name']} can log in again." if active else
                                              f"{m['name']} is logged out and can no longer log in."))

    @r.post("/team/{member_id}/role")
    def set_role(request: Request, member_id: int, csrf: str = Form(...), role: str = Form(...)):
        me = require(request, csrf, owner=True)
        try:
            with engine.begin() as conn:
                m = person(conn, member_id)
                accounts.change(conn, member_id, role=role)
                accounts.record(conn, me, "Made an owner" if role == "owner" else "Made a member", now(), note=m["name"])
        except AccountError as e:
            return team_page(request, error=str(e))
        if member_id == me.id:
            return _to("/admin/")
        return _to("/admin/team?msg=" + quote(f"{m['name']} is now {'an owner' if role == 'owner' else 'a member'}."))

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
    def ack(request: Request, alert_id: int, csrf: str = Form(...)):
        me = require(request, csrf)
        with engine.begin() as conn:
            message = conn.execute(sa.select(db.alert.c.message).where(db.alert.c.id == alert_id)).scalar()
            if message is None:
                raise HTTPException(404)
            acknowledge(conn, alert_id, me.name, now())
            accounts.record(conn, me, "Marked an alert as done", now(), note=message)
        return _to("/admin/")

    # --------------------------------------------------------------- plan
    def _plan(conn, plan_id):
        p = conn.execute(sa.select(db.plan, db.site.c.alias, db.site.c.site_type, db.site.c.shift_start,
                                   db.site.c.shift_end, db.site.c.threshold_profile)
                         .join(db.site, db.site.c.site_id == db.plan.c.site_id)
                         .where(db.plan.c.id == plan_id)).mappings().first()
        if p is None:
            raise HTTPException(404)
        return dict(p)

    def _plan_fc_day(conn, p: dict) -> pd.DataFrame | None:
        if not p.get("issued_ts"):
            return None
        day0 = pd.Timestamp(p["for_date"]).tz_localize(settings.tz)
        rows = conn.execute(
            sa.select(db.site_forecast.c.valid_ts, db.site_forecast.c.wbgt_p50, db.site_forecast.c.wbgt_p80)
            .where(db.site_forecast.c.site_id == p["site_id"])
            .where(db.site_forecast.c.issued_ts == p["issued_ts"])
            .where(db.site_forecast.c.valid_ts >= db.to_utc_naive(day0))
            .where(db.site_forecast.c.valid_ts < db.to_utc_naive(day0 + pd.Timedelta(days=1)))
            .order_by(db.site_forecast.c.valid_ts)
        ).all()
        if not rows:
            return None
        df = pd.DataFrame(rows, columns=["valid_ts", "wbgt_p50", "wbgt_p80"])
        df.index = db.utc_index(df.pop("valid_ts")).tz_convert(settings.tz)
        return df

    @r.get("/plans/{plan_id}", response_class=HTMLResponse)
    def plan_page(request: Request, plan_id: int, msg: str | None = None, suggest: str | None = None,
                  reason: str | None = None):
        require(request)
        with engine.connect() as conn:
            p = _plan(conn, plan_id)
            out = conn.execute(sa.select(db.outbound_message).where(db.outbound_message.c.plan_id == plan_id)
                               .order_by(db.outbound_message.c.id)).mappings().all()
            reps = conn.execute(sa.select(db.reply).where(db.reply.c.plan_id == plan_id)
                                .order_by(db.reply.c.phase)).mappings().all()
            log = accounts.history(conn, p)
            workers = worker_pilot.list_workers(conn, site_id=p["site_id"], active_only=True)
            dispatches = worker_pilot.list_dispatches(conn, settings, plan_id)
            fc_day = _plan_fc_day(conn, p)
        lang = p["language"] or "en"
        detail = p["detail"] or {}
        hourly = [(pd.Timestamp(ts), lvl, v) for ts, lvl, v in detail.get("hourly", [])]
        th = load_thresholds(p.get("threshold_profile") or "screening_v0")
        last_pre_no = any(rp["phase"] == "pre" and rp["value"] == "not_possible" for rp in reps)
        deny_reason = reason or ("deadline" if last_pre_no else "")
        show_suggestions = bool(suggest) or last_pre_no
        alternatives = plan_mod.suggest_alternatives(
            hourly, p["shift_start"], p["shift_end"], th, p["site_type"],
            deny_reason=deny_reason or None, alias=p["alias"],
            for_date=pd.Timestamp(p["for_date"]), lang=lang, fc_day=fc_day,
        )
        sup_choice = detail.get("supervisor_choice") or {}
        relief_guide = relief.get_relief_guide(
            p["site_type"], p["level_max"] or "normal",
            deadline_locked=(sup_choice.get("mode") == "deadline_locked"),
        )
        return page("plan.html", request, p=p, outbound=out, replies=reps, hourly=hourly, msg=msg, log=log,
                    draft=not language_reviewed(lang),
                    placeholder_voice=bool(p["voice_path"]) and is_placeholder_set(lang, settings.voice_dir),
                    workers=workers, dispatches=dispatches, alternatives=alternatives,
                    show_suggestions=show_suggestions, deny_reason=deny_reason,
                    deny_reasons=plan_mod.DENY_REASONS, modes=plan_mod.SUPERVISOR_MODES,
                    break_styles=plan_mod.BREAK_STYLES, heavy_prefs=plan_mod.HEAVY_PREFS,
                    shift_offsets=plan_mod.SHIFT_OFFSETS, sup_choice=sup_choice,
                    relief_guide=relief_guide, station_roles=relief.STATION_ROLES,
                    schedule_slots=detail.get("schedule_slots") or [])

    def _back(plan_id, msg, extra: str = ""):
        return _to(f"/admin/plans/{plan_id}?msg={quote(str(msg))}{extra}")

    @r.post("/plans/{plan_id}/text")
    def save_text(request: Request, plan_id: int, csrf: str = Form(...), message_text: str = Form(...)):
        me = require(request, csrf)
        with engine.begin() as conn:
            p = _plan(conn, plan_id)
            if p["status"] != "pending_review":
                return _back(plan_id, "Only plans waiting for review can be edited.")
            text = message_text.replace("\r\n", "\n").strip()[:3000]
            conn.execute(sa.update(db.plan).where(db.plan.c.id == plan_id)
                         .values(message_text=text, edited=text != p["message_text"] or p["edited"]))
            if text != p["message_text"]:
                accounts.record(conn, me, "Edited the message", now(), plan=p)
        return _back(plan_id, "Text saved.")

    @r.post("/plans/{plan_id}/approve")
    def approve(request: Request, plan_id: int, csrf: str = Form(...)):
        me = require(request, csrf)
        with engine.begin() as conn:
            p = _plan(conn, plan_id)
            res = conn.execute(sa.update(db.plan).where(db.plan.c.id == plan_id)
                               .where(db.plan.c.status == "pending_review")
                               .values(status="approved", approved_by=me.name, approved_ts=now()))
            if res.rowcount:
                accounts.record(conn, me, "Approved", now(), plan=p)
        return _back(plan_id, "Approved." if res.rowcount else "Not waiting for review.")

    @r.post("/plans/{plan_id}/supervisor-accept")
    def supervisor_accept(request: Request, plan_id: int, csrf: str = Form(...)):
        me = require(request, csrf)
        with engine.begin() as conn:
            p = _plan(conn, plan_id)
            if p["status"] == "rejected":
                return _back(plan_id, "This plan was rejected. Apply a suggested alternative first.")
            t = now()
            if p["status"] == "pending_review":
                conn.execute(sa.update(db.plan).where(db.plan.c.id == plan_id)
                             .values(status="approved", approved_by=me.name, approved_ts=t))
            messaging.record_reply(conn, plan_id, "pre", "ok", t,
                                   reason="Accepted by supervisor", source="supervisor")
            accounts.record(conn, me, "Supervisor accepted the shift plan", t, plan=p)
            dispatch = worker_pilot.dispatch_plan_to_workers(conn, settings, plan_id, t)
        if dispatch.get("no_workers"):
            return _back(plan_id, "Shift plan accepted. Add pilot workers in Workers to share detailed plans on WhatsApp.")
        if dispatch.get("sent"):
            return _back(plan_id, f"Shift plan accepted & sent on WhatsApp to {dispatch['sent']} worker(s).")
        return _back(plan_id, f"Shift plan accepted! {dispatch.get('ready', 0)} personalized worker plan(s) are ready to send on WhatsApp below.")

    @r.post("/plans/{plan_id}/supervisor-deny")
    def supervisor_deny(request: Request, plan_id: int, csrf: str = Form(...),
                        deny_reason: str = Form("deadline"), note: str = Form("")):
        me = require(request, csrf)
        reason_key = deny_reason if deny_reason in plan_mod.DENY_REASONS else "other"
        reason_label = plan_mod.DENY_REASONS[reason_key]
        full_reason = f"{reason_label}: {note.strip()}" if note.strip() else reason_label
        with engine.begin() as conn:
            p = _plan(conn, plan_id)
            t = now()
            # Keep plan editable so supervisor can pick a suggested alternative right away.
            if p["status"] == "rejected":
                conn.execute(sa.update(db.plan).where(db.plan.c.id == plan_id).values(status="pending_review"))
            conn.execute(sa.update(db.plan).where(db.plan.c.id == plan_id)
                         .values(review_note=full_reason[:500]))
            messaging.record_reply(conn, plan_id, "pre", "not_possible", t,
                                   reason=full_reason, source="supervisor")
            accounts.record(conn, me, "Supervisor denied plan and asked for alternatives", t,
                            plan=p, note=full_reason)
        return _back(plan_id, "Plan denied — we prepared 3 alternative shift plans below tailored to your reason.",
                     extra=f"&suggest=1&reason={quote(reason_key)}#alternatives")

    @r.post("/plans/{plan_id}/apply-choice")
    def apply_choice(request: Request, plan_id: int, csrf: str = Form(...),
                     mode: str = Form("balanced"), shift_offset_h: int = Form(0),
                     heavy_pref: str = Form("before_peak"), break_style: str = Form("hourly_10"),
                     rotation_groups: int = Form(2), accept_now: str = Form("")):
        me = require(request, csrf)
        with engine.begin() as conn:
            p = _plan(conn, plan_id)
            if p["status"] == "sent":
                return _back(plan_id, "This plan has already been sent.")
            detail = p["detail"] or {}
            hourly = [(pd.Timestamp(ts), lvl, v) for ts, lvl, v in detail.get("hourly", [])]
            th = load_thresholds(p.get("threshold_profile") or "screening_v0")
            fc_day = _plan_fc_day(conn, p)
            prefs = {
                "mode": mode,
                "shift_offset_h": shift_offset_h,
                "heavy_pref": heavy_pref,
                "break_style": break_style,
                "rotation_groups": rotation_groups,
            }
            custom = plan_mod.build_custom_plan(
                hourly, p["shift_start"], p["shift_end"], th, p["site_type"], prefs,
                alias=p["alias"], for_date=pd.Timestamp(p["for_date"]),
                lang=p["language"] or "en", fc_day=fc_day,
            )
            t = now()
            new_status = "approved" if accept_now == "1" else "pending_review"
            conn.execute(sa.update(db.plan).where(db.plan.c.id == plan_id).values(
                level_max=custom["level_max"],
                hot_window=custom["hot_window"],
                lines=custom["lines"],
                detail=custom["detail"],
                message_text=custom["message_text"],
                edited=True,
                status=new_status,
                approved_by=me.name if accept_now == "1" else p["approved_by"],
                approved_ts=t if accept_now == "1" else p["approved_ts"],
            ))
            note = f"{custom['title']} ({custom['shift_start']}–{custom['shift_end']}, {break_style})"
            accounts.record(conn, me, "Applied supervisor choice plan", t, plan=p, note=note)
            if accept_now == "1":
                messaging.record_reply(conn, plan_id, "pre", "ok", t,
                                       reason=f"Accepted custom plan: {custom['title']}", source="supervisor")
                dispatch = worker_pilot.dispatch_plan_to_workers(conn, settings, plan_id, t, force=True)
                if dispatch.get("no_workers"):
                    return _back(plan_id, f"Applied & accepted '{custom['title']}'. Add pilot workers to send on WhatsApp.")
                return _back(plan_id, f"Applied & accepted '{custom['title']}'! {dispatch.get('count', 0)} worker plan(s) prepared.")
        return _back(plan_id, f"Updated with '{custom['title']}' ({custom['shift_start']}–{custom['shift_end']}). Review and accept to send to workers.")

    @r.post("/plans/{plan_id}/dispatch-workers")
    def dispatch_workers(request: Request, plan_id: int, csrf: str = Form(...), force: str = Form("")):
        me = require(request, csrf)
        with engine.begin() as conn:
            p = _plan(conn, plan_id)
            if p["status"] not in ("approved", "sent"):
                return _back(plan_id, "Accept the shift plan before sending to workers.")
            dispatch = worker_pilot.dispatch_plan_to_workers(conn, settings, plan_id, now(), force=(force == "1"))
            accounts.record(conn, me, "Prepared worker WhatsApp pilot messages", now(), plan=p,
                            note=f"{dispatch.get('count', 0)} workers")
        if dispatch.get("no_workers"):
            return _back(plan_id, "No active pilot workers enrolled for this site yet.")
        return _back(plan_id, f"Worker pilot ready: {dispatch.get('ready', 0)} ready, {dispatch.get('sent', 0)} sent, {dispatch.get('failed', 0)} failed.")

    @r.post("/plans/{plan_id}/dispatches/{dispatch_id}/sent")
    def dispatch_sent(request: Request, plan_id: int, dispatch_id: int, csrf: str = Form(...)):
        me = require(request, csrf)
        with engine.begin() as conn:
            p = _plan(conn, plan_id)
            worker_pilot.mark_dispatch_sent(conn, dispatch_id, now())
            accounts.record(conn, me, "Marked worker WhatsApp message as sent", now(), plan=p)
        return _back(plan_id, "Worker message marked as sent.")

    @r.post("/plans/{plan_id}/dispatches/mark-all-sent")
    def dispatch_all_sent(request: Request, plan_id: int, csrf: str = Form(...)):
        me = require(request, csrf)
        with engine.begin() as conn:
            p = _plan(conn, plan_id)
            n = worker_pilot.mark_all_dispatches_sent(conn, plan_id, now())
            accounts.record(conn, me, "Marked all worker WhatsApp messages as sent", now(), plan=p, note=f"{n} sent")
        return _back(plan_id, f"Marked {n} worker message(s) as sent.")

    @r.post("/plans/{plan_id}/reject")
    def reject(request: Request, plan_id: int, csrf: str = Form(...), note: str = Form("")):
        me = require(request, csrf)
        with engine.begin() as conn:
            p = _plan(conn, plan_id)
            res = conn.execute(sa.update(db.plan).where(db.plan.c.id == plan_id)
                               .where(db.plan.c.status.in_(("pending_review", "approved")))
                               .values(status="rejected", review_note=note[:500] or None,
                                       approved_by=me.name, approved_ts=now()))
            if res.rowcount:
                accounts.record(conn, me, "Withdrew" if p["status"] == "approved" else "Rejected", now(), plan=p, note=note)
        return _back(plan_id, "Rejected: it will not be sent." if res.rowcount else "This plan can no longer be rejected.")

    @r.post("/plans/{plan_id}/send")
    def send_now(request: Request, plan_id: int, csrf: str = Form(...)):
        me = require(request, csrf)
        with engine.begin() as conn:
            p = _plan(conn, plan_id)
            res = messaging.send_plan(conn, settings, plan_id, now())
            accounts.record(conn, me, "Pressed send", now(), plan=p, note=str(res.get("status") or res.get("error")))
        return _back(plan_id, f"Send: {res.get('status') or res.get('error')}")

    @r.post("/plans/{plan_id}/forwarded")
    def forwarded(request: Request, plan_id: int, csrf: str = Form(...), kind: str = Form("plan")):
        me = require(request, csrf)
        if kind not in ("plan", "voice", "post_shift"):
            raise HTTPException(400)
        with engine.begin() as conn:
            p = _plan(conn, plan_id)
            if p["status"] not in ("approved", "sent"):
                return _back(plan_id, "Approve the plan before forwarding it.")
            messaging.mark_forwarded(conn, plan_id, kind, now(), me.name)
            accounts.record(conn, me, "Asked how the shift went" if kind == "post_shift" else "Forwarded it", now(), plan=p)
        return _back(plan_id, "Marked as asked." if kind == "post_shift" else "Marked as forwarded.")

    @r.post("/plans/{plan_id}/reply")
    def log_reply(request: Request, plan_id: int, csrf: str = Form(...), phase: str = Form(...),
                  value: str = Form(...), reason: str = Form("")):
        me = require(request, csrf)
        with engine.begin() as conn:
            p = _plan(conn, plan_id)
            try:
                messaging.record_reply(conn, plan_id, phase, value, now(), reason=reason.strip(), source="manual")
            except ValueError as e:
                return _back(plan_id, str(e))
            when, answer = "evening before" if phase == "pre" else "after the shift", "yes" if value == "ok" else "no"
            accounts.record(conn, me, "Saved the site’s reply", now(), plan=p, note=f"{when}: {answer}")
        return _back(plan_id, "Reply logged.")

    # --------------------------------------------------------------- heat relief suggestions
    @r.get("/relief", response_class=HTMLResponse)
    def relief_page(request: Request, site: str | None = None, site_type: str | None = None,
                    level: str = "high", deadline: str = "1"):
        require(request)
        with engine.connect() as conn:
            sites = [dict(s) for s in conn.execute(sa.select(db.site).order_by(db.site.c.alias)).mappings().all()]
            selected_site = None
            if site:
                selected_site = next((s for s in sites if s["site_id"] == site), None)
            elif not site_type and sites:
                selected_site = sites[0]
            latest_plan = None
            if selected_site:
                latest_plan = conn.execute(
                    sa.select(db.plan.c.id, db.plan.c.for_date, db.plan.c.level_max, db.plan.c.detail)
                    .where(db.plan.c.site_id == selected_site["site_id"])
                    .order_by(db.plan.c.for_date.desc()).limit(1)
                ).mappings().first()
                if not site_type:
                    site_type = selected_site["site_type"]
                if level == "high" and latest_plan and latest_plan["level_max"] and "level" not in request.query_params:
                    level = latest_plan["level_max"]
        chosen_type = site_type if site_type in relief.SITE_TYPES else "kitchen"
        deadline_locked = deadline in ("1", "true", "yes", "on")
        guide = relief.get_relief_guide(chosen_type, level, deadline_locked=deadline_locked)
        return page("relief.html", request, sites=sites, selected_site=selected_site,
                    latest_plan=dict(latest_plan) if latest_plan else None,
                    site_types=relief.SITE_TYPES, level_labels=relief.LEVEL_LABELS,
                    station_roles=relief.STATION_ROLES, guide=guide,
                    chosen_type=chosen_type, chosen_level=guide["level"],
                    deadline_locked=deadline_locked)

    # --------------------------------------------------------------- WhatsApp pilot workers
    @r.get("/workers", response_class=HTMLResponse)
    def workers_page(request: Request, msg: str | None = None, error: str | None = None):
        require(request)
        with engine.connect() as conn:
            sites = [dict(s) for s in conn.execute(sa.select(db.site).order_by(db.site.c.alias)).mappings().all()]
            workers = worker_pilot.list_workers(conn, active_only=True)
            recent = conn.execute(
                sa.select(
                    db.worker_dispatch.c.id, db.worker_dispatch.c.plan_id, db.worker_dispatch.c.status,
                    db.worker_dispatch.c.channel, db.worker_dispatch.c.created_ts,
                    db.pilot_worker.c.worker_code, db.site.c.alias, db.plan.c.for_date,
                )
                .join(db.pilot_worker, db.pilot_worker.c.id == db.worker_dispatch.c.worker_id)
                .join(db.plan, db.plan.c.id == db.worker_dispatch.c.plan_id)
                .join(db.site, db.site.c.site_id == db.plan.c.site_id)
                .order_by(db.worker_dispatch.c.id.desc()).limit(25)
            ).mappings().all()
        return page("workers.html", request, sites=sites, workers=workers, recent=[dict(x) for x in recent],
                    station_roles=relief.STATION_ROLES, has_key=bool(settings.contact_key),
                    msg=msg, error=error)

    @r.post("/workers")
    def add_pilot_worker(request: Request, csrf: str = Form(...), site_id: str = Form(...),
                         worker_code: str = Form(...), display_name: str = Form(""),
                         phone: str = Form(...), shift_start: str = Form("09:00"),
                         shift_end: str = Form("18:00"), station_role: str = Form("general"),
                         rotation_group: str = Form("A"), language: str = Form("en"),
                         consent: str = Form("")):
        me = require(request, csrf)
        if consent != "1":
            return _to("/admin/workers?error=" + quote("Confirm worker consent before enrolling in the WhatsApp pilot."))
        try:
            with engine.begin() as conn:
                if not conn.execute(sa.select(db.site.c.site_id).where(db.site.c.site_id == site_id)).first():
                    raise ValueError("Selected site does not exist.")
                worker_pilot.add_worker(
                    conn, settings, site_id, worker_code, phone, now(),
                    display_name=display_name, station_role=station_role,
                    rotation_group=rotation_group, shift_start=shift_start,
                    shift_end=shift_end, language=language,
                )
                accounts.record(conn, me, "Enrolled a pilot worker for WhatsApp updates", now(), note=f"{site_id} / {worker_code}")
        except ValueError as e:
            return _to("/admin/workers?error=" + quote(str(e)))
        return _to("/admin/workers?msg=" + quote(f"Worker {worker_code} enrolled. They will receive detailed shift plans when a supervisor accepts a shift."))

    @r.post("/workers/{worker_id}/remove")
    def remove_pilot_worker(request: Request, worker_id: int, csrf: str = Form(...)):
        me = require(request, csrf)
        with engine.begin() as conn:
            w = conn.execute(sa.select(db.pilot_worker.c.worker_code).where(db.pilot_worker.c.id == worker_id)).scalar()
            if w is None:
                raise HTTPException(404)
            worker_pilot.deactivate_worker(conn, worker_id)
            accounts.record(conn, me, "Removed pilot worker & wiped number", now(), note=w)
        return _to("/admin/workers?msg=" + quote(f"Worker {w} removed and phone number wiped."))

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
