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


def render(conn: Connection, out_dir: str | Path, synthetic: bool = False,
           corrected: bool = False, lead: int = 1) -> Path:
    env = web.environment()
    sites_out = []
    for s in conn.execute(sa.select(db.site).order_by(db.site.c.alias)).mappings():
        rows = pd.DataFrame(conn.execute(
            sa.select(db.score).where(db.score.c.site_id == s["site_id"])
            .where(db.score.c.lead_d == lead).order_by(db.score.c.day.desc())
        ).mappings().all())
        if rows.empty:
            continue
        phases = summary(conn, s["site_id"], lead)
        all_leads = pd.DataFrame(conn.execute(
            sa.select(db.score).where(db.score.c.site_id == s["site_id"])).mappings().all())
        by_lead = (all_leads.groupby("lead_d")
                   .agg(days=("day", "count"), mae_site=("abs_err", "mean"),
                        mae_public=("public_abs_err", "mean"))
                   .reset_index().to_dict("records"))
        sites_out.append({
            "by_lead": by_lead, "chart": _chart(rows),
            "alias": s["alias"], "site_type": s["site_type"], "city": s["city"],
            "rows": rows.to_dict("records"),
            "phases": phases.sort_values("logger_hidden").to_dict("records"),
        })
    th = load_thresholds("screening_v0")
    html = env.get_template("scoreboard.html").render(
        static="static", LINES=LINES, sites=sites_out, synthetic=synthetic, corrected=corrected, high=th["high"],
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
