"""Device and data health checks (the 09:00 and every-30-minutes checks of the runbook)."""
from __future__ import annotations

import datetime as dt

import pandas as pd
import sqlalchemy as sa
from sqlalchemy.engine import Connection

from . import db
from .alerts import raise_alert

SILENT_HOURS = 3
LOW_BATTERY_V = 3.5
SPARSE_HOURS_PER_DAY = 3
STUCK_GLOBE_DELTA = 0.3     # °C: globe within this of air all shift = shaded or moved


def device_status(conn: Connection, now) -> list[dict]:
    """One row per active deployment: last seen, battery, sparse hours in the last 24 h."""
    now = db.to_utc_naive(now)
    deps = conn.execute(
        sa.select(db.deployment.c.device_id, db.deployment.c.site_id, db.site.c.alias)
        .join(db.site, db.site.c.site_id == db.deployment.c.site_id)
        .where(db.deployment.c.start_ts <= now)
        .where(sa.or_(db.deployment.c.end_ts.is_(None), db.deployment.c.end_ts > now))
    ).all()
    out = []
    for d in deps:
        last = conn.execute(
            sa.select(db.reading_raw.c.ts_utc, db.reading_raw.c.vbat, db.reading_raw.c.fw)
            .where(db.reading_raw.c.device_id == d.device_id)
            .order_by(db.reading_raw.c.ts_utc.desc()).limit(1)).first()
        sparse = conn.execute(
            sa.select(sa.func.count()).select_from(db.reading_hourly)
            .where(db.reading_hourly.c.site_id == d.site_id)
            .where(db.reading_hourly.c.hour_ts > now - dt.timedelta(hours=24))
            .where(db.reading_hourly.c.qc != "ok")).scalar()
        out.append({
            "device_id": d.device_id, "site_id": d.site_id, "alias": d.alias,
            "last_seen": last.ts_utc if last else None,
            "silent_h": round((now - last.ts_utc).total_seconds() / 3600, 1) if last else None,
            "vbat": last.vbat if last else None, "fw": last.fw if last else None,
            "sparse_24h": int(sparse or 0),
        })
    return out


def check(conn: Connection, now, tz: str) -> list[str]:
    """Raise alerts for silent loggers, low batteries, sparse data and a shaded globe."""
    raised = []
    for s in device_status(conn, now):
        dev, site = s["device_id"], s["site_id"]
        if s["last_seen"] is None or s["silent_h"] > SILENT_HOURS:
            what = "never uploaded" if s["last_seen"] is None else f"silent for {s['silent_h']} h"
            if raise_alert(conn, f"silent:{dev}", "silent",
                           f"{dev} at {s['alias']} {what}. Data is still on the SD card; ask the site "
                           "to check power and Wi-Fi.", now, site_id=site, device_id=dev):
                raised.append(f"silent:{dev}")
        if s["vbat"] is not None and s["vbat"] < LOW_BATTERY_V:
            if raise_alert(conn, f"battery:{dev}", "battery",
                           f"{dev} battery at {s['vbat']:.2f} V (below {LOW_BATTERY_V} V): swap or charge.",
                           now, site_id=site, device_id=dev):
                raised.append(f"battery:{dev}")
        if s["sparse_24h"] > SPARSE_HOURS_PER_DAY:
            if raise_alert(conn, f"sparse:{site}", "sparse",
                           f"{s['alias']}: {s['sparse_24h']} hours in the last day had too few valid "
                           "readings (sensor fault or gaps).", now, site_id=site, device_id=dev):
                raised.append(f"sparse:{site}")
        if _globe_stuck(conn, site, now, tz):
            if raise_alert(conn, f"stuck_globe:{site}", "stuck_globe",
                           f"{s['alias']}: globe read within {STUCK_GLOBE_DELTA} °C of air all of "
                           "yesterday's shift. Globe shaded or logger moved? Compare with the placement photo.",
                           now, site_id=site, device_id=dev, dedupe_hours=24):
                raised.append(f"stuck_globe:{site}")
    return raised


def _globe_stuck(conn: Connection, site_id: str, now, tz: str) -> bool:
    s = conn.execute(sa.select(db.site).where(db.site.c.site_id == site_id)).mappings().one()
    if s["site_type"] not in ("kitchen", "bakery", "laundry"):
        return False
    yday = pd.Timestamp(db.to_utc_naive(now)).tz_localize("UTC").tz_convert(tz).normalize() - pd.Timedelta(days=1)
    start = yday + pd.Timedelta(s["shift_start"] + ":00")
    end = yday + pd.Timedelta(s["shift_end"] + ":00")
    rows = conn.execute(
        sa.select(db.reading_hourly.c.ta, db.reading_hourly.c.tg)
        .where(db.reading_hourly.c.site_id == site_id)
        .where(db.reading_hourly.c.hour_ts >= db.to_utc_naive(start))
        .where(db.reading_hourly.c.hour_ts < db.to_utc_naive(end))
        .where(db.reading_hourly.c.qc == "ok")).all()
    if len(rows) < 4:
        return False
    return max(abs(r.tg - r.ta) for r in rows) < STUCK_GLOBE_DELTA
