import datetime as dt
import json

import numpy as np
import pandas as pd
import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from helpers import TZ, add_site, settings
from simmmer import db, jobs, scheduler
from simmmer.alerts import raise_alert
from simmmer.api import create_app, hash_token
from simmmer.backup import backup
from simmmer.calibration import calibrate, calibration_table
from simmmer.health import check
from simmmer.simulate import Weather, icon_like_forecast
from simmmer.wbgt import wbgt


# ----------------------------------------------------------------------------- correction model

def synthetic_training(days=120):
    """Forecasts with a known, hour-dependent error that a model can learn."""
    idx = pd.date_range("2026-03-01", periods=24 * days, freq="h", tz="UTC")
    rng = np.random.default_rng(0)
    local_h = idx.tz_convert(TZ).hour
    truth_t = 30 + 6 * np.sin((local_h - 9) / 24 * 2 * np.pi) + rng.normal(0, 1, len(idx))
    truth_td = 15 + rng.normal(0, 1, len(idx))
    obs = pd.DataFrame({"t": truth_t, "td": truth_td}, index=idx)
    frames = []
    for lead in (1, 2, 3, 4, 5):
        bias_t = -2.0 + 1.5 * (local_h >= 12) + 0.2 * lead
        f = pd.DataFrame({
            "temperature_2m": truth_t - bias_t + rng.normal(0, 0.5 * lead, len(idx)),
            "dew_point_2m": truth_td - 1.5 + rng.normal(0, 0.5, len(idx)),
            "relative_humidity_2m": 40.0, "wind_speed_10m": 8.0, "shortwave_radiation": 300.0,
            "cloud_cover": 20.0}, index=idx)
        f["lead_d"] = lead
        frames.append(f)
    return pd.concat(frames), obs


def test_correction_learns_and_serves(tmp_path):
    pytest.importorskip("lightgbm")
    from simmmer.correction import LightGBMCorrector, train
    fc, obs = synthetic_training()
    meta = train(fc, obs, TZ, tmp_path / "m", "icon_global", rounds=200)
    for key in ("t", "td"):
        assert meta["metrics"][key]["corrected_mae"] < 0.7 * meta["metrics"][key]["raw_mae"]
    corr = LightGBMCorrector(tmp_path / "m", expected_model_id="icon_global")
    raw = fc[fc["lead_d"] == 1].iloc[:48].drop(columns="lead_d")
    t, td = corr.correct(raw, raw.index[0] - pd.Timedelta(hours=12))
    assert t.shape == (48,) and np.isfinite(t).all()
    with pytest.raises(ValueError, match="must match"):
        LightGBMCorrector(tmp_path / "m", expected_model_id="icon_seamless")


def test_training_refuses_too_little_data(tmp_path):
    pytest.importorskip("lightgbm")
    from simmmer.correction import train
    fc, obs = synthetic_training(days=10)
    with pytest.raises(ValueError, match="at least 500"):
        train(fc.iloc[:100], obs, TZ, tmp_path, "icon_global")


# ----------------------------------------------------------------------------- calibration

def test_calibration_recovers_k_c_and_stores_leave_one_out_error(engine, tmp_path):
    rng = np.random.default_rng(1)
    idx = pd.date_range("2027-02-01 10:00", periods=6 * 60, freq="min", tz=TZ)
    ta = 30 + 4 * np.sin(np.arange(len(idx)) / 60)
    rh = 45 + 5 * np.cos(np.arange(len(idx)) / 90)
    tg = ta + 6 + 2 * np.sin(np.arange(len(idx)) / 40)
    ref = wbgt(ta, rh, tg, True, k=0.1, c=0.6)
    with engine.begin() as conn:
        for dev, offset in (("SIM-01", 0.0), ("SIM-02", 0.2), ("SIM-03", -0.1)):
            conn.execute(sa.insert(db.device).values(device_id=dev, token_hash="x", calibration={}))
            db.insert_ignore(conn, db.reading_raw, [
                {"device_id": dev, "ts_utc": db.to_utc_naive(t), "ta": float(a + offset + rng.normal(0, .05)),
                 "rh": float(h), "tg": float(g + rng.normal(0, .05))}
                for t, a, h, g in zip(idx, ta, rh, tg)])
    pd.DataFrame({"ts_local": idx[::15].tz_localize(None).astype(str), "wbgt_ref": ref[::15]}).to_csv(
        tmp_path / "ref.csv", index=False)
    with engine.begin() as conn:
        rep = calibrate(conn, tmp_path / "ref.csv", ["SIM-01", "SIM-02", "SIM-03", "SIM-09"], TZ,
                        reference_name="test meter")
        table = calibration_table(conn)
    assert abs(rep["k"] - 0.1) < 0.05 and abs(rep["c"] - 0.6) < 0.4
    assert rep["skipped"] == ["SIM-09"]
    assert all(d["pass"] and d["loo_valid"] for d in rep["devices"])
    assert {t["device_id"] for t in table} == {"SIM-01", "SIM-02", "SIM-03"}


# ----------------------------------------------------------------------------- health and alerts

def deployed(engine, last_seen, vbat=3.9):
    with engine.begin() as conn:
        add_site(conn)
        conn.execute(sa.insert(db.device).values(device_id="SIM-01", token_hash="x", calibration={}))
        conn.execute(sa.insert(db.deployment).values(device_id="SIM-01", site_id="K-01",
                                                     start_ts=dt.datetime(2027, 2, 1)))
        if last_seen:
            conn.execute(sa.insert(db.reading_raw).values(device_id="SIM-01", ts_utc=last_seen, ta=30,
                                                          rh=40, tg=35, vbat=vbat))


