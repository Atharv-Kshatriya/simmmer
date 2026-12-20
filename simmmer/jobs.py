"""Pipeline jobs, called by the scheduler or the CLI.

Daily order (local time): hourly QC → 16:30 fetch area forecast → 17:00 site forecast →
17:15 plan (pending human review) → 18:00 send approved → 01:00 score yesterday + scoreboard.
"""
from __future__ import annotations

import datetime as dt
from typing import Callable

import pandas as pd
import sqlalchemy as sa
from sqlalchemy.engine import Connection

from . import area, db, site_offset
from .plan import level_of, load_thresholds, make_plan, render_message
from .qc import build_hourly, load_hourly
from .score import score_day

LEARN_DAYS = 42
MIN_LEARN_HOURS = 48
FORECAST_DAYS = 5

Fetcher = Callable[[float, float, str], pd.DataFrame]


def parse_off_days(s: str) -> tuple[int, ...]:
    return tuple(int(x) for x in s.split(",") if x.strip() != "")


def get_site(conn: Connection, site_id: str):
    return conn.execute(sa.select(db.site).where(db.site.c.site_id == site_id)).mappings().one()


def active_deployment(conn: Connection, site_id: str, at) -> dict | None:
    at = db.to_utc_naive(at)
    row = conn.execute(
        sa.select(db.deployment).where(db.deployment.c.site_id == site_id)
        .where(db.deployment.c.start_ts <= at)
        .where(sa.or_(db.deployment.c.end_ts.is_(None), db.deployment.c.end_ts > at))
        .order_by(db.deployment.c.start_ts.desc()).limit(1)
    ).mappings().first()
    return dict(row) if row else None


def active_sites(conn: Connection, at) -> list[str]:
    ids = conn.execute(sa.select(db.site.c.site_id)).scalars().all()
    return [i for i in ids if active_deployment(conn, i, at)]


# ----------------------------------------------------------------------------- jobs

def hourly_qc(conn: Connection, site_id: str, now, lookback_hours: int = 48) -> int:
    now = pd.Timestamp(db.to_utc_naive(now))
    return build_hourly(conn, site_id, now - pd.Timedelta(hours=lookback_hours), now)


def fetch_area(conn: Connection, site_id: str, run_ts, model: str, fetcher: Fetcher,
               corrector: area.Corrector | None = None) -> int:
    s = get_site(conn, site_id)
    raw = fetcher(s["lat"], s["lon"], model)
    a = area.build_area(raw, run_ts, corrector or area.NoCorrection(), indoor=bool(s["indoor"]))
    return area.store(conn, site_id, run_ts, model, a)


def forecast_site(conn: Connection, site_id: str, run_ts, tz: str,
                  corrector_name: str = "none") -> dict:
    """Learn the site offset (respecting the hidden-data phase) and store the site forecast."""
    s = get_site(conn, site_id)
    th = load_thresholds(s["threshold_profile"])
    off_days = parse_off_days(s["off_days"])
    run = pd.Timestamp(db.to_utc_naive(run_ts)).tz_localize("UTC")
    dep = active_deployment(conn, site_id, run)

    learn_end = run
    hidden = False
    if dep and dep["hide_after"] is not None:
        hide = pd.Timestamp(dep["hide_after"]).tz_localize("UTC")
        if run > hide:
            learn_end, hidden = hide, True
    learn_start = learn_end - pd.Timedelta(days=LEARN_DAYS)

    obs = load_hourly(conn, site_id, learn_start, learn_end)
    ref = area.load_reference(conn, site_id, learn_start, learn_end)
    model = site_offset.empty_model()
    if not obs.empty and not ref.empty:
        both = obs[["wbgt"]].join(ref[["wbgt_area"]], how="inner").dropna()
        if len(both) >= MIN_LEARN_HOURS:
            model = site_offset.learn(both["wbgt"], both["wbgt_area"], tz, off_days)

    fc_run = area.load_run(conn, site_id, run)
    if fc_run.empty:
        raise RuntimeError(f"no area forecast stored for {site_id} at {run}")
    future = fc_run[(fc_run.index > run) & (fc_run.index <= run + pd.Timedelta(days=FORECAST_DAYS + 1))]
    pred = site_offset.predict(model, future["wbgt_area"], tz, off_days)
    used_logger = model["n_hours"] > 0
    version = f"{model['version']}+corr:{corrector_name}"
    db.upsert(conn, db.site_forecast, [
        {"site_id": site_id, "issued_ts": db.to_utc_naive(run), "valid_ts": db.to_utc_naive(ts),
         "wbgt_p50": float(p.wbgt_p50), "wbgt_p80": float(p.wbgt_p80),
         "wbgt_public": db.none_if_nan(future.at[ts, "wbgt_public"]),
         "level": level_of(float(p.wbgt_p80), th), "used_logger": used_logger, "model_ver": version}
        for ts, p in pred.iterrows()
    ])
    return {"site_id": site_id, "learn_hours": model["n_hours"], "hidden_phase": hidden,
            "hours_forecast": len(pred)}


