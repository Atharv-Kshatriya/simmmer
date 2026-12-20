"""Next-day check: score each day's site forecast and the public baseline against the logger."""
from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd
import sqlalchemy as sa
from sqlalchemy.engine import Connection

from . import db
from .plan import load_thresholds, shift_slice
from .qc import load_hourly

MIN_SHIFT_COVERAGE = 0.5   # need ≥ half the shift hours measured to score a day


def _site(conn, site_id):
    return conn.execute(sa.select(db.site).where(db.site.c.site_id == site_id)).mappings().one()


def score_day(conn: Connection, site_id: str, day: dt.date, tz: str, leads=range(1, 6)) -> list[dict]:
    s = _site(conn, site_id)
    th = load_thresholds(s["threshold_profile"])
    day_start = pd.Timestamp(day).tz_localize(tz)
    day_end = day_start + pd.Timedelta(days=1)

    obs = load_hourly(conn, site_id, day_start, day_end)
    if obs.empty:
        return []
    obs_local = obs.tz_convert(tz)
    obs_shift = shift_slice(obs_local, s["shift_start"], s["shift_end"])
    shift_hours = (pd.Timedelta(s["shift_end"] + ":00") - pd.Timedelta(s["shift_start"] + ":00")) / pd.Timedelta(hours=1)
    if len(obs_shift) < MIN_SHIFT_COVERAGE * shift_hours:
        return []
    obs_max = float(obs_shift["wbgt"].max())

    hide_after = conn.execute(
        sa.select(db.deployment.c.hide_after).where(db.deployment.c.site_id == site_id)
        .where(db.deployment.c.start_ts < db.to_utc_naive(day_end))
        .order_by(db.deployment.c.start_ts.desc()).limit(1)
    ).scalar()

    out = []
    for lead in leads:
        issue_day = day_start - pd.Timedelta(days=lead)
        issued = conn.execute(
            sa.select(sa.func.max(db.site_forecast.c.issued_ts))
            .where(db.site_forecast.c.site_id == site_id)
            .where(db.site_forecast.c.issued_ts >= db.to_utc_naive(issue_day))
            .where(db.site_forecast.c.issued_ts < db.to_utc_naive(issue_day + pd.Timedelta(days=1)))
        ).scalar()
        if issued is None:
            continue
        rows = conn.execute(
            sa.select(db.site_forecast.c.valid_ts, db.site_forecast.c.wbgt_p50,
                      db.site_forecast.c.wbgt_p80, db.site_forecast.c.wbgt_public)
            .where(db.site_forecast.c.site_id == site_id)
            .where(db.site_forecast.c.issued_ts == issued)
            .where(db.site_forecast.c.valid_ts >= db.to_utc_naive(day_start))
            .where(db.site_forecast.c.valid_ts < db.to_utc_naive(day_end))
        ).all()
        if not rows:
            continue
        fc = pd.DataFrame(rows, columns=["valid_ts", "wbgt_p50", "wbgt_p80", "wbgt_public"])
        fc.index = db.utc_index(fc.pop("valid_ts")).tz_convert(tz)
        fc_shift = shift_slice(fc, s["shift_start"], s["shift_end"])
        if fc_shift.empty:
            continue
        p50, p80 = float(fc_shift["wbgt_p50"].max()), float(fc_shift["wbgt_p80"].max())
        pub = float(fc_shift["wbgt_public"].max())
        out.append({
            "site_id": site_id, "day": day, "lead_d": lead,
            "fc_p50_max": p50, "fc_p80_max": p80, "obs_max": obs_max, "public_max": pub,
            "abs_err": abs(p50 - obs_max), "public_abs_err": abs(pub - obs_max),
            "high_fc": bool(p80 >= th["high"]), "high_obs": bool(obs_max >= th["high"]),
            "logger_hidden": bool(hide_after is not None and issued > hide_after),
        })
    db.upsert(conn, db.score, out)
    return out


def summary(conn: Connection, site_id: str | None = None, lead: int = 1) -> pd.DataFrame:
    """Per site and phase (logger seen / hidden): days, MAE site vs public, high-heat hits."""
    q = sa.select(db.score).where(db.score.c.lead_d == lead)
    if site_id:
        q = q.where(db.score.c.site_id == site_id)
    df = pd.DataFrame(conn.execute(q).mappings().all())
    if df.empty:
        return df

    def agg(g: pd.DataFrame) -> pd.Series:
        obs_hi, fc_hi = g["high_obs"].astype(bool), g["high_fc"].astype(bool)
        return pd.Series({
            "days": len(g),
            "mae_site": g["abs_err"].mean(),
            "mae_public": g["public_abs_err"].mean(),
            "high_days_observed": int(obs_hi.sum()),
            "hit_rate": float((obs_hi & fc_hi).sum() / obs_hi.sum()) if obs_hi.any() else np.nan,
            "false_alarm_ratio": float((fc_hi & ~obs_hi).sum() / fc_hi.sum()) if fc_hi.any() else np.nan,
        })

    return df.groupby(["site_id", "logger_hidden"]).apply(agg, include_groups=False).reset_index()
