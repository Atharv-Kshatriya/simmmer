"""Static public scoreboard (regenerated nightly). No names, phones or addresses."""
from __future__ import annotations

import datetime as dt
import math
import shutil
from pathlib import Path

import pandas as pd
import sqlalchemy as sa
from sqlalchemy.engine import Connection

from . import db, web
from .calibration import calibration_table
from .plan import load_thresholds
from .score import summary


LINES = {      # how each series is drawn, in the chart and in its key
    "obs": 'fill="none" stroke="#24120b" stroke-width="2.5"',
    "site": 'fill="none" stroke="#d93a14" stroke-width="2.5"',
    "public": 'fill="none" stroke="#9b877c" stroke-width="2.5" stroke-dasharray="6 5"',
    "wbgt": 'fill="none" stroke="#d5281c" stroke-width="2.6"',
    "tg": 'fill="none" stroke="#f04e1a" stroke-width="2"',
    "ta": 'fill="none" stroke="#24120b" stroke-width="2"',
    "tnwb": 'fill="none" stroke="#1f6feb" stroke-width="2" stroke-dasharray="5 4"',
    "rh": 'fill="none" stroke="#1f6feb" stroke-width="2.2"',
    "rad": 'fill="none" stroke="#c42a10" stroke-width="2"',
    "vbat": 'fill="none" stroke="#2f8a4c" stroke-width="2.2"',
}


def _chart(rows: pd.DataFrame, days: int = 45) -> dict | None:
    """Points for the per-site line chart: measured, site forecast and public forecast by day."""
    cols = {"obs": "obs_max", "site": "fc_p50_max", "public": "public_max"}
    r = rows.sort_values("day").tail(days).dropna(subset=list(cols.values()))
    if len(r) < 2:
        return None
    w, h, left, right, top, bottom = 940, 280, 56, 20, 14, 34
    values = r[list(cols.values())]
    lo, hi = math.floor(values.min().min() - .5), math.ceil(values.max().max() + .5)
    first = pd.Timestamp(r["day"].iloc[0])
    span = max(1, (pd.Timestamp(r["day"].iloc[-1]) - first).days)
    xs = [round(left + (w - left - right) * (pd.Timestamp(d) - first).days / span, 1) for d in r["day"]]

    def y(v: float) -> float:
        return round(top + (h - top - bottom) * (hi - v) / (hi - lo), 1)

    step, every = max(1, math.ceil((hi - lo) / 5)), max(1, math.ceil(len(r) / 8))
    out = {k: " ".join(f"{x},{y(v)}" for x, v in zip(xs, r[c])) for k, c in cols.items()}
    return {**out, "w": w, "h": h, "grid": [(y(v), v) for v in range(lo, hi + 1, step)],
            "days": [(x, f"{pd.Timestamp(d):%d %b}") for x, d in list(zip(xs, r["day"]))[::every]],
            "dots": [(x, y(v), d, v) for x, v, d in zip(xs, r["obs_max"], r["day"])]}


def _error_chart(rows: pd.DataFrame, days: int = 35) -> dict | None:
    """Diverging bar chart of daily forecast bias (site P50 - measured WBGT) by phase."""
    r = rows.sort_values("day").tail(days).dropna(subset=["fc_p50_max", "obs_max"])
    if len(r) < 2:
        return None
    errs = (r["fc_p50_max"] - r["obs_max"]).astype(float).tolist()
    max_abs = max(1.0, math.ceil(max(abs(e) for e in errs) * 2) / 2)
    w, h, left, right, top, bottom = 940, 210, 56, 20, 16, 34
    plot_w, plot_h = w - left - right, h - top - bottom
    zero_y = round(top + plot_h / 2, 1)
    bar_w = max(4.0, min(22.0, plot_w / max(1, len(r)) * 0.72))
    step_x = plot_w / max(1, len(r))
    bars = []
    for i, (row, e) in enumerate(zip(r.itertuples(), errs)):
        cx = left + (i + 0.5) * step_x
        bh = abs(e) / max_abs * (plot_h / 2)
        by = zero_y - bh if e >= 0 else zero_y
        bars.append({
            "x": round(cx - bar_w / 2, 1),
            "y": round(by, 1),
            "w": round(bar_w, 1),
            "h": round(max(1.5, bh), 1),
            "color": "#c42a10" if bool(row.logger_hidden) else "#2f8a4c",
            "title": f"{row.day}: site bias {e:+.2f} °C ({'hidden' if row.logger_hidden else 'seen'})",
        })
    every = max(1, math.ceil(len(r) / 8))
    labels = [(round(left + (i + 0.5) * step_x, 1), f"{pd.Timestamp(d):%d %b}")
              for i, d in enumerate(r["day"])][::every]
    grid = [
        (round(top, 1), f"+{max_abs:.1f}"),
        (zero_y, "0.0"),
        (round(top + plot_h, 1), f"−{max_abs:.1f}"),
    ]
    return {"w": w, "h": h, "left": left, "right": right, "zero_y": zero_y,
            "bars": bars, "labels": labels, "grid": grid}


