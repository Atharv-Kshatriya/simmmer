"""Command-line interface: `simmmer <command>`. Run `simmmer -h` for help."""
from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import json
import logging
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


# ----------------------------------------------------------------------------- setup

def cmd_init_db(a):
    engine, s = _engine()
    print(f"database ready: {engine.url.render_as_string(hide_password=True)}")


def cmd_seed_demo(a):
    from .demo_seed import ensure_default_demo
    engine, s = _engine()
    info = ensure_default_demo(engine, settings=s, tz=s.tz)
    print(f"seeded simulated demo logger data: {info}")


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
    print(f"device {a.device_id} added.\nPut this token in firmware/include/simmmer_config.h (shown once):\n{token}")


def cmd_deploy(a):
    engine, _ = _engine()
    with engine.begin() as conn:
        conn.execute(sa.insert(db.deployment).values(
            device_id=a.device_id, site_id=a.site_id, start_ts=db.to_utc_naive(a.start),
            hide_after=db.to_utc_naive(a.hide_after) if a.hide_after else None, height_m=a.height))
    print(f"{a.device_id} deployed at {a.site_id}")


def cmd_end_deployment(a):
    engine, _ = _engine()
    with engine.begin() as conn:
        n = conn.execute(sa.update(db.deployment).where(db.deployment.c.device_id == a.device_id)
                         .where(db.deployment.c.end_ts.is_(None))
                         .values(end_ts=db.to_utc_naive(a.at or pd.Timestamp.now(tz="UTC")))).rowcount
    print(f"ended {n} deployment(s) of {a.device_id}")


def cmd_add_closure(a):
    engine, _ = _engine()
    with engine.begin() as conn:
        db.upsert(conn, db.closure, [{"site_id": a.site_id, "day": dt.date.fromisoformat(d),
                                      "reason": a.reason} for d in a.dates])
    print(f"{len(a.dates)} closed day(s) recorded for {a.site_id}")


def cmd_contact_key(a):
    from .contacts import generate_key
    print("Add this line to .env (and keep a copy somewhere safe, apart from database backups):")
    print(f"SIMMMER_CONTACT_KEY={generate_key()}")


def cmd_add_contact(a):
    from .contacts import add_contact
    engine, s = _engine()
    with engine.begin() as conn:
        cid = add_contact(conn, s.contact_key, a.site_id, a.phone, a.consent_date, language=a.lang)
    print(f"contact {cid} saved for {a.site_id} (number stored encrypted)")


def cmd_remove_contact(a):
    from .contacts import deactivate
    engine, _ = _engine()
    with engine.begin() as conn:
        deactivate(conn, a.contact_id)
    print(f"contact {a.contact_id} deactivated and number wiped")


# ----------------------------------------------------------------------------- running

def cmd_serve(a):
    import uvicorn
    from .api import create_app
    app = create_app()
    s = get_settings()
    if s.single_process:
        from .scheduler import start_thread
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
        app.state.scheduler = start_thread(app.state.engine, s)
    uvicorn.run(app, host=a.host, port=a.port, proxy_headers=True,
                forwarded_allow_ips=a.forwarded_allow_ips)


def cmd_worker(a):
    from .scheduler import run_forever
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    engine, s = _engine()
    run_forever(engine, s)


def cmd_run_job(a):
    from .scheduler import run_job
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    engine, s = _engine()
    now = pd.Timestamp(a.at) if a.at else None
    print(run_job(a.name, engine, s, now))


def cmd_daily(a):
    from .correction import make_corrector
    engine, s = _engine()
    run_ts = pd.Timestamp(a.run_ts) if a.run_ts else pd.Timestamp.now(tz="UTC")
    fetcher = lambda lat, lon, model: area.fetch_icon(lat, lon, model)
    with engine.begin() as conn:
        for r in jobs.daily_run(conn, run_ts, s.tz, s.icon_model, fetcher, make_corrector(s),
                                s.media_dir, s.voice_dir):
            print(f"{r['site_id']}: learned from {r['learn_hours']} h, hidden={r['hidden_phase']}")
            if r["plan"]:
                print(r["plan"]["message"], "\n")
    print("Plans are waiting for review at /admin.")


def cmd_send(a):
    from .messaging import send_approved
    engine, s = _engine()
    with engine.begin() as conn:
        for r in send_approved(conn, s, pd.Timestamp.now(tz="UTC"), s.tz):
            print(r)


