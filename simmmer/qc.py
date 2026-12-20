"""Quality control of raw minute readings, hourly aggregation and WBGT per site-hour."""
from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd
import sqlalchemy as sa
from sqlalchemy.engine import Connection

from . import db
from .wbgt import natural_wet_bulb, wbgt, wet_bulb_stull

LIMITS = {"ta": (-5.0, 60.0), "rh": (1.0, 100.0), "tg": (-5.0, 80.0)}
MAX_STEP = 5.0          # more than this change per sample = spike
STUCK_RUN = 30          # this many identical values in a row = stuck sensor
MIN_SAMPLES_PER_HOUR = 45


def qc_minutes(df: pd.DataFrame) -> pd.DataFrame:
    """df: index = UTC timestamps (one per minute), columns ta, rh, tg. Bad values → NaN."""
    out = df.sort_index().copy()
    for col, (lo, hi) in LIMITS.items():
        s = out[col].astype(float)
        bad = (s < lo) | (s > hi)
        bad |= s.diff().abs() > MAX_STEP
        run_id = (s != s.shift()).cumsum()
        bad |= s.groupby(run_id).transform("size") >= STUCK_RUN
        out[col] = s.mask(bad)
    return out


def to_hourly(df: pd.DataFrame) -> pd.DataFrame:
    """Minute data → hourly mean/max. An hour is 'ok' with ≥ 45 valid samples."""
    g = df[["ta", "rh", "tg"]].resample("1h")
    h = g.mean()
    h["tg_max"] = g["tg"].max()
    h["n"] = df[["ta", "rh", "tg"]].notna().all(axis=1).resample("1h").sum().astype(int)
    h["qc"] = np.where(h["n"] >= MIN_SAMPLES_PER_HOUR, "ok", "sparse")
    return h


def add_wbgt(h: pd.DataFrame, indoor: bool, calibration: dict | None) -> pd.DataFrame:
    cal = calibration or {}
    k, c, bias = float(cal.get("k", 0.0)), float(cal.get("c", 0.0)), float(cal.get("bias", 0.0))
    h = h.copy()
    h["tpwb"] = wet_bulb_stull(h["ta"], h["rh"])
    h["tnwb"] = natural_wet_bulb(h["ta"], h["rh"], h["tg"], k, c)
    h["wbgt"] = wbgt(h["ta"], h["rh"], h["tg"], indoor, k, c) - bias
    # hourly max WBGT: use the hottest globe minute with the hour's mean air state
    h["wbgt_max"] = wbgt(h["ta"], h["rh"], h["tg_max"], indoor, k, c) - bias
    return h


def build_hourly(conn: Connection, site_id: str, start, end) -> int:
    """Recompute reading_hourly for one site over [start, end). Returns hours written."""
    start, end = db.to_utc_naive(start), db.to_utc_naive(end)
    s = conn.execute(sa.select(db.site).where(db.site.c.site_id == site_id)).mappings().one()
    deps = conn.execute(
        sa.select(db.deployment, db.device.c.calibration)
        .join(db.device, db.device.c.device_id == db.deployment.c.device_id)
        .where(db.deployment.c.site_id == site_id)
        .where(db.deployment.c.start_ts < end)
        .where(sa.or_(db.deployment.c.end_ts.is_(None), db.deployment.c.end_ts > start))
    ).mappings().all()

    written = 0
    for d in deps:
        lo = max(start, d["start_ts"])
        hi = min(end, d["end_ts"]) if d["end_ts"] else end
        rows = conn.execute(
            sa.select(db.reading_raw.c.ts_utc, db.reading_raw.c.ta,
                      db.reading_raw.c.rh, db.reading_raw.c.tg)
            .where(db.reading_raw.c.device_id == d["device_id"])
            .where(db.reading_raw.c.ts_utc >= lo, db.reading_raw.c.ts_utc < hi)
            .order_by(db.reading_raw.c.ts_utc)
        ).all()
        if not rows:
            continue
        raw = pd.DataFrame(rows, columns=["ts_utc", "ta", "rh", "tg"])
        raw.index = db.utc_index(raw.pop("ts_utc"))
        hourly = add_wbgt(to_hourly(qc_minutes(raw)), bool(s["indoor"]), d["calibration"])
        hourly = hourly[hourly["n"] > 0]
        db.upsert(conn, db.reading_hourly, [
            {"site_id": site_id, "hour_ts": db.to_utc_naive(ts),
             **{c: db.none_if_nan(r[c]) for c in
                ("ta", "rh", "tg", "tg_max", "tpwb", "tnwb", "wbgt", "wbgt_max")},
             "n": int(r["n"]), "qc": r["qc"]}
            for ts, r in hourly.iterrows()
        ])
        written += len(hourly)
    return written


def load_hourly(conn: Connection, site_id: str, start=None, end=None, ok_only=True) -> pd.DataFrame:
    """reading_hourly for a site as a DataFrame with a tz-aware UTC index."""
    q = sa.select(db.reading_hourly).where(db.reading_hourly.c.site_id == site_id)
    if start is not None:
        q = q.where(db.reading_hourly.c.hour_ts >= db.to_utc_naive(start))
    if end is not None:
        q = q.where(db.reading_hourly.c.hour_ts < db.to_utc_naive(end))
    if ok_only:
        q = q.where(db.reading_hourly.c.qc == "ok")
    df = pd.DataFrame(conn.execute(q.order_by(db.reading_hourly.c.hour_ts)).mappings().all())
    if df.empty:
        return df
    df.index = db.utc_index(df.pop("hour_ts"))
    return df


def last_seen(conn: Connection, device_id: str) -> dt.datetime | None:
    return conn.execute(
        sa.select(sa.func.max(db.reading_raw.c.ts_utc)).where(db.reading_raw.c.device_id == device_id)
    ).scalar()