def _logger_components_chart(hourly: pd.DataFrame, th: dict, hours: int = 120) -> dict | None:
    """Multi-series SVG of hourly logger data: WBGT, black globe Tg, air Ta, wet-bulb Tnwb."""
    if hourly.empty:
        return None
    r = hourly.dropna(subset=["wbgt"]).tail(hours)
    if len(r) < 3:
        return None
    w, h, left, right, top, bottom = 940, 290, 56, 20, 16, 36
    series_cols = [("wbgt", "wbgt"), ("tg", "tg"), ("ta", "ta"), ("tnwb", "tnwb")]
    vals = pd.concat([r[c].dropna() for _, c in series_cols if c in r and r[c].notna().any()])
    if vals.empty:
        return None
    lo = math.floor(min(vals.min(), th["caution"]) - 1.5)
    hi = math.ceil(max(vals.max(), th["high"]) + 1.5)
    span_sec = max(3600.0, (r.index[-1] - r.index[0]).total_seconds())
    xs = [round(left + (w - left - right) * (ts - r.index[0]).total_seconds() / span_sec, 1) for ts in r.index]

    def y(v: float) -> float:
        return round(top + (h - top - bottom) * (hi - v) / max(0.5, hi - lo), 1)

    paths = {}
    for key, col in series_cols:
        if col not in r:
            continue
        pts = [f"{x},{y(float(v))}" for x, v in zip(xs, r[col]) if pd.notna(v)]
        if len(pts) >= 2:
            paths[key] = " ".join(pts)
    step = max(2, math.ceil((hi - lo) / 5))
    every = max(1, math.ceil(len(r) / 8))
    return {
        "w": w, "h": h, "left": left, "right": right,
        "paths": paths,
        "grid": [(y(v), v) for v in range(lo, hi + 1, step)],
        "ticks": [(x, ts.strftime("%d %b %H:%M")) for x, ts in list(zip(xs, r.index))[::every]],
        "caution_y": y(th["caution"]), "caution": th["caution"],
        "high_y": y(th["high"]), "high": th["high"],
        "n_hours": len(r),
        "span_label": f"{r.index[0]:%d %b %H:%M} – {r.index[-1]:%d %b %H:%M}",
    }


def _logger_profile_chart(hourly: pd.DataFrame, th: dict) -> dict | None:
    """Average WBGT by local hour of day with min–max range whiskers from all logger readings."""
    r = hourly.dropna(subset=["wbgt"])
    if len(r) < 12:
        return None
    grp = r.groupby(r.index.hour)["wbgt"].agg(["mean", "min", "max", "count"]).reset_index()
    grp = grp.rename(columns={grp.columns[0]: "hour"}).sort_values("hour")
    if len(grp) < 3:
        return None
    w, h, left, right, top, bottom = 940, 260, 56, 20, 18, 36
    plot_w, plot_h = w - left - right, h - top - bottom
    lo = math.floor(min(grp["min"].min(), th["caution"] - 2) - 1)
    hi = math.ceil(max(grp["max"].max(), th["high"] + 1) + 1)

    def y(v: float) -> float:
        return round(top + plot_h * (hi - v) / max(0.5, hi - lo), 1)

    step_x = plot_w / len(grp)
    bar_w = max(8.0, min(28.0, step_x * 0.62))
    base_y = y(lo)
    bars = []
    for i, row in enumerate(grp.itertuples()):
        cx = left + (i + 0.5) * step_x
        mean_v = float(row.mean)
        lvl_color = "#d5281c" if mean_v >= th["high"] else ("#f0a11e" if mean_v >= th["caution"] else "#2f8a4c")
        by = y(mean_v)
        bars.append({
            "x": round(cx - bar_w / 2, 1),
            "y": by,
            "w": round(bar_w, 1),
            "h": round(max(2.0, base_y - by), 1),
            "cx": round(cx, 1),
            "y_min": y(float(row.min)),
            "y_max": y(float(row.max)),
            "color": lvl_color,
            "label": f"{int(row.hour):02d}h",
            "val": f"{mean_v:.1f}",
            "title": f"{int(row.hour):02d}:00 — avg {mean_v:.1f} °C (min {row.min:.1f}, max {row.max:.1f}, n={int(row.count)})",
        })
    peak_row = grp.loc[grp["mean"].idxmax()]
    step = max(2, math.ceil((hi - lo) / 5))
    return {
        "w": w, "h": h, "left": left, "right": right,
        "bars": bars, "grid": [(y(v), v) for v in range(lo, hi + 1, step)],
        "caution_y": y(th["caution"]), "caution": th["caution"],
        "high_y": y(th["high"]), "high": th["high"],
        "peak_hour": f"{int(peak_row['hour']):02d}:00",
        "peak_mean": float(peak_row["mean"]),
    }