def cmd_score(a):
    engine, s = _engine()
    day = dt.date.fromisoformat(a.day) if a.day else \
        (pd.Timestamp.now(tz=s.tz).normalize() - pd.Timedelta(days=1)).date()
    with engine.begin() as conn:
        n = jobs.nightly_score(conn, day, s.tz)
        path = scoreboard.render(conn, s.scoreboard_dir)
    print(f"scored {n} site-leads for {day}; scoreboard: {path}")


def cmd_health(a):
    from .health import check, device_status
    engine, s = _engine()
    with engine.begin() as conn:
        raised = check(conn, pd.Timestamp.now(tz="UTC"), s.tz)
        for d in device_status(conn, pd.Timestamp.now(tz="UTC")):
            print(d)
    print(f"new alerts: {raised or 'none'}")


def cmd_backup(a):
    from .backup import backup
    _, s = _engine()
    print(backup(s.database_url, a.out or s.backup_dir, s.backup_keep_days))


def cmd_export(a):
    engine, _ = _engine()
    with engine.connect() as conn:
        for p in scoreboard.export(conn, a.out):
            print(p)


# ----------------------------------------------------------------------------- delivery assets

def cmd_voice(a):
    from .voice import make_placeholders, recording_sheet, required_clips
    _, s = _engine()
    folder = a.dir or s.voice_dir
    if a.action == "sheet":
        text = recording_sheet(a.lang)
        if a.out:
            Path(a.out).write_text(text, encoding="utf-8")
            print(f"recording sheet: {a.out}")
        else:
            print(text)
    elif a.action == "placeholders":
        n = make_placeholders(a.lang, folder)
        print(f"{n} placeholder beep clips written to {Path(folder) / a.lang} (NOT speech)")
    elif a.action == "check":
        missing = [cid for cid, _ in required_clips(a.lang) if not (Path(folder) / a.lang / f"{cid}.wav").is_file()]
        print("all clips present" if not missing else f"{len(missing)} missing: {', '.join(missing)}")


def cmd_board(a):
    from .board import write_board
    for lang in a.lang:
        print(write_board(lang, a.out))


def cmd_train_correction(a):
    from .correction import fetch_era5, fetch_previous_runs, load_station_csv, train
    _, s = _engine()
    start, end = dt.date.fromisoformat(a.start), dt.date.fromisoformat(a.end)
    print(f"fetching ICON previous runs ({s.icon_model}) {start} → {end} …")
    fc = fetch_previous_runs(a.lat, a.lon, s.icon_model, start, end)
    obs = load_station_csv(a.obs) if a.obs else fetch_era5(a.lat, a.lon, start, end)
    meta = train(fc, obs, s.tz, a.out or s.correction_dir, s.icon_model)
    print(json.dumps(meta["metrics"], indent=2))
    print(f"saved to {a.out or s.correction_dir}. Set SIMMMER_CORRECTOR=lightgbm to use it.")


def cmd_calibrate(a):
    from .calibration import calibrate
    engine, s = _engine()
    with engine.begin() as conn:
        rep = calibrate(conn, a.ref, a.devices.split(","), s.tz, indoor=not a.outdoor,
                        reference_name=a.reference_name, store=not a.dry_run)
    print(f"global k = {rep['k']:.4f}, c = {rep['c']:.4f}  (reference: {rep['reference']})")
    for d in rep["devices"]:
        h = d["lolo"]
        print(f"{d['device_id']}: n={d['n']}  bias {d['bias']:+.2f}  MAE {h['mae']:.2f}  "
              f"max {h['max_abs']:.2f}  within ±{rep['tolerance']:.0f} °C {100 * h['within_tol']:.0f}%  "
              f"{'PASS' if d['pass'] else 'FAIL'}{'' if d['loo_valid'] else '  (one logger: not leave-one-out)'}")
    if rep["skipped"]:
        print(f"no overlapping data: {', '.join(rep['skipped'])}")
    print("dry run: nothing stored" if a.dry_run else "stored in device.calibration")


# ----------------------------------------------------------------------------- demo

