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
        sites_out.append({
            "alias": s["alias"], "site_type": s["site_type"], "city": s["city"],
            "rows": rows.to_dict("records"),
            "phases": phases.sort_values("logger_hidden").to_dict("records"),
        })
    th = load_thresholds("screening_v0")
    html = env.get_template("scoreboard.html").render(
        sites=sites_out, synthetic=synthetic, corrected=corrected, high=th["high"],
        threshold_source=th["source"],
        generated=dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"))
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    path = out / "index.html"
    path.write_text(html, encoding="utf-8")
    return path