def _logger_rh_radiant_chart(hourly: pd.DataFrame, hours: int = 120) -> dict | None:
    """Two-metric logger view: Relative Humidity (%) and radiant heat excess (Tg − Ta, °C)."""
    r = hourly.dropna(subset=["rh"]).tail(hours).copy()
    if len(r) < 3:
        return None
    if "tg" in r and "ta" in r:
        r["rad_gap"] = r["tg"] - r["ta"]
    else:
        r["rad_gap"] = 0.0
    w, h, left, right, top, bottom = 940, 230, 56, 54, 16, 36
    plot_w, plot_h = w - left - right, h - top - bottom
    span_sec = max(3600.0, (r.index[-1] - r.index[0]).total_seconds())
    xs = [round(left + plot_w * (ts - r.index[0]).total_seconds() / span_sec, 1) for ts in r.index]

    rh_lo, rh_hi = 0.0, 100.0
    rg = r["rad_gap"].dropna()
    rg_lo = math.floor(min(0.0, float(rg.min()) if not rg.empty else 0.0))
    rg_hi = math.ceil(max(6.0, float(rg.max()) if not rg.empty else 6.0) + 1.0)

    def y_rh(v: float) -> float:
        return round(top + plot_h * (rh_hi - v) / (rh_hi - rh_lo), 1)

    def y_rg(v: float) -> float:
        return round(top + plot_h * (rg_hi - v) / max(1.0, rg_hi - rg_lo), 1)

    rh_pts = " ".join(f"{x},{y_rh(float(v))}" for x, v in zip(xs, r["rh"]) if pd.notna(v))
    rad_pts = " ".join(f"{x},{y_rg(float(v))}" for x, v in zip(xs, r["rad_gap"]) if pd.notna(v))
    every = max(1, math.ceil(len(r) / 8))
    return {
        "w": w, "h": h, "left": left, "right": right,
        "rh": rh_pts, "rad": rad_pts,
        "rh_grid": [(y_rh(v), f"{v}%") for v in (0, 25, 50, 75, 100)],
        "rg_ticks": [(y_rg(v), f"+{v}°C" if v > 0 else f"{v}°C") for v in (rg_lo, round((rg_lo + rg_hi) / 2, 1), rg_hi)],
        "ticks": [(x, ts.strftime("%d %b %H:%M")) for x, ts in list(zip(xs, r.index))[::every]],
        "avg_rh": float(r["rh"].mean()),
        "max_gap": float(rg.max()) if not rg.empty else 0.0,
    }


def _logger_health_chart(hourly: pd.DataFrame, vbat_df: pd.DataFrame, hours: int = 120) -> dict | None:
    """Data completeness (readings received per hour) + optional battery trend."""
    if hourly.empty or "n" not in hourly:
        return None
    r = hourly.dropna(subset=["n"]).tail(hours)
    if len(r) < 3:
        return None
    w, h, left, right, top, bottom = 940, 175, 56, 20, 16, 32
    plot_w, plot_h = w - left - right, h - top - bottom
    max_n = max(60.0, float(r["n"].max()))
    step_x = plot_w / len(r)
    bar_w = max(2.0, min(10.0, step_x * 0.78))
    bars = []
    for i, (ts, val) in enumerate(zip(r.index, r["n"])):
        nv = float(val)
        bh = nv / max_n * plot_h
        bars.append({
            "x": round(left + i * step_x, 1),
            "y": round(top + plot_h - bh, 1),
            "w": round(bar_w, 1),
            "h": round(max(1.5, bh), 1),
            "color": "#2f8a4c" if nv >= 45 else ("#f0a11e" if nv >= 20 else "#d5281c"),
            "title": f"{ts:%d %b %H:%M}: {int(nv)} readings received",
        })
    every = max(1, math.ceil(len(r) / 8))
    ticks = [(round(left + (i + 0.5) * step_x, 1), ts.strftime("%d %b"))
             for i, ts in enumerate(r.index)][::every]
    vbat_pts, vbat_last = "", None
    if not vbat_df.empty:
        v = vbat_df.dropna(subset=["vbat"]).tail(120)
        if len(v) >= 2:
            vbat_last = float(v["vbat"].iloc[-1])
            v_lo, v_hi = min(3.2, float(v["vbat"].min()) - 0.1), max(4.2, float(v["vbat"].max()) + 0.1)
            span_s = max(1.0, (v.index[-1] - v.index[0]).total_seconds())
            vbat_pts = " ".join(
                f"{round(left + plot_w * (ts - v.index[0]).total_seconds() / span_s, 1)},"
                f"{round(top + plot_h * (v_hi - float(bv)) / max(0.1, v_hi - v_lo), 1)}"
                for ts, bv in zip(v.index, v["vbat"])
            )
    return {
        "w": w, "h": h, "left": left, "right": right,
        "bars": bars, "ticks": ticks,
        "grid": [(top, int(max_n)), (round(top + plot_h / 2, 1), int(max_n / 2)), (top + plot_h, 0)],
        "avg_n": float(r["n"].mean()),
        "completeness_pct": min(100.0, float(r["n"].mean()) / 60.0 * 100.0),
        "vbat_last": vbat_last,
        "vbat_pts": vbat_pts,
    }


