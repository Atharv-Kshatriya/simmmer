"""Pipeline jobs, called by the scheduler (``simmmer worker``) or the CLI.

Daily order (local time): hourly QC → 16:30 fetch, correct, site forecast, draft plans with chart
and voice note (pending human review) → 18:00 send approved → after each shift: "could the plan be
followed?" → 01:00 score yesterday, rebuild the scoreboard → 02:30 backup. Health checks run every
30 minutes.
"""
from __future__ import annotations

import datetime as dt
import logging
from pathlib import Path
from typing import Callable

import pandas as pd
import sqlalchemy as sa
from sqlalchemy.engine import Connection

from . import area, db, site_offset
from .alerts import raise_alert
from .chart import plan_chart
from .plan import level_of, load_thresholds, make_plan, render_message
from .qc import build_hourly, load_hourly
from .score import score_day
from .voice import MissingClips, sequence, stitch

log = logging.getLogger("simmmer.jobs")

LEARN_DAYS = 42
MIN_LEARN_HOURS = 48
FORECAST_DAYS = 5
STALE_RUN_HOURS = 30       # if today's fetch fails, a run up to this old may still be used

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


def closures(conn: Connection, site_id: str) -> set[dt.date]:
    return set(conn.execute(sa.select(db.closure.c.day).where(db.closure.c.site_id == site_id)).scalars())


def is_working_day(conn: Connection, site_id: str, day: dt.date) -> bool:
    s = get_site(conn, site_id)
    return day.weekday() not in parse_off_days(s["off_days"]) and day not in closures(conn, site_id)


# ----------------------------------------------------------------------------- jobs

def hourly_qc(conn: Connection, site_id: str, now, lookback_hours: int = 48) -> int:
    now = pd.Timestamp(db.to_utc_naive(now))
    return build_hourly(conn, site_id, now - pd.Timedelta(hours=lookback_hours), now)


def fetch_area(conn: Connection, site_id: str, run_ts, model: str, fetcher: Fetcher,
               corrector: area.Corrector | None = None):
    """Fetch and store the area forecast. Returns the run_ts to forecast from, or None.

    If the fetch fails, a stored run up to STALE_RUN_HOURS old is used instead and the team is
    alerted, so a network blip at 16:30 does not leave a site without a plan."""
    s = get_site(conn, site_id)
    run = db.to_utc_naive(run_ts)
    try:
        raw = fetcher(s["lat"], s["lon"], model)
        a = area.build_area(raw, run, corrector or area.NoCorrection(), indoor=bool(s["indoor"]))
        area.store(conn, site_id, run, model, a)
        return run
    except Exception as e:  # noqa: BLE001 - any fetch/parse error falls back
        prev = conn.execute(
            sa.select(sa.func.max(db.area_forecast.c.run_ts)).where(db.area_forecast.c.site_id == site_id)
            .where(db.area_forecast.c.run_ts > run - dt.timedelta(hours=STALE_RUN_HOURS))
            .where(db.area_forecast.c.run_ts < run)).scalar()
        msg = f"ICON fetch failed for {s['alias']}: {e}."
        msg += f" Using the stored run from {prev:%Y-%m-%d %H:%M} UTC." if prev else " No recent run: no forecast."
        raise_alert(conn, f"fetch:{site_id}", "fetch", msg, run, severity="warn" if prev else "error",
                    site_id=site_id)
        return prev


def forecast_site(conn: Connection, site_id: str, run_ts, tz: str,
                  corrector_name: str = "none", area_run_ts=None) -> dict:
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
    closed = closures(conn, site_id)
    if closed and not obs.empty:
        obs = obs[~pd.Index(obs.index.tz_convert(tz).date).isin(closed)]
    ref = area.load_reference(conn, site_id, learn_start, learn_end)
    model = site_offset.empty_model()
    if not obs.empty and not ref.empty:
        both = obs[["wbgt"]].join(ref[["wbgt_area"]], how="inner").dropna()
        if len(both) >= MIN_LEARN_HOURS:
            model = site_offset.learn(both["wbgt"], both["wbgt_area"], tz, off_days)

    area_run = pd.Timestamp(db.to_utc_naive(area_run_ts if area_run_ts is not None else run)).tz_localize("UTC")
    fc_run = area.load_run(conn, site_id, area_run)
    if fc_run.empty:
        raise RuntimeError(f"no area forecast stored for {site_id} at {area_run}")
    future = fc_run[(fc_run.index > run) & (fc_run.index <= run + pd.Timedelta(days=FORECAST_DAYS + 1))]
    pred = site_offset.predict(model, future["wbgt_area"], tz, off_days)
    used_logger = model["n_hours"] > 0
    version = f"{model['version']}+corr:{corrector_name}"
    if area_run != run:
        version += f"+stale:{area_run:%Y%m%dT%H}"
    db.upsert(conn, db.site_forecast, [
        {"site_id": site_id, "issued_ts": db.to_utc_naive(run), "valid_ts": db.to_utc_naive(ts),
         "wbgt_p50": float(p.wbgt_p50), "wbgt_p80": float(p.wbgt_p80),
         "wbgt_public": db.none_if_nan(future.at[ts, "wbgt_public"]),
         "level": level_of(float(p.wbgt_p80), th), "used_logger": used_logger, "model_ver": version}
        for ts, p in pred.iterrows()
    ])
    return {"site_id": site_id, "learn_hours": model["n_hours"], "hidden_phase": hidden,
            "hours_forecast": len(pred)}


