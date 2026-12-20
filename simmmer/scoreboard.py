"""Static public scoreboard (regenerated nightly). No names, phones or addresses."""
from __future__ import annotations

import datetime as dt
from importlib import resources
from pathlib import Path

import jinja2
import pandas as pd
import sqlalchemy as sa
from sqlalchemy.engine import Connection

from . import db
from .calibration import calibration_table
from .plan import load_thresholds
from .score import summary


def render(conn: Connection, out_dir: str | Path, synthetic: bool = False,
           corrected: bool = False, lead: int = 1) -> Path:
    env = jinja2.Environment(autoescape=True, loader=jinja2.FunctionLoader(
        lambda name: resources.files("simmmer").joinpath("templates", name).read_text("utf-8")))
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
            "by_lead": by_lead,
            "alias": s["alias"], "site_type": s["site_type"], "city": s["city"],
            "rows": rows.to_dict("records"),
            "phases": phases.sort_values("logger_hidden").to_dict("records"),
        })
    th = load_thresholds("screening_v0")
    html = env.get_template("scoreboard.html").render(
        sites=sites_out, synthetic=synthetic, corrected=corrected, high=th["high"],
        calibration=calibration_table(conn),
        threshold_source=th["source"],
        generated=dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"))
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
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