def _load_logger_frames(conn: Connection, site_id: str, tz: str) -> tuple[pd.DataFrame, pd.DataFrame, int]:
    """Load hourly QC'd logger readings and lightweight battery history for one site."""
    h_rows = conn.execute(
        sa.select(
            db.reading_hourly.c.hour_ts, db.reading_hourly.c.ta, db.reading_hourly.c.rh,
            db.reading_hourly.c.tg, db.reading_hourly.c.tnwb, db.reading_hourly.c.wbgt,
            db.reading_hourly.c.wbgt_max, db.reading_hourly.c.n,
        )
        .where(db.reading_hourly.c.site_id == site_id)
        .order_by(db.reading_hourly.c.hour_ts.asc())
    ).all()
    if h_rows:
        hourly = pd.DataFrame(h_rows, columns=["hour_ts", "ta", "rh", "tg", "tnwb", "wbgt", "wbgt_max", "n"])
        hourly.index = db.utc_index(hourly.pop("hour_ts")).tz_convert(tz)
    else:
        hourly = pd.DataFrame()

    dev_ids = conn.execute(
        sa.select(db.deployment.c.device_id).where(db.deployment.c.site_id == site_id).distinct()
    ).scalars().all()
    raw_count = 0
    vbat_df = pd.DataFrame()
    if dev_ids:
        raw_count = int(conn.execute(
            sa.select(sa.func.count()).select_from(db.reading_raw)
            .where(db.reading_raw.c.device_id.in_(dev_ids))
        ).scalar() or 0)
        b_rows = conn.execute(
            sa.select(db.reading_raw.c.ts_utc, db.reading_raw.c.vbat)
            .where(db.reading_raw.c.device_id.in_(dev_ids))
            .where(db.reading_raw.c.vbat.is_not(None))
            .order_by(db.reading_raw.c.ts_utc.desc())
            .limit(720)
        ).all()
        if b_rows:
            tmp = pd.DataFrame(b_rows, columns=["ts_utc", "vbat"])
            tmp.index = db.utc_index(tmp.pop("ts_utc")).tz_convert(tz)
            vbat_df = tmp.sort_index().resample("1h").mean()
    return hourly, vbat_df, raw_count


def _site_kpis(rows: pd.DataFrame, phases: pd.DataFrame, hourly: pd.DataFrame, raw_count: int) -> dict:
    mae_site = float(rows["abs_err"].mean()) if not rows.empty and "abs_err" in rows else 0.0
    mae_pub = float(rows["public_abs_err"].mean()) if not rows.empty and "public_abs_err" in rows else 0.0
    saved_c = mae_pub - mae_site
    saved_pct = (saved_c / mae_pub * 100.0) if mae_pub > 0.01 else 0.0
    peak_obs = float(rows["obs_max"].max()) if not rows.empty and rows["obs_max"].notna().any() else (
        float(hourly["wbgt"].max()) if not hourly.empty and hourly["wbgt"].notna().any() else None
    )
    high_obs = int(rows["high_obs"].astype(bool).sum()) if not rows.empty and "high_obs" in rows else 0
    high_hits = int((rows["high_obs"].astype(bool) & rows["high_fc"].astype(bool)).sum()) if not rows.empty else 0
    return {
        "days_scored": int(len(rows)),
        "mae_site": mae_site,
        "mae_public": mae_pub,
        "saved_c": saved_c,
        "saved_pct": saved_pct,
        "peak_obs": peak_obs,
        "high_obs": high_obs,
        "high_hits": high_hits,
        "logger_hours": int(len(hourly)),
        "raw_readings": raw_count,
    }


