"""End to end on simulated data: ingest → QC → forecast → plan → score → scoreboard."""
import pandas as pd
import sqlalchemy as sa
from fastapi.testclient import TestClient

from simmmer import db, jobs, scoreboard
from simmmer.api import create_app, hash_token
from simmmer.score import summary
from simmmer.simulate import Weather, icon_like_forecast, kitchen_minutes, to_csv_lines

TZ = "Asia/Kolkata"


def run_pilot(engine, days=12, hide_after_days=8):
    start_local = pd.Timestamp("2027-01-11").tz_localize(TZ)
    start_utc = start_local.tz_convert("UTC")
    with engine.begin() as conn:
        conn.execute(sa.insert(db.site).values(
            site_id="K-01", alias="Kitchen K-01", city="Ahmedabad", site_type="kitchen", indoor=True,
            lat=23.0, lon=72.6, language="en", shift_start="09:00", shift_end="18:00", off_days="6"))
        conn.execute(sa.insert(db.device).values(device_id="SIM-01", token_hash=hash_token("t"),
                                                 calibration={}))
        conn.execute(sa.insert(db.deployment).values(
            device_id="SIM-01", site_id="K-01", start_ts=db.to_utc_naive(start_utc),
            hide_after=db.to_utc_naive(start_utc + pd.Timedelta(days=hide_after_days))))
    weather = Weather(seed=7)
    mins = kitchen_minutes(weather, start_utc, days=days)
    lines = to_csv_lines("SIM-01", mins)
    now = {"t": start_utc}
    client = TestClient(create_app(engine, clock=lambda: now["t"].to_pydatetime()))
    cursor = 0
    for d in range(days):
        run = (start_local + pd.Timedelta(days=d, hours=16, minutes=30)).tz_convert("UTC")
        now["t"] = run
        upto = int((mins.index <= run).sum())
        r = client.post("/v1/readings", json={"device_id": "SIM-01", "rows": lines[cursor:upto]},
                        headers={"Authorization": "Bearer t"})
        assert r.status_code == 200 and r.json()["rejected"] == 0
        cursor = upto
        with engine.begin() as conn:
            if d:
                jobs.nightly_score(conn, (start_local + pd.Timedelta(days=d - 1)).date(), TZ)
            jobs.daily_run(conn, run, TZ, "sim", lambda lat, lon, m, _r=run: icon_like_forecast(weather, _r))
    return start_local


def test_pilot_end_to_end(engine, tmp_path):
    run_pilot(engine)
    with engine.connect() as conn:
        n_plans = conn.execute(sa.select(sa.func.count()).select_from(db.plan)).scalar()
        statuses = set(conn.execute(sa.select(db.plan.c.status)).scalars())
        plan_days = set(conn.execute(sa.select(db.plan.c.for_date)).scalars())
        s = summary(conn, "K-01", lead=1)
        path = scoreboard.render(conn, tmp_path / "sb", synthetic=True)
    # 12 evenings → plans for 12 Jan … 23 Jan, except Sunday 17 Jan (the site's off day)
    assert n_plans == 11 and statuses == {"pending_review"}   # humans approve before sending
    assert all(d.weekday() != 6 for d in plan_days)
    assert set(s["logger_hidden"]) == {False, True}             # both phases scored
    seen = s[~s["logger_hidden"]].iloc[0]
    assert seen["mae_site"] < seen["mae_public"]                # synthetic: offset beats public
    html = path.read_text(encoding="utf-8")
    assert "Kitchen K-01" in html and "Synthetic demo data" in html


def test_learning_stops_in_hidden_phase(engine):
    start_local = run_pilot(engine, days=11, hide_after_days=7)
    with engine.connect() as conn:
        late = (start_local + pd.Timedelta(days=10, hours=16, minutes=30)).tz_convert("UTC")
        info = jobs.forecast_site(conn, "K-01", late, TZ)
    assert info["hidden_phase"] is True
    assert info["learn_hours"] <= 7 * 24


def test_sent_plan_is_never_overwritten(engine):
    start_local = run_pilot(engine, days=3)
    with engine.begin() as conn:
        last = conn.execute(sa.select(db.plan).order_by(db.plan.c.for_date.desc())).mappings().first()
        conn.execute(sa.update(db.plan).where(db.plan.c.id == last["id"]).values(status="sent"))
        run = (start_local + pd.Timedelta(days=2, hours=16, minutes=30)).tz_convert("UTC")
        assert jobs.create_plan(conn, "K-01", last["for_date"], run, TZ) is None
        still = conn.execute(sa.select(db.plan.c.status).where(db.plan.c.id == last["id"])).scalar()
    assert still == "sent"