def test_silent_and_low_battery_alerts_are_deduplicated(engine):
    now = dt.datetime(2027, 3, 1, 12)
    deployed(engine, now - dt.timedelta(hours=5), vbat=3.4)
    with engine.begin() as conn:
        assert sorted(check(conn, now, TZ)) == ["battery:SIM-01", "silent:SIM-01"]
        assert check(conn, now + dt.timedelta(minutes=30), TZ) == []      # same problem: no repeat
        assert check(conn, now + dt.timedelta(hours=7), TZ) != []         # still open after 6 h


def test_healthy_logger_raises_nothing(engine):
    now = dt.datetime(2027, 3, 1, 12)
    deployed(engine, now - dt.timedelta(minutes=10))
    with engine.begin() as conn:
        assert check(conn, now, TZ) == []


# ----------------------------------------------------------------------------- jobs

def test_fetch_failure_falls_back_to_recent_run(engine):
    weather = Weather(seed=1)
    run1 = pd.Timestamp("2027-03-01 11:00", tz="UTC")
    run2 = run1 + pd.Timedelta(days=1)
    with engine.begin() as conn:
        add_site(conn)
        assert jobs.fetch_area(conn, "K-01", run1, "m", lambda *a: icon_like_forecast(weather, run1)) is not None

        def broken(*a):
            raise ConnectionError("network down")
        used = jobs.fetch_area(conn, "K-01", run2, "m", broken)
        assert used == db.to_utc_naive(run1)
        info = jobs.forecast_site(conn, "K-01", run2, TZ, area_run_ts=used)
        assert info["hours_forecast"] > 24
        assert "network down" in conn.execute(sa.select(db.alert.c.message)).scalar()
        ver = conn.execute(sa.select(db.site_forecast.c.model_ver)
                           .where(db.site_forecast.c.issued_ts == db.to_utc_naive(run2))).first()[0]
        assert "stale" in ver


def test_no_plan_on_closed_days(engine):
    with engine.begin() as conn:
        add_site(conn)
        conn.execute(sa.insert(db.closure).values(site_id="K-01", day=dt.date(2027, 3, 3), reason="Holi"))
        assert not jobs.is_working_day(conn, "K-01", dt.date(2027, 3, 3))   # holiday
        assert not jobs.is_working_day(conn, "K-01", dt.date(2027, 3, 7))   # Sunday off day
        assert jobs.is_working_day(conn, "K-01", dt.date(2027, 3, 4))
        assert jobs.create_plan(conn, "K-01", dt.date(2027, 3, 3), "2027-03-02T11:00", TZ) is None


def test_scheduler_next_run():
    t = pd.Timestamp("2027-03-01 16:45", tz=TZ)
    assert scheduler.next_run(scheduler.Spec("daily", "16:30"), t) == pd.Timestamp("2027-03-02 16:30", tz=TZ)
    assert scheduler.next_run(scheduler.Spec("daily", "18:00"), t) == pd.Timestamp("2027-03-01 18:00", tz=TZ)
    assert scheduler.next_run(scheduler.Spec("hourly", 5), t) == pd.Timestamp("2027-03-01 17:05", tz=TZ)
    assert scheduler.next_run(scheduler.Spec("every", 30), t) == pd.Timestamp("2027-03-01 17:00", tz=TZ)


def test_failed_job_raises_alert(engine, tmp_path, monkeypatch):
    def boom(*a):
        raise RuntimeError("disk full")
    monkeypatch.setitem(scheduler.JOBS, "health", (scheduler.Spec("every", 30), boom))
    with pytest.raises(RuntimeError):
        scheduler.run_job("health", engine, settings(tmp_path), pd.Timestamp("2027-03-01", tz="UTC"))
    with engine.connect() as conn:
        assert "disk full" in conn.execute(sa.select(db.alert.c.message)).scalar()


def test_worker_loop_runs_due_jobs(engine, tmp_path, monkeypatch):
    ran = []
    monkeypatch.setattr(scheduler, "JOBS", {"tick": (scheduler.Spec("every", 30),
                                                     lambda e, s, now: ran.append(now))})
    t = {"now": pd.Timestamp("2027-03-01 10:29:59", tz=TZ)}

    def sleep(sec):
        t["now"] += pd.Timedelta(seconds=sec)
    scheduler.run_forever(engine, settings(tmp_path), clock=lambda: t["now"], sleep=sleep, max_iterations=10)
    assert len(ran) == 1


def test_backup_sqlite(tmp_path):
    from simmmer.db import make_engine, init_db
    url = f"sqlite:///{(tmp_path / 'live.db').as_posix()}"
    init_db(make_engine(url))
    out = backup(url, tmp_path / "bk", keep_days=14)
    assert out.name.endswith(".sqlite.gz") and out.stat().st_size > 100


def test_ingest_rate_limit(engine, tmp_path):
    with engine.begin() as conn:
        conn.execute(sa.insert(db.device).values(device_id="SIM-01", token_hash=hash_token("t"), calibration={}))
    s = settings(tmp_path, ingest_max_per_minute=3)
    client = TestClient(create_app(engine, clock=lambda: dt.datetime(2027, 3, 1, tzinfo=dt.timezone.utc), settings=s))
    codes = [client.post("/v1/readings", json={"device_id": "SIM-01", "rows": []},
                         headers={"Authorization": "Bearer t"}).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]