def render(conn: Connection, out_dir: str | Path, synthetic: bool = False,
           corrected: bool = False, lead: int = 1, tz: str = "Asia/Kolkata") -> Path:
    env = web.environment()
    th = load_thresholds("screening_v0")
    sites_out = []
    any_logger = False
    for s in conn.execute(sa.select(db.site).order_by(db.site.c.alias)).mappings():
        rows = pd.DataFrame(conn.execute(
            sa.select(db.score).where(db.score.c.site_id == s["site_id"])
            .where(db.score.c.lead_d == lead).order_by(db.score.c.day.desc())
        ).mappings().all())
        hourly, vbat_df, raw_count = _load_logger_frames(conn, s["site_id"], tz)
        if rows.empty and hourly.empty:
            continue
        if not hourly.empty:
            any_logger = True
        phases = summary(conn, s["site_id"], lead) if not rows.empty else pd.DataFrame()
        by_lead = []
        if not rows.empty:
            all_leads = pd.DataFrame(conn.execute(
                sa.select(db.score).where(db.score.c.site_id == s["site_id"])).mappings().all())
            by_lead = (all_leads.groupby("lead_d")
                       .agg(days=("day", "count"), mae_site=("abs_err", "mean"),
                            mae_public=("public_abs_err", "mean"))
                       .reset_index().to_dict("records"))
        sites_out.append({
            "by_lead": by_lead,
            "chart": _chart(rows) if not rows.empty else None,
            "error_chart": _error_chart(rows) if not rows.empty else None,
            "logger_chart": _logger_components_chart(hourly, th),
            "profile_chart": _logger_profile_chart(hourly, th),
            "rh_chart": _logger_rh_radiant_chart(hourly),
            "health_chart": _logger_health_chart(hourly, vbat_df),
            "kpis": _site_kpis(rows, phases, hourly, raw_count),
            "alias": s["alias"], "site_type": s["site_type"], "city": s["city"],
            "rows": rows.to_dict("records") if not rows.empty else [],
            "phases": phases.sort_values("logger_hidden").to_dict("records") if not phases.empty else [],
        })
    html = env.get_template("scoreboard.html").render(
        static="static", LINES=LINES, sites=sites_out, synthetic=synthetic, corrected=corrected,
        high=th["high"], caution=th["caution"], any_logger=any_logger, tz=tz,
        calibration=calibration_table(conn),
        threshold_source=th["source"],
        generated=dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"))
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "static").mkdir(exist_ok=True)                 # it may be served on its own host
    for f in web.STATIC.iterdir():
        if f.is_file():                                      # the landing page's pictures stay behind
            shutil.copy2(f, out / "static" / f.name)
    path = out / "index.html"
    path.write_text(html, encoding="utf-8")
    return path


def export(conn: Connection, out_dir: str | Path) -> list[Path]:
    """Results package for the write-up: every score row, summaries, calibration table."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    scores = pd.DataFrame(conn.execute(sa.select(db.score, db.site.c.alias)
                                       .join(db.site, db.site.c.site_id == db.score.c.site_id)
                                       .order_by(db.score.c.site_id, db.score.c.day, db.score.c.lead_d)
                                       ).mappings().all())
    paths = []
    if not scores.empty:
        scores = scores.drop(columns=["site_id"])           # publish by alias only
        paths.append(out / "scores.csv")
        scores.to_csv(paths[-1], index=False)
        by_lead = (scores.groupby(["alias", "logger_hidden", "lead_d"])
                   .agg(days=("day", "count"), mae_site=("abs_err", "mean"),
                        mae_public=("public_abs_err", "mean"),
                        high_days=("high_obs", "sum")).reset_index())
        paths.append(out / "summary_by_lead.csv")
        by_lead.to_csv(paths[-1], index=False)
    cal = pd.DataFrame(calibration_table(conn))
    if not cal.empty:
        paths.append(out / "calibration.csv")
        cal.to_csv(paths[-1], index=False)
    replies = pd.DataFrame(conn.execute(
        sa.select(db.site.c.alias, db.plan.c.for_date, db.plan.c.level_max, db.reply.c.phase,
                  db.reply.c.value, db.reply.c.reason)
        .join(db.plan, db.plan.c.id == db.reply.c.plan_id)
        .join(db.site, db.site.c.site_id == db.plan.c.site_id)).mappings().all())
    if not replies.empty:
        paths.append(out / "replies.csv")
        replies.to_csv(paths[-1], index=False)
    return paths
