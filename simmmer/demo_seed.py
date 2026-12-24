"""Deterministic simulated logger data for demos & supervisor portal testing.

Every signed-up demo supervisor account receives the exact same simulated logger stream (so teams
and judges can test predictions, graphs, accept/deny re-planning, and WhatsApp shift dispatch
consistently before installing a physical logger).
"""
from __future__ import annotations

import datetime as dt
import math

import pandas as pd
import sqlalchemy as sa
from sqlalchemy.engine import Connection

from . import db
from .api import hash_token
from .plan import level_of, load_thresholds, make_plan, render_message

DEMO_DEVICE_ID = "SIM-DEMO-01"
DEMO_SITE_ID = "DEMO-K01"
# Deterministic daily peak offsets so future 5-day predictions show a mix of Normal/Caution/High.
_FUTURE_DAY_OFFSETS = (1.6, -1.3, 2.2, -3.8, -0.7)


def _diurnal_profile(hour: int, day_offset: float = 0.0, seed_bump: float = 0.0) -> dict:
    """Realistic indoor hot-workplace hourly climate profile (Ta, RH, Tg, Tnwb, WBGT)."""
    wave = math.sin((hour - 6) / 16.0 * math.pi) if 6 <= hour <= 22 else -0.35
    work_load = 1.0 if 9 <= hour <= 18 else (0.55 if 6 <= hour < 9 or 18 < hour <= 21 else 0.1)
    ta = 25.5 + 7.2 * max(0.0, wave) + 2.8 * work_load + day_offset * 0.65 + seed_bump
    rh = max(38.0, min(82.0, 68.0 - 15.0 * max(0.0, wave) + 7.0 * work_load))
    radiant_excess = 0.6 + 5.8 * work_load * max(0.25, wave) + max(0.0, day_offset * 0.35)
    tg = ta + radiant_excess
    # Approximate natural wet-bulb from air temp and humidity (simplified indoor Stull-like curve).
    tnwb = ta - (100.0 - rh) / 6.8 + 0.6 * work_load
    wbgt = 0.7 * tnwb + 0.3 * tg
    return {
        "ta": round(ta, 2),
        "rh": round(rh, 1),
        "tg": round(tg, 2),
        "tnwb": round(tnwb, 2),
        "wbgt": round(wbgt, 2),
        "wbgt_public": round(max(19.0, wbgt - (4.6 + 1.1 * work_load)), 2),
    }


def _ensure_device(conn: Connection, device_id: str = DEMO_DEVICE_ID) -> None:
    exists = conn.execute(sa.select(db.device.c.device_id).where(db.device.c.device_id == device_id)).first()
    if not exists:
        conn.execute(sa.insert(db.device).values(
            device_id=device_id,
            token_hash=hash_token("demo-logger-token-local-only"),
            fw="1.4-demo",
            calibration={"k": 1.0, "c": 0.0, "bias": 0.0},
        ))


