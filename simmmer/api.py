"""HTTP API.

* ``POST /v1/readings``: loggers POST batches of CSV rows exactly as written to their SD card.
  Row format (firmware v1):  device_id,seq,ts_utc,ta_c,rh_pct,tg_c,vbat_v,fw
* ``GET|POST /v1/whatsapp/webhook``: WhatsApp Cloud API replies and delivery statuses.
* ``/``: the public landing page; ``/static``: styles, scripts and pictures, for every page.
* ``/admin``: the team's review screen (see ``admin.py``).
* ``/scoreboard``: the public scoreboard, only with ``SIMMMER_SINGLE_PROCESS=1``. With Docker
  Compose, Caddy serves it from its own host instead.
"""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import hmac
import io
import json
import time
from collections import defaultdict, deque
from pathlib import Path

import sqlalchemy as sa
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.exception_handlers import http_exception_handler, request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy.engine import Engine
from starlette.exceptions import HTTPException as AnyHTTPException
from typing import Callable

from . import db, scoreboard, web
from .config import get_settings

MAX_ROWS_PER_BATCH = 2000
FUTURE_TOLERANCE = dt.timedelta(minutes=5)
EARLIEST_VALID = dt.datetime(2026, 1, 1)   # anything older = RTC never synced


class Batch(BaseModel):
    device_id: str = Field(min_length=1, max_length=64)
    rows: list[str] = Field(max_length=MAX_ROWS_PER_BATCH)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _num(x: str):
    try:
        v = float(x)
    except ValueError:
        return None
    return None if v != v else v  # NaN → None


