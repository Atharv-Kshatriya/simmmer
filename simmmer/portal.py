"""Self-service supervisor portal (``/portal``).

Provides:
* Workplace email login & create-new-account portal (capturing supervisor name, site type,
  workplace name, city, and email).
* Sign in with Google (real OAuth 2.0 when ``GOOGLE_CLIENT_ID`` / ``GOOGLE_CLIENT_SECRET`` are set;
  clearly labeled Demo Google Sign-In otherwise).
* Automatic shared demo logger seeding so every signed-up account sees realistic logger data,
  14-day history, and 5-day future predictions immediately for demo testing.
* Unified Supervisor Dashboard: tomorrow's plan (24 h advance lock-in), 5-day future predictions,
  add/manage workers with individual regular shifts, accept/deny with model-suggested alternatives,
  per-worker WhatsApp pilot dispatch, and site-specific safety guidelines.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import math
import re
import secrets
from urllib.parse import quote, urlencode

import pandas as pd
import sqlalchemy as sa
from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from . import accounts, db, demo_seed, messaging, plan as plan_mod, relief, web, worker_pilot
from .config import Settings
from .plan import load_thresholds

COOKIE = "simmmer_portal"
SESSION_HOURS = 24
MIN_PASSWORD = 6

_env = web.environment("portal")
_env.globals["static"] = "/static"


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _csrf_token(secret: str, cookie: str) -> str:
    return hmac.new(secret.encode("utf-8"), f"portal-csrf:{cookie}".encode("utf-8"), hashlib.sha256).hexdigest()[:32]


def _to(path: str) -> RedirectResponse:
    return RedirectResponse(path, status_code=303)


def _slug_site_id(site_type: str, email: str) -> str:
    prefix = (site_type[:3] or "SIT").upper()
    digest = hashlib.sha256(email.encode("utf-8")).hexdigest()[:6].upper()
    return f"SUP-{prefix}-{digest}"


def _clean_email(raw: str) -> str:
    email = (raw or "").strip().lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) or len(email) > 120:
        raise ValueError("Enter a valid workplace email address.")
    return email


def _logger_spark_svg(conn, site_id: str, tz: str, th: dict) -> dict | None:
    """Compact 48-hour WBGT + Tg + Ta SVG for the supervisor dashboard."""
    rows = conn.execute(
        sa.select(db.reading_hourly.c.hour_ts, db.reading_hourly.c.wbgt,
                  db.reading_hourly.c.tg, db.reading_hourly.c.ta, db.reading_hourly.c.rh)
        .where(db.reading_hourly.c.site_id == site_id)
        .order_by(db.reading_hourly.c.hour_ts.desc())
        .limit(48)
    ).all()
    if len(rows) < 4:
        return None
    df = pd.DataFrame(rows, columns=["hour_ts", "wbgt", "tg", "ta", "rh"])
    df.index = db.utc_index(df.pop("hour_ts")).tz_convert(tz)
    df = df.sort_index()
    w, h, left, right, top, bottom = 780, 210, 48, 18, 14, 30
    plot_w, plot_h = w - left - right, h - top - bottom
    vals = pd.concat([df["wbgt"].dropna(), df["tg"].dropna(), df["ta"].dropna()])
    lo = math.floor(min(float(vals.min()), th["caution"]) - 1.5)
    hi = math.ceil(max(float(vals.max()), th["high"]) + 1.5)
    span = max(3600.0, (df.index[-1] - df.index[0]).total_seconds())
    xs = [round(left + plot_w * (ts - df.index[0]).total_seconds() / span, 1) for ts in df.index]

    def y(v: float) -> float:
        return round(top + plot_h * (hi - v) / max(0.5, hi - lo), 1)

    def poly(col: str) -> str:
        return " ".join(f"{x},{y(float(v))}" for x, v in zip(xs, df[col]) if pd.notna(v))

    step = max(2, math.ceil((hi - lo) / 4))
    every = max(1, math.ceil(len(df) / 6))
    latest = df.iloc[-1]
    return {
        "w": w, "h": h, "left": left,
        "wbgt": poly("wbgt"), "tg": poly("tg"), "ta": poly("ta"),
        "grid": [(y(v), v) for v in range(lo, hi + 1, step)],
        "ticks": [(x, ts.strftime("%d %b %H:%M")) for x, ts in list(zip(xs, df.index))[::every]],
        "caution_y": y(th["caution"]), "high_y": y(th["high"]),
        "latest_wbgt": float(latest["wbgt"]),
        "latest_ta": float(latest["ta"]),
        "latest_tg": float(latest["tg"]),
        "latest_rh": float(latest["rh"]),
        "latest_ts": df.index[-1].strftime("%d %b, %H:%M"),
    }


def make_router(engine, settings: Settings, clock) -> APIRouter:
    r = APIRouter(prefix="/portal", include_in_schema=False)
    csrf_secret = settings.admin_token or settings.contact_key or secrets.token_hex(32)
    google_oauth_configured = bool(settings.google_client_id and settings.google_client_secret)

    def now() -> dt.datetime:
        return db.to_utc_naive(clock())

    def local_now() -> pd.Timestamp:
        return pd.Timestamp(now()).tz_localize("UTC").tz_convert(settings.tz)

    def local_today() -> dt.date:
        return local_now().date()

    def session_user(request: Request) -> dict | None:
        tok = request.cookies.get(COOKIE, "")
        if not tok:
            return None
        with engine.connect() as conn:
            row = conn.execute(
                sa.select(db.supervisor_account)
                .join(db.supervisor_session, db.supervisor_session.c.supervisor_id == db.supervisor_account.c.id)
                .where(db.supervisor_session.c.token_hash == _hash(tok))
                .where(db.supervisor_session.c.expires_ts > now())
                .where(db.supervisor_account.c.active.is_(True))
            ).mappings().first()
        return dict(row) if row else None

    def csrf_for(request: Request) -> str:
        tok = request.cookies.get(COOKIE, "") or "anon"
        return _csrf_token(csrf_secret, tok)

    def require(request: Request, csrf: str | None = None) -> dict:
        sup = session_user(request)
        if sup is None:
            raise HTTPException(303, headers={"Location": "/portal/login"})
        if csrf is not None and not hmac.compare_digest(csrf.encode(), csrf_for(request).encode()):
            raise HTTPException(403, "Session expired. Reload the page and try again.")
        return sup

    def start_session(conn, sup_id: int) -> str:
        tok = secrets.token_urlsafe(32)
        t = now()
        conn.execute(sa.delete(db.supervisor_session).where(db.supervisor_session.c.expires_ts < t))
        conn.execute(sa.insert(db.supervisor_session).values(
            token_hash=_hash(tok), supervisor_id=sup_id, created_ts=t,
            expires_ts=t + dt.timedelta(hours=SESSION_HOURS),
        ))
        conn.execute(sa.update(db.supervisor_account).where(db.supervisor_account.c.id == sup_id)
                     .values(last_login_ts=t))
        return tok

    def with_cookie(resp: RedirectResponse, request: Request, tok: str) -> RedirectResponse:
        resp.set_cookie(
            COOKIE, tok, max_age=SESSION_HOURS * 3600, httponly=True,
            samesite="lax", secure=request.url.scheme == "https", path="/portal",
        )
        return resp

    def page(template: str, request: Request, /, **ctx) -> HTMLResponse:
        sup = session_user(request)
        html = _env.get_template(template).render(
            sup=sup, csrf=csrf_for(request), tz=settings.tz,
            site_types=relief.SITE_TYPES,
            station_roles=relief.STATION_ROLES,
            google_oauth=google_oauth_configured,
            **ctx,
        )
        return HTMLResponse(html, headers={**web.HEADERS, "Cache-Control": "no-store",
                                           "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer"})

    def create_or_provision_supervisor(
        conn, *, email: str, supervisor_name: str, site_type: str, workplace_name: str,
        city: str, shift_start: str, shift_end: str, auth_provider: str,
        password_hash: str | None = None,
    ) -> int:
        stype = site_type if site_type in relief.SITE_TYPES else "kitchen"
        wname = " ".join((workplace_name or "").split())[:60] or f"{relief.SITE_TYPES[stype]}"
        sname = " ".join((supervisor_name or "").split())[:50] or "Supervisor"
        cty = " ".join((city or "").split())[:40] or "Ahmedabad"
        ss = shift_start if re.fullmatch(r"\d{2}:\d{2}", (shift_start or "").strip()) else "09:00"
        se = shift_end if re.fullmatch(r"\d{2}:\d{2}", (shift_end or "").strip()) else "18:00"
        site_id = _slug_site_id(stype, email)
        if not conn.execute(sa.select(db.site.c.site_id).where(db.site.c.site_id == site_id)).first():
            conn.execute(sa.insert(db.site).values(
                site_id=site_id, alias=wname, city=cty, site_type=stype,
                indoor=(stype != "construction"), lat=23.0225, lon=72.5714,
                language="en", shift_start=ss, shift_end=se, off_days="",
                threshold_profile="screening_v0",
            ))
        # Seed identical simulated demo logger stream + 5-day future plans for this supervisor's site.
        demo_seed.seed_site_demo_data(conn, site_id, tz=settings.tz, now=now())
        sup_id = conn.execute(sa.insert(db.supervisor_account).values(
            email=email, supervisor_name=sname, site_id=site_id, site_type=stype,
            workplace_name=wname, city=cty, auth_provider=auth_provider,
            password_hash=password_hash, active=True, created_ts=now(), last_login_ts=now(),
        )).inserted_primary_key[0]
        return int(sup_id)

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

    def _load_plan(conn, sup: dict, plan_id: int) -> dict:
        row = conn.execute(
            sa.select(db.plan, db.site.c.alias, db.site.c.site_type, db.site.c.shift_start,
                      db.site.c.shift_end, db.site.c.threshold_profile)
            .join(db.site, db.site.c.site_id == db.plan.c.site_id)
            .where(db.plan.c.id == plan_id)
            .where(db.plan.c.site_id == sup["site_id"])
        ).mappings().first()
        if row is None:
            raise HTTPException(404)
        return dict(row)

    # --------------------------------------------------------------- auth
    @r.get("/login", response_class=HTMLResponse)
    def login_form(request: Request, error: str | None = None, email: str = ""):
        if session_user(request):
            return _to("/portal/")
        return page("login.html", request, error=error, email=email)

    @r.post("/login")
    def login_submit(request: Request, email: str = Form(""), password: str = Form("")):
        try:
            clean = _clean_email(email)
        except ValueError as e:
            return page("login.html", request, error=str(e), email=email[:120])
        with engine.connect() as conn:
            row = conn.execute(
                sa.select(db.supervisor_account).where(db.supervisor_account.c.email == clean)
            ).mappings().first()
        if not row or not row["active"]:
            return page("login.html", request, error="No account found with that workplace email.", email=clean)
        if not row["password_hash"]:
            return page("login.html", request,
                        error="This account uses Google Sign-In. Click Continue with Google below.", email=clean)
        if not accounts.verify_password(password, row["password_hash"]):
            return page("login.html", request, error="Wrong email or password.", email=clean)
        with engine.begin() as conn:
            # Ensure fresh future demo plans exist on return visits.
            demo_seed.seed_site_demo_data(conn, row["site_id"], tz=settings.tz, now=now(), include_raw=False)
            tok = start_session(conn, row["id"])
        return with_cookie(_to("/portal/"), request, tok)

    @r.get("/signup", response_class=HTMLResponse)
    def signup_form(request: Request, error: str | None = None):
        if session_user(request):
            return _to("/portal/")
        return page("signup.html", request, error=error, form={})

    @r.post("/signup")
    def signup_submit(
        request: Request,
        supervisor_name: str = Form(""),
        email: str = Form(""),
        password: str = Form(""),
        site_type: str = Form("kitchen"),
        workplace_name: str = Form(""),
        city: str = Form("Ahmedabad"),
        shift_start: str = Form("09:00"),
        shift_end: str = Form("18:00"),
    ):
        form = {
            "supervisor_name": supervisor_name[:50], "email": email[:120],
            "site_type": site_type, "workplace_name": workplace_name[:60],
            "city": city[:40], "shift_start": shift_start, "shift_end": shift_end,
        }
        try:
            clean = _clean_email(email)
            if len(supervisor_name.strip()) < 2:
                raise ValueError("Please enter the supervisor name.")
            if len(password) < MIN_PASSWORD:
                raise ValueError(f"Use a password of at least {MIN_PASSWORD} characters.")
            with engine.begin() as conn:
                if conn.execute(sa.select(db.supervisor_account.c.id)
                                .where(db.supervisor_account.c.email == clean)).first():
                    raise ValueError("An account with this email already exists. Please sign in.")
                sup_id = create_or_provision_supervisor(
                    conn, email=clean, supervisor_name=supervisor_name, site_type=site_type,
                    workplace_name=workplace_name, city=city, shift_start=shift_start,
                    shift_end=shift_end, auth_provider="email",
                    password_hash=accounts.hash_password(password),
                )
                tok = start_session(conn, sup_id)
        except ValueError as e:
            return page("signup.html", request, error=str(e), form=form)
        return with_cookie(_to("/portal/?msg=" + quote("Account created! Simulated demo logger data & 5-day plans are ready.")), request, tok)

    @r.get("/google", response_class=HTMLResponse)
    def google_start(request: Request):
        if session_user(request):
            return _to("/portal/")
        if google_oauth_configured:
            state = secrets.token_urlsafe(16)
            callback_url = str(request.url_for("google_callback"))
            params = urlencode({
                "client_id": settings.google_client_id,
                "redirect_uri": callback_url,
                "response_type": "code",
                "scope": "openid email profile",
                "state": state,
                "prompt": "select_account",
            })
            return RedirectResponse(f"https://accounts.google.com/o/oauth2/v2/auth?{params}", status_code=302)
        return page("google_demo.html", request, error=None)

    @r.get("/google/callback", name="google_callback")
    def google_callback(request: Request, code: str = "", error: str = ""):
        if error or not code or not google_oauth_configured:
            return _to("/portal/login?error=" + quote("Google sign-in was cancelled or unavailable."))
        import requests as req
        callback_url = str(request.url_for("google_callback"))
        try:
            tok_r = req.post("https://oauth2.googleapis.com/token", data={
                "code": code, "client_id": settings.google_client_id,
                "client_secret": settings.google_client_secret,
                "redirect_uri": callback_url, "grant_type": "authorization_code",
            }, timeout=15)
            tok_r.raise_for_status()
            access_token = tok_r.json().get("access_token")
            ui_r = req.get("https://openidconnect.googleapis.com/v1/userinfo",
                           headers={"Authorization": f"Bearer {access_token}"}, timeout=15)
            ui_r.raise_for_status()
            info = ui_r.json()
            email = _clean_email(info.get("email", ""))
            name = info.get("name") or email.split("@")[0]
        except Exception:
            return _to("/portal/login?error=" + quote("Could not verify Google sign-in. Try workplace email."))
        with engine.begin() as conn:
            row = conn.execute(sa.select(db.supervisor_account)
                               .where(db.supervisor_account.c.email == email)).mappings().first()
            if row:
                sup_id = row["id"]
                demo_seed.seed_site_demo_data(conn, row["site_id"], tz=settings.tz, now=now(), include_raw=False)
            else:
                sup_id = create_or_provision_supervisor(
                    conn, email=email, supervisor_name=name, site_type="kitchen",
                    workplace_name=f"{name}'s Workplace", city="Ahmedabad",
                    shift_start="09:00", shift_end="18:00", auth_provider="google",
                )
            tok = start_session(conn, sup_id)
        return with_cookie(_to("/portal/"), request, tok)

    @r.post("/google/demo")
    def google_demo_submit(
        request: Request,
        email: str = Form("supervisor.demo@gmail.com"),
        supervisor_name: str = Form("Demo Supervisor"),
        site_type: str = Form("kitchen"),
        workplace_name: str = Form("Sunrise Kitchen"),
        city: str = Form("Ahmedabad"),
    ):
        try:
            clean = _clean_email(email)
        except ValueError as e:
            return page("google_demo.html", request, error=str(e))
        with engine.begin() as conn:
            row = conn.execute(sa.select(db.supervisor_account)
                               .where(db.supervisor_account.c.email == clean)).mappings().first()
            if row:
                sup_id = row["id"]
                demo_seed.seed_site_demo_data(conn, row["site_id"], tz=settings.tz, now=now(), include_raw=False)
            else:
                sup_id = create_or_provision_supervisor(
                    conn, email=clean, supervisor_name=supervisor_name, site_type=site_type,
                    workplace_name=workplace_name, city=city,
                    shift_start="09:00", shift_end="18:00", auth_provider="google",
                )
            tok = start_session(conn, sup_id)
        return with_cookie(_to("/portal/?msg=" + quote("Signed in with Google (demo mode). Shared simulated logger data loaded.")), request, tok)

    @r.post("/logout")
    def logout(request: Request, csrf: str = Form(...)):
        require(request, csrf)
        tok = request.cookies.get(COOKIE, "")
        with engine.begin() as conn:
            conn.execute(sa.delete(db.supervisor_session).where(db.supervisor_session.c.token_hash == _hash(tok)))
        resp = _to("/portal/login")
        resp.delete_cookie(COOKIE, path="/portal")
        return resp

    # --------------------------------------------------------------- main supervisor dashboard
    @r.get("/", response_class=HTMLResponse)
    def dashboard(request: Request, msg: str | None = None, error: str | None = None):
        sup = require(request)
        today = local_today()
        tomorrow = today + dt.timedelta(days=1)
        with engine.begin() as conn:
            # Make sure tomorrow + next 4 future days always have predicted plans ready.
            demo_seed.seed_site_demo_data(conn, sup["site_id"], tz=settings.tz, now=now(), include_raw=False)
            site = dict(conn.execute(sa.select(db.site).where(db.site.c.site_id == sup["site_id"])).mappings().one())
            upcoming = [dict(x) for x in conn.execute(
                sa.select(db.plan).where(db.plan.c.site_id == sup["site_id"])
                .where(db.plan.c.for_date >= tomorrow)
                .order_by(db.plan.c.for_date.asc()).limit(6)
            ).mappings().all()]
            workers = worker_pilot.list_workers(conn, site_id=sup["site_id"], active_only=True)
            tomorrow_plan = next((p for p in upcoming if p["for_date"] == tomorrow), upcoming[0] if upcoming else None)
            dispatches = worker_pilot.list_dispatches(conn, settings, tomorrow_plan["id"]) if tomorrow_plan else []
            th = load_thresholds(site["threshold_profile"] or "screening_v0")
            logger_snap = _logger_spark_svg(conn, sup["site_id"], settings.tz, th)

        # 24-hour advance lock-in message for tomorrow's shift.
        shift_start = (tomorrow_plan and (tomorrow_plan.get("detail") or {}).get("shift_start")) or site["shift_start"]
        lock_in_label = f"Fix today before {shift_start} (24 h before tomorrow’s shift starts)"
        relief_guide = relief.get_relief_guide(
            sup["site_type"],
            (tomorrow_plan["level_max"] if tomorrow_plan else "caution") or "caution",
            deadline_locked=True,
        )
        return page(
            "dashboard.html", request, site=site, tomorrow=tomorrow, tomorrow_plan=tomorrow_plan,
            upcoming=upcoming, workers=workers, dispatches=dispatches,
            logger_snap=logger_snap, relief_guide=relief_guide,
            lock_in_label=lock_in_label, deny_reasons=plan_mod.DENY_REASONS,
            msg=msg, error=error,
        )

    # --------------------------------------------------------------- plan detail & supervisor actions
    @r.get("/plans/{plan_id}", response_class=HTMLResponse)
    def plan_detail(request: Request, plan_id: int, msg: str | None = None,
                    suggest: str | None = None, reason: str | None = None):
        sup = require(request)
        with engine.connect() as conn:
            p = _load_plan(conn, sup, plan_id)
            reps = [dict(x) for x in conn.execute(sa.select(db.reply).where(db.reply.c.plan_id == plan_id)).mappings().all()]
            workers = worker_pilot.list_workers(conn, site_id=sup["site_id"], active_only=True)
            dispatches = worker_pilot.list_dispatches(conn, settings, plan_id)
            fc_day = _plan_fc_day(conn, p)
        detail = p["detail"] or {}
        hourly = [(pd.Timestamp(ts), lvl, v) for ts, lvl, v in detail.get("hourly", [])]
        th = load_thresholds(p.get("threshold_profile") or "screening_v0")
        last_pre_no = any(rp["phase"] == "pre" and rp["value"] == "not_possible" for rp in reps)
        deny_reason = reason or ("deadline" if last_pre_no else "")
        show_suggestions = bool(suggest) or last_pre_no
        alternatives = plan_mod.suggest_alternatives(
            hourly, p["shift_start"], p["shift_end"], th, p["site_type"],
            deny_reason=deny_reason or None, alias=p["alias"],
            for_date=pd.Timestamp(p["for_date"]), lang=p["language"] or "en", fc_day=fc_day,
        )
        sup_choice = detail.get("supervisor_choice") or {}
        relief_guide = relief.get_relief_guide(p["site_type"], p["level_max"] or "normal",
                                               deadline_locked=(sup_choice.get("mode") == "deadline_locked"))
        is_tomorrow = p["for_date"] == (local_today() + dt.timedelta(days=1))
        return page(
            "plan.html", request, p=p, hourly=hourly, replies=reps,
            workers=workers, dispatches=dispatches, alternatives=alternatives,
            show_suggestions=show_suggestions, deny_reason=deny_reason,
            deny_reasons=plan_mod.DENY_REASONS, modes=plan_mod.SUPERVISOR_MODES,
            break_styles=plan_mod.BREAK_STYLES, heavy_prefs=plan_mod.HEAVY_PREFS,
            shift_offsets=plan_mod.SHIFT_OFFSETS, sup_choice=sup_choice,
            schedule_slots=detail.get("schedule_slots") or [],
            relief_guide=relief_guide, is_tomorrow=is_tomorrow, msg=msg,
        )

    @r.post("/plans/{plan_id}/accept")
    def accept_plan(request: Request, plan_id: int, csrf: str = Form(...), back: str = Form("plan")):
        sup = require(request, csrf)
        with engine.begin() as conn:
            p = _load_plan(conn, sup, plan_id)
            t = now()
            conn.execute(sa.update(db.plan).where(db.plan.c.id == plan_id)
                         .values(status="approved", approved_by=sup["supervisor_name"], approved_ts=t))
            messaging.record_reply(conn, plan_id, "pre", "ok", t,
                                   reason="Accepted by supervisor (portal)", source="supervisor")
            dispatch = worker_pilot.dispatch_plan_to_workers(conn, settings, plan_id, t, force=True)
        if dispatch.get("no_workers"):
            text = "Shift plan accepted! Add workers below to generate individual WhatsApp shift plans."
        else:
            text = f"Shift plan finalized! {dispatch.get('count', 0)} individualized worker plan(s) ready to send on WhatsApp."
        target = "/portal/" if back == "dash" else f"/portal/plans/{plan_id}"
        return _to(f"{target}?msg={quote(text)}")

    @r.post("/plans/{plan_id}/deny")
    def deny_plan(request: Request, plan_id: int, csrf: str = Form(...),
                  deny_reason: str = Form("deadline"), note: str = Form("")):
        sup = require(request, csrf)
        rkey = deny_reason if deny_reason in plan_mod.DENY_REASONS else "other"
        full = plan_mod.DENY_REASONS[rkey] + (f": {note.strip()}" if note.strip() else "")
        with engine.begin() as conn:
            _load_plan(conn, sup, plan_id)
            t = now()
            conn.execute(sa.update(db.plan).where(db.plan.c.id == plan_id)
                         .values(status="pending_review", review_note=full[:500]))
            messaging.record_reply(conn, plan_id, "pre", "not_possible", t, reason=full, source="supervisor")
        return _to(f"/portal/plans/{plan_id}?suggest=1&reason={quote(rkey)}&msg={quote('Plan denied — pick one of our 3 new suggested plans below.')}#alternatives")

    @r.post("/plans/{plan_id}/apply-choice")
    def apply_choice(request: Request, plan_id: int, csrf: str = Form(...),
                     mode: str = Form("balanced"), shift_offset_h: int = Form(0),
                     heavy_pref: str = Form("before_peak"), break_style: str = Form("hourly_10"),
                     rotation_groups: int = Form(2), accept_now: str = Form("")):
        sup = require(request, csrf)
        with engine.begin() as conn:
            p = _load_plan(conn, sup, plan_id)
            detail = p["detail"] or {}
            hourly = [(pd.Timestamp(ts), lvl, v) for ts, lvl, v in detail.get("hourly", [])]
            th = load_thresholds(p.get("threshold_profile") or "screening_v0")
            fc_day = _plan_fc_day(conn, p)
            custom = plan_mod.build_custom_plan(
                hourly, p["shift_start"], p["shift_end"], th, p["site_type"],
                {"mode": mode, "shift_offset_h": shift_offset_h, "heavy_pref": heavy_pref,
                 "break_style": break_style, "rotation_groups": rotation_groups},
                alias=p["alias"], for_date=pd.Timestamp(p["for_date"]),
                lang=p["language"] or "en", fc_day=fc_day,
            )
            t = now()
            new_status = "approved" if accept_now == "1" else "pending_review"
            conn.execute(sa.update(db.plan).where(db.plan.c.id == plan_id).values(
                level_max=custom["level_max"], hot_window=custom["hot_window"],
                lines=custom["lines"], detail=custom["detail"],
                message_text=custom["message_text"], edited=True, status=new_status,
                approved_by=sup["supervisor_name"] if accept_now == "1" else p["approved_by"],
                approved_ts=t if accept_now == "1" else p["approved_ts"],
            ))
            if accept_now == "1":
                messaging.record_reply(conn, plan_id, "pre", "ok", t,
                                       reason=f"Accepted custom plan: {custom['title']}", source="supervisor")
                dispatch = worker_pilot.dispatch_plan_to_workers(conn, settings, plan_id, t, force=True)
                msg = f"Applied & accepted '{custom['title']}'! {dispatch.get('count', 0)} worker shift plan(s) ready on WhatsApp."
            else:
                msg = f"Updated with '{custom['title']}' ({custom['shift_start']}–{custom['shift_end']}). Accept to send to workers."
        return _to(f"/portal/plans/{plan_id}?msg={quote(msg)}")

    @r.post("/plans/{plan_id}/dispatches/{dispatch_id}/sent")
    def dispatch_sent(request: Request, plan_id: int, dispatch_id: int, csrf: str = Form(...), back: str = Form("plan")):
        sup = require(request, csrf)
        with engine.begin() as conn:
            _load_plan(conn, sup, plan_id)
            worker_pilot.mark_dispatch_sent(conn, dispatch_id, now())
        target = "/portal/" if back == "dash" else f"/portal/plans/{plan_id}"
        return _to(f"{target}?msg={quote('Worker WhatsApp message marked as sent.')}")

    @r.post("/plans/{plan_id}/dispatches/mark-all-sent")
    def dispatch_all_sent(request: Request, plan_id: int, csrf: str = Form(...), back: str = Form("plan")):
        sup = require(request, csrf)
        with engine.begin() as conn:
            _load_plan(conn, sup, plan_id)
            n = worker_pilot.mark_all_dispatches_sent(conn, plan_id, now())
        target = "/portal/" if back == "dash" else f"/portal/plans/{plan_id}"
        return _to(f"{target}?msg={quote(f'Marked {n} worker WhatsApp message(s) as sent.')}")

    # --------------------------------------------------------------- workers (with regular shift!)
    @r.get("/workers", response_class=HTMLResponse)
    def workers_page(request: Request, msg: str | None = None, error: str | None = None):
        sup = require(request)
        with engine.connect() as conn:
            workers = worker_pilot.list_workers(conn, site_id=sup["site_id"], active_only=True)
        return page("workers.html", request, workers=workers, msg=msg, error=error)

    @r.post("/workers")
    def add_worker(
        request: Request,
        csrf: str = Form(...),
        worker_code: str = Form(""),
        display_name: str = Form(""),
        phone: str = Form(""),
        shift_start: str = Form("09:00"),
        shift_end: str = Form("18:00"),
        station_role: str = Form("general"),
        rotation_group: str = Form("A"),
        language: str = Form("en"),
        consent: str = Form(""),
        back: str = Form("workers"),
    ):
        sup = require(request, csrf)
        dest = "/portal/" if back == "dash" else "/portal/workers"
        if consent != "1":
            return _to(f"{dest}?error={quote('Please confirm the worker agreed to receive WhatsApp shift plans.')}")
        code = worker_code.strip() or f"W-{secrets.randbelow(90) + 10}"
        try:
            with engine.begin() as conn:
                worker_pilot.add_worker(
                    conn, settings, sup["site_id"], code, phone, now(),
                    display_name=display_name, station_role=station_role,
                    rotation_group=rotation_group, shift_start=shift_start,
                    shift_end=shift_end, language=language,
                )
        except ValueError as e:
            return _to(f"{dest}?error={quote(str(e))}")
        return _to(f"{dest}?msg={quote(f'Added worker {display_name or code} (shift {shift_start}–{shift_end}).')}")

    @r.post("/workers/{worker_id}/remove")
    def remove_worker(request: Request, worker_id: int, csrf: str = Form(...)):
        sup = require(request, csrf)
        with engine.begin() as conn:
            w = conn.execute(
                sa.select(db.pilot_worker.c.worker_code)
                .where(db.pilot_worker.c.id == worker_id)
                .where(db.pilot_worker.c.site_id == sup["site_id"])
            ).scalar()
            if w is None:
                raise HTTPException(404)
            worker_pilot.deactivate_worker(conn, worker_id)
        return _to("/portal/workers?msg=" + quote(f"Worker {w} removed and phone number wiped."))

    # --------------------------------------------------------------- safety guidelines
    @r.get("/safety", response_class=HTMLResponse)
    def safety_page(request: Request, site_type: str | None = None, level: str = "high", deadline: str = "1"):
        sup = require(request)
        chosen = site_type if site_type in relief.SITE_TYPES else sup["site_type"]
        dl = deadline in ("1", "true", "yes", "on")
        guide = relief.get_relief_guide(chosen, level, deadline_locked=dl)
        return page("safety.html", request, guide=guide, chosen_type=chosen,
                    chosen_level=guide["level"], level_labels=relief.LEVEL_LABELS, deadline_locked=dl)

    return r
