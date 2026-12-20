"""Command-line interface: `simmmer <command>`. Run `simmmer -h` for help."""
from __future__ import annotations

import argparse
import datetime as dt
import secrets
import sys
from pathlib import Path

import pandas as pd
import sqlalchemy as sa

from . import area, db, jobs, scoreboard
from .api import hash_token
from .config import get_settings
from .score import summary


def _engine(url: str | None = None):
    s = get_settings()
    engine = db.make_engine(url or s.database_url)
    db.init_db(engine)
    return engine, s


# ----------------------------------------------------------------------------- commands

def cmd_init_db(a):
    engine, s = _engine()
    print(f"database ready: {s.database_url}")


def cmd_add_site(a):
    engine, _ = _engine()
    start, end = a.shift.split("-")
    with engine.begin() as conn:
        conn.execute(sa.insert(db.site).values(
            site_id=a.site_id, alias=a.alias, city=a.city, site_type=a.type, indoor=not a.outdoor,
            lat=a.lat, lon=a.lon, language=a.lang, shift_start=start, shift_end=end,
            off_days=a.off_days, threshold_profile=a.thresholds))
    print(f"site {a.site_id} added")


def cmd_add_device(a):
    engine, _ = _engine()
    token = secrets.token_urlsafe(32)
    with engine.begin() as conn:
        conn.execute(sa.insert(db.device).values(device_id=a.device_id, token_hash=hash_token(token),
                                                 calibration={}))
    print(f"device {a.device_id} added.\nPut this token in firmware/include/config.h (shown once):\n{token}")


def cmd_deploy(a):
    engine, _ = _engine()
    with engine.begin() as conn:
        conn.execute(sa.insert(db.deployment).values(
            device_id=a.device_id, site_id=a.site_id, start_ts=db.to_utc_naive(a.start),
            hide_after=db.to_utc_naive(a.hide_after) if a.hide_after else None, height_m=a.height))
    print(f"{a.device_id} deployed at {a.site_id}")


def cmd_serve(a):
    import uvicorn
    from .api import create_app
    uvicorn.run(create_app(), host=a.host, port=a.port)


def cmd_daily(a):
    engine, s = _engine()
    run_ts = pd.Timestamp(a.run_ts) if a.run_ts else pd.Timestamp.now(tz="UTC")
    fetcher = lambda lat, lon, model: area.fetch_icon(lat, lon, model)
    with engine.begin() as conn:
        for r in jobs.daily_run(conn, run_ts, s.tz, s.icon_model, fetcher):
            print(f"{r['site_id']}: learned from {r['learn_hours']} h, hidden={r['hidden_phase']}")
            if r["plan"]:
                print(r["plan"]["message"], "\n")


def cmd_score(a):
    engine, s = _engine()
    day = dt.date.fromisoformat(a.day) if a.day else \
        (pd.Timestamp.now(tz=s.tz).normalize() - pd.Timedelta(days=1)).date()
    with engine.begin() as conn:
        n = jobs.nightly_score(conn, day, s.tz)
        path = scoreboard.render(conn, s.scoreboard_dir)
    print(f"scored {n} site-leads for {day}; scoreboard: {path}")