def create_plan(conn: Connection, site_id: str, for_date: dt.date, issued_ts, tz: str) -> dict | None:
    """Plan for one local day from the given forecast issue. Stored as pending_review."""
    s = get_site(conn, site_id)
    th = load_thresholds(s["threshold_profile"])
    day0 = pd.Timestamp(for_date).tz_localize(tz)
    rows = conn.execute(
        sa.select(db.site_forecast.c.valid_ts, db.site_forecast.c.wbgt_p50, db.site_forecast.c.wbgt_p80)
        .where(db.site_forecast.c.site_id == site_id)
        .where(db.site_forecast.c.issued_ts == db.to_utc_naive(issued_ts))
        .where(db.site_forecast.c.valid_ts >= db.to_utc_naive(day0))
        .where(db.site_forecast.c.valid_ts < db.to_utc_naive(day0 + pd.Timedelta(days=1)))
        .order_by(db.site_forecast.c.valid_ts)
    ).all()
    if not rows:
        return None
    fc = pd.DataFrame(rows, columns=["valid_ts", "wbgt_p50", "wbgt_p80"])
    fc.index = db.utc_index(fc.pop("valid_ts")).tz_convert(tz)
    p = make_plan(fc, s["shift_start"], s["shift_end"], th)
    text = render_message(p, s["alias"], day0, s["language"])
    window = (f"{p['window'][0].isoformat()}/{p['window'][1].isoformat()}" if p["window"] else None)

    existing = conn.execute(
        sa.select(db.plan.c.id, db.plan.c.status).where(db.plan.c.site_id == site_id)
        .where(db.plan.c.for_date == for_date)
    ).first()
    if existing and existing.status == "sent":
        return None          # never overwrite a plan the shift-setter already received
    if existing:
        conn.execute(sa.delete(db.plan).where(db.plan.c.id == existing.id))
    conn.execute(sa.insert(db.plan).values(
        site_id=site_id, for_date=for_date, issued_ts=db.to_utc_naive(issued_ts),
        level_max=p["level_max"], hot_window=window, lines=p["lines"],
        message_text=text, status="pending_review"))
    return {"site_id": site_id, "for_date": for_date, "level_max": p["level_max"], "message": text}


def daily_run(conn: Connection, run_ts, tz: str, model: str, fetcher: Fetcher,
              corrector: area.Corrector | None = None) -> list[dict]:
    """The 16:30–17:15 block for every active site: fetch → forecast → tomorrow's plan."""
    run = pd.Timestamp(db.to_utc_naive(run_ts)).tz_localize("UTC")
    tomorrow = (run.tz_convert(tz).normalize() + pd.Timedelta(days=1)).date()
    corr = corrector or area.NoCorrection()
    results = []
    for site_id in active_sites(conn, run):
        hourly_qc(conn, site_id, run)
        fetch_area(conn, site_id, run, model, fetcher, corr)
        info = forecast_site(conn, site_id, run, tz, corr.name)
        info["plan"] = create_plan(conn, site_id, tomorrow, run, tz)
        results.append(info)
    return results


def nightly_score(conn: Connection, day: dt.date, tz: str) -> int:
    n = 0
    for site_id in conn.execute(sa.select(db.site.c.site_id)).scalars():
        day_end = pd.Timestamp(day).tz_localize(tz) + pd.Timedelta(days=1)
        hourly_qc(conn, site_id, day_end, lookback_hours=30)
        n += len(score_day(conn, site_id, day, tz))
    return n
