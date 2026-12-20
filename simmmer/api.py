"""Ingest API: loggers POST batches of CSV rows exactly as written to their SD card.

Row format (firmware v1):  device_id,seq,ts_utc,ta_c,rh_pct,tg_c,vbat_v,fw
"""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import hmac
import io

import sqlalchemy as sa
from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.engine import Engine
from typing import Callable

from . import db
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
               clock: Callable[[], dt.datetime] = _utcnow) -> FastAPI:
    """``clock`` is injectable so tests and the offline demo can run at simulated time."""
    settings = get_settings()
    if engine is None:
        engine = db.make_engine(settings.database_url)
        db.init_db(engine)

    app = FastAPI(title="Simmmer ingest", version="0.1.0")
    app.state.engine = engine

    def get_engine() -> Engine:
        return app.state.engine

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    @app.post("/v1/readings")
    def ingest(batch: Batch, authorization: str | None = Header(None),
               engine: Engine = Depends(get_engine)):
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="missing bearer token")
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

    return app