def create_plan(conn: Connection, site_id: str, for_date: dt.date, issued_ts, tz: str,
                media_dir: str | None = None, voice_dir: str | None = None) -> dict | None:
    """Plan for one local working day from the given forecast issue. Stored as pending_review,
    with a chart image and (if the clips exist) a voice note."""
    s = get_site(conn, site_id)
    if not is_working_day(conn, site_id, for_date):
        return None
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
    lang = s["language"]
    text = render_message(p, s["alias"], day0, lang)
    window = (f"{p['window'][0].isoformat()}/{p['window'][1].isoformat()}" if p["window"] else None)
    detail = {
        "window": [p["window"][0].isoformat(), p["window"][1].isoformat()] if p["window"] else None,
        "hottest": p.get("hottest"),
        "hottest_ts": p["hottest_ts"].isoformat() if p.get("hottest_ts") is not None else None,
        "hourly": [[ts.isoformat(), lvl, v] for ts, lvl, v in p.get("hourly", [])],
    }

    existing = conn.execute(
        sa.select(db.plan.c.id, db.plan.c.status).where(db.plan.c.site_id == site_id)
        .where(db.plan.c.for_date == for_date)
    ).first()
    if existing and existing.status in ("sent", "approved"):
        return None          # never overwrite a plan a person has approved or that was sent
    if existing:
        conn.execute(sa.delete(db.outbound_message).where(db.outbound_message.c.plan_id == existing.id))
        conn.execute(sa.delete(db.reply).where(db.reply.c.plan_id == existing.id))
        conn.execute(sa.delete(db.plan).where(db.plan.c.id == existing.id))
    plan_id = conn.execute(sa.insert(db.plan).values(
        site_id=site_id, for_date=for_date, issued_ts=db.to_utc_naive(issued_ts),
        level_max=p["level_max"], hot_window=window, lines=p["lines"], detail=detail, language=lang,
        message_text=text, status="pending_review", edited=False)).inserted_primary_key[0]

    media = {}
    if media_dir:
        media = build_media(p, th, lang, plan_id, for_date, site_id, media_dir, voice_dir)
        conn.execute(sa.update(db.plan).where(db.plan.c.id == plan_id).values(**media))
    return {"plan_id": plan_id, "site_id": site_id, "for_date": for_date,
            "level_max": p["level_max"], "message": text, **media}


def build_media(p: dict, th: dict, lang: str, plan_id: int, for_date, site_id: str,
                media_dir: str, voice_dir: str | None) -> dict:
    base = Path(media_dir) / str(for_date) / f"{site_id}_{plan_id}"
    out = {"chart_path": str(plan_chart(p.get("hourly", []), th, base.with_suffix(".png"),
                                        p.get("hottest_ts")))}
    if voice_dir:
        try:
            out["voice_path"] = str(stitch(sequence(p, lang), lang, voice_dir, base.with_name(base.name + "_voice")))
            out["voice_error"] = None
        except (MissingClips, ValueError, OSError) as e:
            out["voice_path"], out["voice_error"] = None, str(e)
    return out


def ensure_media(conn: Connection, plan_id: int, media_dir: str, voice_dir: str | None) -> dict:
    """Chart and voice paths for a stored plan, rebuilt from its saved detail if the files are gone
    (hosts without a lasting disk lose them at every restart)."""
    row = conn.execute(sa.select(db.plan).where(db.plan.c.id == plan_id)).mappings().one()
    paths = {"chart_path": row["chart_path"], "voice_path": row["voice_path"]}
    lost = [k for k, v in paths.items() if v and not Path(v).is_file()]
    if not lost:
        return paths
    d = row["detail"] or {}
    p = {"level_max": row["level_max"], "lines": row["lines"],
         "window": [pd.Timestamp(x) for x in d["window"]] if d.get("window") else None,
         "hottest_ts": pd.Timestamp(d["hottest_ts"]) if d.get("hottest_ts") else None,
         "hourly": [(pd.Timestamp(ts), lvl, v) for ts, lvl, v in d.get("hourly", [])]}
    th = load_thresholds(get_site(conn, row["site_id"])["threshold_profile"])
    media = build_media(p, th, row["language"] or "en", plan_id, row["for_date"], row["site_id"],
                        media_dir, voice_dir if "voice_path" in lost else None)
    conn.execute(sa.update(db.plan).where(db.plan.c.id == plan_id).values(**media))
    return {**paths, **{k: media[k] for k in paths if k in media}}


def daily_run(conn: Connection, run_ts, tz: str, model: str, fetcher: Fetcher,
              corrector: area.Corrector | None = None, media_dir: str | None = None,
              voice_dir: str | None = None) -> list[dict]:
    """The 16:30 block for every active site: fetch → correct → site forecast → tomorrow's plan."""
    run = pd.Timestamp(db.to_utc_naive(run_ts)).tz_localize("UTC")
    tomorrow = (run.tz_convert(tz).normalize() + pd.Timedelta(days=1)).date()
    corr = corrector or area.NoCorrection()
    results = []
    for site_id in active_sites(conn, run):
        hourly_qc(conn, site_id, run)
        area_run = fetch_area(conn, site_id, run, model, fetcher, corr)
        if area_run is None:
            results.append({"site_id": site_id, "error": "no forecast", "plan": None,
                            "learn_hours": 0, "hidden_phase": False})
            continue
        info = forecast_site(conn, site_id, run, tz, corr.name, area_run_ts=area_run)
        info["plan"] = create_plan(conn, site_id, tomorrow, run, tz, media_dir, voice_dir)
        results.append(info)
    return results


def nightly_score(conn: Connection, day: dt.date, tz: str) -> int:
    n = 0
    for site_id in conn.execute(sa.select(db.site.c.site_id)).scalars().all():
        if day in closures(conn, site_id):
            continue
        day_end = pd.Timestamp(day).tz_localize(tz) + pd.Timedelta(days=1)
        hourly_qc(conn, site_id, day_end, lookback_hours=30)
        n += len(score_day(conn, site_id, day, tz))
    return n