def seed_site_demo_data(
    conn: Connection,
    site_id: str,
    tz: str = "Asia/Kolkata",
    now: dt.datetime | None = None,
    *,
    history_days: int = 14,
    future_days: int = 5,
    raw_hours: int = 72,
    include_raw: bool = True,
) -> dict:
    """Populate one site with consistent simulated logger readings, forecasts, scores & plans."""
    site = conn.execute(sa.select(db.site).where(db.site.c.site_id == site_id)).mappings().one()
    th = load_thresholds(site["threshold_profile"] or "screening_v0")
    now_utc = pd.Timestamp(db.to_utc_naive(now or dt.datetime.now(dt.timezone.utc))).tz_localize("UTC")
    today_local = now_utc.tz_convert(tz).normalize()
    issued_utc = db.to_utc_naive(now_utc.floor("h"))

    # Link the shared demo logger to this site if no deployment exists yet.
    _ensure_device(conn, DEMO_DEVICE_ID)
    dep = conn.execute(
        sa.select(db.deployment.c.id).where(db.deployment.c.site_id == site_id)
    ).first()
    if not dep:
        conn.execute(sa.insert(db.deployment).values(
            device_id=DEMO_DEVICE_ID,
            site_id=site_id,
            start_ts=db.to_utc_naive(today_local - pd.Timedelta(days=history_days)),
            height_m=1.1,
        ))

    # 1) Hourly logger readings for the past `history_days` days.
    hourly_rows = []
    score_rows = []
    for d_ago in range(history_days, 0, -1):
        day_local = today_local - pd.Timedelta(days=d_ago)
        day_bump = math.sin(d_ago * 1.15) * 1.4
        obs_shift_vals = []
        pub_shift_vals = []
        for h in range(24):
            ts_local = day_local + pd.Timedelta(hours=h)
            seed_bump = math.sin((d_ago * 24 + h) * 0.45) * 0.35
            vals = _diurnal_profile(h, day_offset=day_bump, seed_bump=seed_bump)
            n_read = 59 if (h + d_ago) % 11 != 0 else 41
            hourly_rows.append({
                "site_id": site_id,
                "hour_ts": db.to_utc_naive(ts_local),
                "ta": vals["ta"],
                "rh": vals["rh"],
                "tg": vals["tg"],
                "tg_max": round(vals["tg"] + 0.9, 2),
                "tpwb": round(vals["tnwb"] - 0.3, 2),
                "tnwb": vals["tnwb"],
                "wbgt": vals["wbgt"],
                "wbgt_max": round(vals["wbgt"] + 0.7, 2),
                "n": n_read,
                "qc": "ok",
            })
            if 9 <= h < 18:
                obs_shift_vals.append(vals["wbgt"])
                pub_shift_vals.append(vals["wbgt_public"])

        if obs_shift_vals:
            obs_max = max(obs_shift_vals)
            pub_max = max(pub_shift_vals)
            bias = math.cos(d_ago * 0.9) * 0.55
            p50 = round(obs_max + bias, 2)
            p80 = round(p50 + 0.85, 2)
            hidden = d_ago <= 4
            score_rows.append({
                "site_id": site_id,
                "day": day_local.date(),
                "lead_d": 1,
                "fc_p50_max": p50,
                "fc_p80_max": p80,
                "obs_max": round(obs_max, 2),
                "public_max": round(pub_max, 2),
                "abs_err": round(abs(p50 - obs_max), 2),
                "public_abs_err": round(abs(pub_max - obs_max), 2),
                "high_fc": bool(p80 >= th["high"]),
                "high_obs": bool(obs_max >= th["high"]),
                "logger_hidden": hidden,
            })

    db.upsert(conn, db.reading_hourly, hourly_rows)
    db.upsert(conn, db.score, score_rows)

    # 2) Raw logger battery/telemetry points (once for the shared demo logger).
    if include_raw:
        raw_count = conn.execute(
            sa.select(sa.func.count()).select_from(db.reading_raw)
            .where(db.reading_raw.c.device_id == DEMO_DEVICE_ID)
        ).scalar() or 0
        if raw_count < 20:
            raw_rows = []
            for h_ago in range(raw_hours, 0, -1):
                ts_local = now_utc.tz_convert(tz).floor("h") - pd.Timedelta(hours=h_ago)
                vals = _diurnal_profile(ts_local.hour, day_offset=0.6)
                for minute in (0, 20, 40):
                    t_pt = ts_local + pd.Timedelta(minutes=minute)
                    t_naive = db.to_utc_naive(t_pt)
                    seq = (raw_hours - h_ago) * 3 + minute // 20
                    raw_rows.append({
                        "device_id": DEMO_DEVICE_ID,
                        "ts_utc": t_naive,
                        "seq": seq,
                        "ta": vals["ta"],
                        "rh": vals["rh"],
                        "tg": vals["tg"],
                        "vbat": round(4.08 - (raw_hours - h_ago) * 0.0022, 3),
                        "fw": "1.4-demo",
                        "received_at": t_naive,
                    })
            db.insert_ignore(conn, db.reading_raw, raw_rows)

    # 3) Future 5-day hourly site forecasts + draft shift plans (tomorrow + next 4 days).
    fc_rows = []
    plans_created = 0
    for f_idx in range(1, future_days + 1):
        day_local = today_local + pd.Timedelta(days=f_idx)
        day_offset = _FUTURE_DAY_OFFSETS[(f_idx - 1) % len(_FUTURE_DAY_OFFSETS)]
        idx_list = []
        p50_list, p80_list = [], []
        for h in range(24):
            ts_local = day_local + pd.Timedelta(hours=h)
            vals = _diurnal_profile(h, day_offset=day_offset, seed_bump=math.sin(h * 0.5) * 0.25)
            p50 = vals["wbgt"]
            p80 = round(p50 + 0.8, 2)
            fc_rows.append({
                "site_id": site_id,
                "issued_ts": issued_utc,
                "valid_ts": db.to_utc_naive(ts_local),
                "wbgt_p50": p50,
                "wbgt_p80": p80,
                "wbgt_public": vals["wbgt_public"],
                "level": level_of(p80, th),
                "used_logger": True,
                "model_ver": "sim_demo_v1",
            })
            idx_list.append(ts_local)
            p50_list.append(p50)
            p80_list.append(p80)

        existing_plan = conn.execute(
            sa.select(db.plan.c.id).where(db.plan.c.site_id == site_id)
            .where(db.plan.c.for_date == day_local.date())
        ).first()
        if not existing_plan:
            fc_df = pd.DataFrame({"wbgt_p50": p50_list, "wbgt_p80": p80_list}, index=pd.DatetimeIndex(idx_list))
            p = make_plan(fc_df, site["shift_start"], site["shift_end"], th)
            text = render_message(p, site["alias"], day_local, site["language"] or "en")
            window = (f"{p['window'][0].isoformat()}/{p['window'][1].isoformat()}" if p["window"] else None)
            detail = {
                "window": [p["window"][0].isoformat(), p["window"][1].isoformat()] if p["window"] else None,
                "hottest": p.get("hottest"),
                "hottest_ts": p["hottest_ts"].isoformat() if p.get("hottest_ts") is not None else None,
                "hourly": [[ts.isoformat(), lvl, v] for ts, lvl, v in p.get("hourly", [])],
                "shift_start": site["shift_start"],
                "shift_end": site["shift_end"],
                "demo_data": True,
            }
            conn.execute(sa.insert(db.plan).values(
                site_id=site_id,
                for_date=day_local.date(),
                issued_ts=issued_utc,
                level_max=p["level_max"],
                hot_window=window,
                lines=p["lines"],
                detail=detail,
                language=site["language"] or "en",
                message_text=text,
                status="pending_review",
                edited=False,
            ))
            plans_created += 1

    db.upsert(conn, db.site_forecast, fc_rows)
    return {
        "site_id": site_id,
        "hourly_rows": len(hourly_rows),
        "score_rows": len(score_rows),
        "forecast_rows": len(fc_rows),
        "plans_created": plans_created,
    }