def cmd_demo(a):
    """Offline end-to-end run on simulated data: one kitchen, five weeks, hidden phase after 3,
    with review, assisted sending and simulated replies."""
    from fastapi.testclient import TestClient
    from . import messaging
    from .api import create_app
    from .simulate import Weather, icon_like_forecast, kitchen_minutes, to_csv_lines
    from .voice import make_placeholders

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    dbfile = out / "demo.db"
    if dbfile.exists():
        dbfile.unlink()
    tz = "Asia/Kolkata"
    engine, base = _engine(f"sqlite:///{dbfile.as_posix()}")
    s = dataclasses.replace(base, tz=tz, channel="assisted", media_dir=str(out / "media"),
                            outbox_dir=str(out / "outbox"), voice_dir=str(out / "voice"),
                            ingest_max_per_minute=10_000)
    make_placeholders("en", s.voice_dir)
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
    client = TestClient(create_app(engine, clock=lambda: sim_now["t"].to_pydatetime(), settings=s))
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
            res = jobs.daily_run(conn, run_ts, tz, "icon_global (simulated)", fetcher,
                                 media_dir=s.media_dir, voice_dir=s.voice_dir)
            plan = res[0]["plan"] if res else None
            if plan:
                last_plan = plan
                # Simulated 17:30 review → 18:00 send (assisted) → forwarded → reply.
                conn.execute(sa.update(db.plan).where(db.plan.c.id == plan["plan_id"])
                             .values(status="approved", approved_by="demo", approved_ts=db.to_utc_naive(run_ts)))
                messaging.send_approved(conn, s, run_ts + pd.Timedelta(minutes=90), tz)
                messaging.mark_forwarded(conn, plan["plan_id"], "plan", run_ts + pd.Timedelta(minutes=95), "demo")
                messaging.record_reply(conn, plan["plan_id"], "pre", "ok", run_ts + pd.Timedelta(hours=2))
        print(f"day {d + 1:2d}/{a.days}  learned from {res[0]['learn_hours']:4d} h"
              f"{'  [logger hidden]' if res[0]['hidden_phase'] else ''}"
              f"{'  plan: ' + plan['level_max'] if plan else '  (off day: no plan)'}")

    with engine.begin() as conn:
        path = scoreboard.render(conn, out / "scoreboard", synthetic=True)
        summ = summary(conn, "K-01", lead=1)
        exported = scoreboard.export(conn, out / "export")
    from .board import write_board
    board = write_board("en", out / "board")
    print("\nLast evening message (simulated):\n" + "-" * 60)
    print(last_plan["message"] if last_plan else "(none)")
    print("-" * 60 + "\nScore, 1 day ahead (SYNTHETIC data, tests the software only):")
    print(summ.to_string(index=False, float_format=lambda v: f"{v:.2f}"))
    print(f"\nScoreboard: {path.resolve()}")
    print(f"Chart and voice note (placeholder beeps): {Path(s.media_dir).resolve()}")
    print(f"Outbox (what the team forwards): {Path(s.outbox_dir).resolve()}")
    print(f"Board print master: {board.resolve()}")
    print(f"Results export: {len(exported)} files in {(out / 'export').resolve()}")
    print(f"Review screen on this demo data:\n  set SIMMMER_DATABASE_URL=sqlite:///{dbfile.resolve().as_posix()}"
          " and SIMMMER_ADMIN_TOKEN, then run `simmmer serve` and open http://127.0.0.1:8000/admin")