def cmd_demo(a):
    """Offline end-to-end run on simulated data: one kitchen, five weeks, hidden phase after 3."""
    from fastapi.testclient import TestClient
    from .api import create_app
    from .simulate import Weather, icon_like_forecast, kitchen_minutes, to_csv_lines

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    dbfile = out / "demo.db"
    if dbfile.exists():
        dbfile.unlink()
    tz = "Asia/Kolkata"
    engine, _ = _engine(f"sqlite:///{dbfile.as_posix()}")
    start_local = pd.Timestamp(a.start).tz_localize(tz)
    start_utc = start_local.tz_convert("UTC")
    hide_after = start_utc + pd.Timedelta(weeks=a.hide_after_weeks)
    token = secrets.token_urlsafe(16)
    with engine.begin() as conn:
        conn.execute(sa.insert(db.site).values(
            site_id="K-01", alias="Kitchen K-01", city="Ahmedabad", site_type="kitchen", indoor=True,
            lat=23.0225, lon=72.5714, language="en", shift_start="09:00", shift_end="18:00",
            off_days="6"))
        conn.execute(sa.insert(db.device).values(device_id="SIM-01", token_hash=hash_token(token),
                                                 calibration={}))
        conn.execute(sa.insert(db.deployment).values(
            device_id="SIM-01", site_id="K-01", start_ts=db.to_utc_naive(start_utc),
            hide_after=db.to_utc_naive(hide_after), height_m=1.1))

    weather = Weather(seed=a.seed)
    minutes = kitchen_minutes(weather, start_utc, days=a.days, off_days=(6,), seed=a.seed)
    lines = to_csv_lines("SIM-01", minutes)
    sim_now = {"t": start_utc}
    client = TestClient(create_app(engine, clock=lambda: sim_now["t"].to_pydatetime()))
    cursor, last_plan = 0, None
    for d in range(a.days):
        run_ts = (start_local + pd.Timedelta(days=d, hours=16, minutes=30)).tz_convert("UTC")
        upto = int((minutes.index <= run_ts).sum())
        sim_now["t"] = run_ts
        for i in range(cursor, upto, 1440):               # logger uploads up to the run time
            r = client.post("/v1/readings", json={"device_id": "SIM-01", "rows": lines[i:min(i + 1440, upto)]},
                            headers={"Authorization": f"Bearer {token}"})
            r.raise_for_status()
            if r.json()["rejected"]:
                print(f"warning: {r.json()['rejected']} rows rejected by the API")
        cursor = upto
        fetcher = lambda lat, lon, model, _run=run_ts: icon_like_forecast(weather, _run)
        with engine.begin() as conn:
            if d >= 1:
                jobs.nightly_score(conn, (start_local + pd.Timedelta(days=d - 1)).date(), tz)
            res = jobs.daily_run(conn, run_ts, tz, "icon_global (simulated)", fetcher)
            if res and res[0]["plan"]:
                last_plan = res[0]["plan"]
        print(f"day {d + 1:2d}/{a.days}  learned from {res[0]['learn_hours']:4d} h"
              f"{'  [logger hidden]' if res[0]['hidden_phase'] else ''}")

    with engine.begin() as conn:
        path = scoreboard.render(conn, out / "scoreboard", synthetic=True)
        summ = summary(conn, "K-01", lead=1)
    print("\nLast evening message (simulated):\n" + "-" * 60)
    print(last_plan["message"] if last_plan else "(none)")
    print("-" * 60 + "\nScore, 1 day ahead (SYNTHETIC data, tests the software only):")
    print(summ.to_string(index=False, float_format=lambda v: f"{v:.2f}"))
    print(f"\nScoreboard: {path.resolve()}")


# ----------------------------------------------------------------------------- parser

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="simmmer", description="Simmmer server tools")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init-db", help="create tables").set_defaults(func=cmd_init_db)

    s = sub.add_parser("add-site", help="register a workplace")
    s.add_argument("--site-id", required=True)
    s.add_argument("--alias", required=True, help='public name, e.g. "Kitchen K-03"')
    s.add_argument("--city", required=True)
    s.add_argument("--type", required=True, choices=["kitchen", "bakery", "laundry", "workshop", "construction", "other"])
    s.add_argument("--lat", type=float, required=True)
    s.add_argument("--lon", type=float, required=True)
    s.add_argument("--lang", default="en")
    s.add_argument("--shift", default="09:00-18:00", help="local HH:MM-HH:MM")
    s.add_argument("--off-days", default="", help="0=Mon … 6=Sun, comma separated")
    s.add_argument("--outdoor", action="store_true")
    s.add_argument("--thresholds", default="screening_v0")
    s.set_defaults(func=cmd_add_site)

    s = sub.add_parser("add-device", help="register a logger and print its token")
    s.add_argument("--device-id", required=True)
    s.set_defaults(func=cmd_add_device)

    s = sub.add_parser("deploy", help="place a logger at a site")
    s.add_argument("--device-id", required=True)
    s.add_argument("--site-id", required=True)
    s.add_argument("--start", required=True, help="ISO time, e.g. 2027-01-12T10:00+05:30")
    s.add_argument("--hide-after", help="ISO time: model stops learning from the logger after this")
    s.add_argument("--height", type=float, default=1.1)
    s.set_defaults(func=cmd_deploy)

    s = sub.add_parser("serve", help="run the ingest API")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8000)
    s.set_defaults(func=cmd_serve)

    s = sub.add_parser("daily", help="fetch ICON, forecast every active site, draft tomorrow's plans")
    s.add_argument("--run-ts", help="override run time (ISO); default now")
    s.set_defaults(func=cmd_daily)

    s = sub.add_parser("score", help="score a day and rebuild the scoreboard")
    s.add_argument("--day", help="YYYY-MM-DD local; default yesterday")
    s.set_defaults(func=cmd_score)

    s = sub.add_parser("demo", help="offline end-to-end run on simulated data")
    s.add_argument("--out", default="out/demo")
    s.add_argument("--start", default="2027-01-11", help="local start date")
    s.add_argument("--days", type=int, default=35)
    s.add_argument("--hide-after-weeks", type=int, default=3)
    s.add_argument("--seed", type=int, default=7)
    s.set_defaults(func=cmd_demo)
    return p


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):      # Windows consoles default to cp1252
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    args.func(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