def parse_rows(device_id: str, rows: list[str], now: dt.datetime) -> tuple[list[dict], int]:
    """Parse CSV rows → db dicts. Returns (records, rejected_count)."""
    out, rejected = [], 0
    for rec in csv.reader(io.StringIO("\n".join(rows))):
        try:
            if len(rec) != 8 or rec[0] != device_id:
                raise ValueError("bad row shape or device")
            dev, seq, ts, ta, rh, tg, vbat, fw = rec
            t = db.to_utc_naive(dt.datetime.fromisoformat(ts.replace("Z", "+00:00")))
            if t > now + FUTURE_TOLERANCE or t < EARLIEST_VALID:
                raise ValueError("timestamp out of range")
            out.append({"device_id": dev, "ts_utc": t, "seq": int(seq), "ta": _num(ta),
                        "rh": _num(rh), "tg": _num(tg), "vbat": _num(vbat), "fw": fw,
                        "received_at": now})
        except (ValueError, TypeError):
            rejected += 1
    return out, rejected


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def create_app(engine: Engine | None = None,
               clock: Callable[[], dt.datetime] = _utcnow, settings=None) -> FastAPI:
    """``clock`` and ``settings`` are injectable so tests and the offline demo can run at
    simulated time with their own configuration."""
    settings = settings or get_settings()
    if engine is None:
        engine = db.make_engine(settings.database_url)
        db.init_db(engine)

    app = FastAPI(title="Simmmer", version="0.2.0", docs_url=None, redoc_url=None)
    app.state.engine = engine
    recent: dict[str, deque] = defaultdict(deque)

    def rate_ok(device_id: str) -> bool:
        q, t = recent[device_id], time.monotonic()
        while q and q[0] < t - 60:
            q.popleft()
        if len(q) >= settings.ingest_max_per_minute:
            return False
        q.append(t)
        return True

    def get_engine() -> Engine:
        return app.state.engine

    problem_page = web.environment().get_template("error.html")

    def problem(request: Request, code: int) -> HTMLResponse | None:
        """People in a browser get a page that says what to do; loggers and tools keep getting JSON."""
        path = request.url.path
        if code < 400 or path.startswith("/v1/") or "text/html" not in request.headers.get("accept", ""):
            return None
        team = path.startswith("/admin/") and bool(settings.admin_token)
        title, text = {
            403: ("This page has expired", "Nothing was saved. Open your plans again and repeat the last step."),
            404: ("We can’t find that page", "The address may be mistyped, or the page may have moved."),
        }.get(code, ("That didn’t work", "Nothing was saved. Go back and try again in a minute."))
        href, action = ("/admin/", "Open your plans") if team else ("/", "Go to the home page")
        return HTMLResponse(problem_page.render(static="/static", title=title, text=text, href=href, action=action),
                            status_code=code, headers={**web.HEADERS, "Cache-Control": "no-store"})

    @app.exception_handler(AnyHTTPException)
    async def on_http_error(request: Request, exc: AnyHTTPException):
        return problem(request, exc.status_code) or await http_exception_handler(request, exc)

    @app.exception_handler(RequestValidationError)
    async def on_bad_input(request: Request, exc: RequestValidationError):
        page = problem(request, 404 if request.method == "GET" else 422)
        return page or await request_validation_exception_handler(request, exc)

    app.state.scheduler = None          # set by `simmmer serve` when it also runs the jobs

    @app.api_route("/healthz", methods=["GET", "HEAD"])     # uptime monitors often use HEAD
    def healthz():
        worker = app.state.scheduler
        if worker is not None and not worker.is_alive():
            raise HTTPException(status_code=503, detail="scheduler stopped")
        return {"ok": True}

    app.mount("/static", web.Static(directory=web.STATIC), name="static")
    landing = web.environment().get_template("landing.html").render(
        static="/static", login=bool(settings.admin_token), scoreboard=settings.single_process)

    @app.api_route("/", methods=["GET", "HEAD"], response_class=HTMLResponse, include_in_schema=False)
    def home():
        return HTMLResponse(landing, headers={**web.HEADERS, "Cache-Control": "public, max-age=300"})

    if settings.single_process:
        @app.get("/scoreboard", response_class=HTMLResponse)
        def public_scoreboard(engine: Engine = Depends(get_engine)):
            path = Path(settings.scoreboard_dir) / "index.html"
            if not path.is_file():              # nightly job writes it; a restart loses it
                with engine.connect() as conn:
                    path = scoreboard.render(conn, settings.scoreboard_dir, tz=settings.tz)
            return HTMLResponse(path.read_text("utf-8"), headers={
                **web.HEADERS, "Cache-Control": "public, max-age=300"})

    @app.post("/v1/readings")
    def ingest(batch: Batch, authorization: str | None = Header(None),
               engine: Engine = Depends(get_engine)):
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="missing bearer token")
        if not rate_ok(batch.device_id):
            raise HTTPException(status_code=429, detail="too many uploads; retry later")
        with engine.begin() as conn:
            stored = conn.execute(
                sa.select(db.device.c.token_hash).where(db.device.c.device_id == batch.device_id)
            ).scalar()
            if stored is None or not hmac.compare_digest(stored, hash_token(authorization[7:])):
                raise HTTPException(status_code=403, detail="unknown device or bad token")
            now = db.to_utc_naive(clock())
            records, rejected = parse_rows(batch.device_id, batch.rows, now)
            accepted = db.insert_ignore(conn, db.reading_raw, records)
        last_ts = max((r["ts_utc"] for r in records), default=None)
        return {"accepted": accepted, "duplicates": len(records) - accepted,
                "rejected": rejected, "last_ts": last_ts.isoformat() + "Z" if last_ts else None}

    @app.get("/v1/devices/{device_id}/status")
    def device_status(device_id: str, authorization: str | None = Header(None),
                      engine: Engine = Depends(get_engine)):
        # Team-only. Disabled unless SIMMMER_ADMIN_TOKEN is set.
        if not settings.admin_token:
            raise HTTPException(status_code=404)
        if authorization != f"Bearer {settings.admin_token}":
            raise HTTPException(status_code=403)
        with engine.connect() as conn:
            row = conn.execute(
                sa.select(db.reading_raw.c.ts_utc, db.reading_raw.c.vbat, db.reading_raw.c.fw)
                .where(db.reading_raw.c.device_id == device_id)
                .order_by(db.reading_raw.c.ts_utc.desc()).limit(1)
            ).first()
        if row is None:
            raise HTTPException(status_code=404, detail="no readings")
        return {"device_id": device_id, "last_seen": row.ts_utc.isoformat() + "Z",
                "vbat": row.vbat, "fw": row.fw}

    # ------------------------------------------------------------------ WhatsApp webhook
    @app.get("/v1/whatsapp/webhook", response_class=PlainTextResponse)
    def wa_verify(request: Request):
        q = request.query_params
        if (settings.whatsapp_verify_token and q.get("hub.mode") == "subscribe"
                and hmac.compare_digest(q.get("hub.verify_token", ""), settings.whatsapp_verify_token)):
            return q.get("hub.challenge", "")
        raise HTTPException(status_code=403)

    @app.post("/v1/whatsapp/webhook")
    async def wa_receive(request: Request):
        from .messaging import handle_webhook, verify_signature
        body = await request.body()
        if not verify_signature(settings.whatsapp_app_secret, body,
                                request.headers.get("x-hub-signature-256")):
            raise HTTPException(status_code=403, detail="bad signature")
        try:
            payload = json.loads(body)
        except ValueError:
            raise HTTPException(status_code=400)
        with app.state.engine.begin() as conn:
            stats = handle_webhook(conn, settings, payload, clock())
        return stats

    # ------------------------------------------------------------------ review screen & supervisor portal
    from .admin import make_router
    from .portal import make_router as make_portal_router
    app.include_router(make_router(engine, settings, clock))
    app.include_router(make_portal_router(engine, settings, clock))
    return app