def ensure_default_demo(engine: sa.Engine, settings=None, tz: str = "Asia/Kolkata") -> dict:
    """Seed one default demo site (DEMO-K01) + sample workers if the database is empty."""
    from . import worker_pilot

    with engine.begin() as conn:
        has_site = conn.execute(sa.select(db.site.c.site_id).limit(1)).first() is not None
        if not has_site:
            conn.execute(sa.insert(db.site).values(
                site_id=DEMO_SITE_ID,
                alias="Kitchen K-01 (Demo)",
                city="Ahmedabad",
                site_type="kitchen",
                indoor=True,
                lat=23.0225,
                lon=72.5714,
                language="en",
                shift_start="09:00",
                shift_end="18:00",
                off_days="",
                threshold_profile="screening_v0",
            ))
        target_id = DEMO_SITE_ID if not has_site else conn.execute(sa.select(db.site.c.site_id).limit(1)).scalar()
        info = seed_site_demo_data(conn, target_id, tz=tz)
        if settings is not None:
            has_workers = conn.execute(
                sa.select(db.pilot_worker.c.id).where(db.pilot_worker.c.site_id == target_id).limit(1)
            ).first()
            if not has_workers:
                now_naive = db.to_utc_naive(dt.datetime.now(dt.timezone.utc))
                sample_workers = [
                    ("W-01", "Raju", "cooking", "A", "06:00", "14:00", "9811100001"),
                    ("W-02", "Meena", "prep", "B", "09:00", "18:00", "9811100002"),
                    ("W-03", "Suresh", "cooking", "C", "13:00", "21:00", "9811100003"),
                ]
                for code, name, role, grp, ss, se, phone in sample_workers:
                    worker_pilot.add_worker(
                        conn, settings, target_id, code, phone, now_naive,
                        display_name=name, station_role=role, rotation_group=grp,
                        shift_start=ss, shift_end=se, language="en",
                    )
    return info