# ----------------------------------------------------------------------------- parser

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="simmmer", description="Simmmer server tools")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init-db", help="create tables").set_defaults(func=cmd_init_db)
    sub.add_parser("seed-demo", help="seed simulated logger data and 5-day plans").set_defaults(func=cmd_seed_demo)

    s = sub.add_parser("add-site", help="register a workplace")
    s.add_argument("--site-id", required=True)
    s.add_argument("--alias", required=True, help='public name, e.g. "Kitchen K-03"')
    s.add_argument("--city", required=True)
    s.add_argument("--type", required=True, choices=["kitchen", "bakery", "laundry", "workshop", "construction", "other"])
    s.add_argument("--lat", type=float, required=True)
    s.add_argument("--lon", type=float, required=True)
    s.add_argument("--lang", default="en", help="en | hi | gu (message language)")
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

    s = sub.add_parser("end-deployment", help="the logger leaves the site (weeks, not forever)")
    s.add_argument("--device-id", required=True)
    s.add_argument("--at", help="ISO time; default now")
    s.set_defaults(func=cmd_end_deployment)

    s = sub.add_parser("add-closure", help="holiday or closed day: no plan, left out of learning")
    s.add_argument("--site-id", required=True)
    s.add_argument("dates", nargs="+", help="YYYY-MM-DD …")
    s.add_argument("--reason", default="closed")
    s.set_defaults(func=cmd_add_closure)

    sub.add_parser("contact-key", help="generate the key that encrypts phone numbers").set_defaults(func=cmd_contact_key)

    s = sub.add_parser("add-contact", help="shift-setter's WhatsApp number (after consent is signed)")
    s.add_argument("--site-id", required=True)
    s.add_argument("--phone", required=True)
    s.add_argument("--consent-date", required=True, help="date the data-use agreement was signed")
    s.add_argument("--lang", help="override the site language")
    s.set_defaults(func=cmd_add_contact)

    s = sub.add_parser("remove-contact", help="consent withdrawn: stop messages and wipe the number")
    s.add_argument("--contact-id", type=int, required=True)
    s.set_defaults(func=cmd_remove_contact)

    s = sub.add_parser("serve", help="run the API and review screen")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8000)
    s.add_argument("--forwarded-allow-ips", default="127.0.0.1",
                   help="proxy addresses trusted for X-Forwarded-* (Caddy)")
    s.set_defaults(func=cmd_serve)

    sub.add_parser("worker", help="run the scheduler (all jobs, local time)").set_defaults(func=cmd_worker)

    from .scheduler import JOBS
    s = sub.add_parser("run-job", help="run one scheduled job now")
    s.add_argument("name", choices=sorted(JOBS))
    s.add_argument("--at", help="pretend the time is this (ISO, for catch-up runs)")
    s.set_defaults(func=cmd_run_job)

    s = sub.add_parser("daily", help="fetch ICON, forecast every active site, draft tomorrow's plans")
    s.add_argument("--run-ts", help="override run time (ISO); default now")
    s.set_defaults(func=cmd_daily)

    sub.add_parser("send", help="send approved plans for tomorrow now").set_defaults(func=cmd_send)

    s = sub.add_parser("score", help="score a day and rebuild the scoreboard")
    s.add_argument("--day", help="YYYY-MM-DD local; default yesterday")
    s.set_defaults(func=cmd_score)

    sub.add_parser("health", help="check loggers and raise alerts").set_defaults(func=cmd_health)

    s = sub.add_parser("backup", help="back up the database now")
    s.add_argument("--out")
    s.set_defaults(func=cmd_backup)

    s = sub.add_parser("export", help="results package (CSV) for the write-up")
    s.add_argument("--out", default="out/export")
    s.set_defaults(func=cmd_export)

    s = sub.add_parser("voice", help="voice clips: recording sheet, placeholders, check")
    s.add_argument("action", choices=["sheet", "placeholders", "check"])
    s.add_argument("--lang", default="en")
    s.add_argument("--dir", help="clip folder (default SIMMMER_VOICE_DIR)")
    s.add_argument("--out", help="write the sheet to this file")
    s.set_defaults(func=cmd_voice)

    s = sub.add_parser("board", help="printable A3 board master (HTML → print to PDF)")
    s.add_argument("--lang", nargs="+", default=["en"])
    s.add_argument("--out", default="out/board")
    s.set_defaults(func=cmd_board)

    s = sub.add_parser("train-correction", help="train the LightGBM ICON correction")
    s.add_argument("--lat", type=float, required=True)
    s.add_argument("--lon", type=float, required=True)
    s.add_argument("--start", required=True, help="YYYY-MM-DD")
    s.add_argument("--end", required=True, help="YYYY-MM-DD")
    s.add_argument("--obs", help="station CSV ts_utc,t,td (default: ERA5 reanalysis, weaker)")
    s.add_argument("--out", help="model folder (default SIMMMER_CORRECTION_DIR)")
    s.set_defaults(func=cmd_train_correction)

    s = sub.add_parser("calibrate", help="fit logger WBGT against the reference meter")
    s.add_argument("--ref", required=True, help="CSV ts_local,wbgt_ref[,ta_ref,rh_ref,tg_ref]")
    s.add_argument("--devices", required=True, help="comma-separated device ids in the co-location")
    s.add_argument("--reference-name", default="unnamed reference meter",
                   help='instrument used, e.g. "Kestrel 5400 (computed Tnwb)"')
    s.add_argument("--outdoor", action="store_true")
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(func=cmd_calibrate)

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
