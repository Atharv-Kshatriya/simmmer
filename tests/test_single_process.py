"""Hosting without a worker process or a lasting disk (SIMMMER_SINGLE_PROCESS=1)."""
import datetime as dt
import shutil
import threading
import uuid
from pathlib import Path

import pandas as pd
import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from helpers import TZ, add_plan, add_site, settings
from simmmer import config, db, jobs, messaging, scheduler
from simmmer.api import create_app
from simmmer.backup import copy_to_sqlite


def at(s):
    return pd.Timestamp(s, tz=TZ)


def run_from(engine, tmp_path, start, iterations=1):
    """Start the scheduler at ``start`` with a clock that only moves when it sleeps."""
    t = {"now": at(start)}

    def sleep(sec):
        t["now"] += pd.Timedelta(seconds=sec)
    scheduler.run_forever(engine, settings(tmp_path), clock=lambda: t["now"], sleep=sleep, max_iterations=iterations)


@pytest.fixture
def ran(monkeypatch):
    out = []
    monkeypatch.setattr(scheduler, "JOBS", {
        "daily": (scheduler.Spec("daily", "16:30"), lambda e, s, now: out.append(now.strftime("%d %H:%M")))})
    return out


def test_prev_run():
    S = scheduler.Spec
    assert scheduler.prev_run(S("daily", "16:30"), at("2027-03-01 16:30")) == at("2027-03-01 16:30")
    assert scheduler.prev_run(S("daily", "16:30"), at("2027-03-01 16:29")) == at("2027-02-28 16:30")
    assert scheduler.prev_run(S("hourly", 5), at("2027-03-01 17:04")) == at("2027-03-01 16:05")
    assert scheduler.prev_run(S("every", 30), at("2027-03-01 17:04")) == at("2027-03-01 17:00")


def test_missed_daily_job_is_caught_up_once(engine, tmp_path, ran):
    run_from(engine, tmp_path, "2027-03-01 17:10")      # server was down at 16:30
    assert ran == ["01 17:10"]
    run_from(engine, tmp_path, "2027-03-01 17:40")      # restarted again: already done
    assert ran == ["01 17:10"]


def test_daily_job_is_not_caught_up_when_too_late(engine, tmp_path, ran):
    run_from(engine, tmp_path, "2027-03-02 00:10")      # "tomorrow" would be the wrong day
    assert ran == []


def test_overlapping_servers_run_a_job_once_and_dead_claims_expire(engine):
    slot = at("2027-03-01 16:30")
    assert scheduler.claim(engine, "daily", slot, slot)
    assert not scheduler.claim(engine, "daily", slot, slot + pd.Timedelta(minutes=5))
    assert scheduler.claim(engine, "daily", slot, slot + pd.Timedelta(minutes=20))   # first one died


def test_failed_job_does_not_stop_the_loop(engine, tmp_path, monkeypatch):
    def boom(*a):
        raise RuntimeError("no network")
    monkeypatch.setattr(scheduler, "JOBS", {"daily": (scheduler.Spec("daily", "16:30"), boom)})
    run_from(engine, tmp_path, "2027-03-01 16:40", iterations=3)
    with engine.connect() as conn:
        assert conn.execute(sa.select(db.job_run.c.ok)).scalars().all() == [False]


def test_lost_chart_is_rebuilt_for_review_and_sending(engine, tmp_path):
    s = settings(tmp_path, admin_token="secret", channel="assisted")
    gone = str(tmp_path / "media" / "gone.png")
    with engine.begin() as conn:
        add_site(conn)
        pid = add_plan(conn, chart_path=gone)
    client = TestClient(create_app(engine, settings=s))
    client.post("/admin/login", data={"admin_token": "secret"})
    r = client.get(f"/admin/media/{pid}/chart")
    assert r.status_code == 200 and r.content.startswith(b"\x89PNG")

    shutil.rmtree(s.media_dir)                          # restart between review and sending
    with engine.begin() as conn:
        assert messaging.send_plan(conn, s, pid, dt.datetime(2027, 3, 1, 12))["ok"]
    assert list(Path(s.outbox_dir).rglob("*.png"))


def test_scoreboard_only_in_single_process_mode(engine, tmp_path):
    s = settings(tmp_path, scoreboard_dir=str(tmp_path / "sb"))
    assert TestClient(create_app(engine, settings=s)).get("/scoreboard").status_code == 404
    s = settings(tmp_path, scoreboard_dir=str(tmp_path / "sb"), single_process=True)
    r = TestClient(create_app(engine, settings=s)).get("/scoreboard")
    assert r.status_code == 200 and "<html" in r.text and "Content-Security-Policy" in r.headers


def test_healthz_fails_when_the_scheduler_has_died(engine, tmp_path):
    app = create_app(engine, settings=settings(tmp_path))
    client = TestClient(app)
    assert client.head("/healthz").status_code == 200
    dead = threading.Thread(target=lambda: None)
    dead.start()
    dead.join()
    app.state.scheduler = dead
    assert client.get("/healthz").status_code == 503


def test_hosted_database_urls_use_the_installed_driver():
    for u in ("postgres://u:p@h:5432/d", "postgresql://u:p@h:5432/d"):
        assert db.normalize_url(u) == "postgresql+psycopg://u:p@h:5432/d"
    assert db.normalize_url("sqlite:///x.db") == "sqlite:///x.db"


def test_env_file_can_be_chosen(tmp_path, monkeypatch):
    f = tmp_path / ".env.render"
    f.write_text("SIMMMER_QC_LOOKBACK_HOURS=6\nSIMMMER_SINGLE_PROCESS=1\n")
    monkeypatch.setenv("SIMMMER_ENV_FILE", str(f))
    monkeypatch.setenv("SIMMMER_QC_LOOKBACK_HOURS", "")     # restored after the test
    monkeypatch.setenv("SIMMMER_SINGLE_PROCESS", "")
    monkeypatch.delenv("SIMMMER_QC_LOOKBACK_HOURS")
    monkeypatch.delenv("SIMMMER_SINGLE_PROCESS")
    s = config.get_settings()
    assert s.qc_lookback_hours == 6 and s.single_process


def test_table_copy_backup_opens_in_simmmer(engine, tmp_path):
    with engine.begin() as conn:
        add_site(conn)
        add_plan(conn)
    copy_to_sqlite(str(engine.url), tmp_path / "copy.sqlite")
    with db.make_engine(f"sqlite:///{(tmp_path / 'copy.sqlite').as_posix()}").connect() as conn:
        assert jobs.get_site(conn, "K-01")["alias"] == "Kitchen K-01"
        assert conn.execute(sa.select(db.plan.c.detail)).scalar()["hottest"] == 33.2


def test_saving_many_rows_takes_few_round_trips(engine):
    t0 = dt.datetime(2027, 3, 1)
    rows = [{"site_id": "K-01", "hour_ts": t0 + dt.timedelta(hours=h), "wbgt": 30.0, "n": 60} for h in range(1200)]
    sent = []
    with engine.begin() as conn:
        add_site(conn)
        sa.event.listen(engine, "before_cursor_execute", lambda *a: sent.append(a[2]))
        assert db.insert_ignore(conn, db.reading_hourly, rows[:700] + rows[:10]) == 700    # repeats skipped
        db.upsert(conn, db.reading_hourly, rows + [{**rows[0], "wbgt": 33.0}])             # last one wins
        assert len(sent) == 5
        assert conn.execute(sa.select(sa.func.count()).select_from(db.reading_hourly)).scalar() == 1200
        assert conn.execute(sa.select(db.reading_hourly.c.wbgt).order_by(db.reading_hourly.c.hour_ts)).first()[0] == 33.0


def test_other_postgres_roles_see_and_change_nothing(engine):
    if engine.dialect.name != "postgresql":
        pytest.skip("PostgreSQL only")
    role = f"public_{uuid.uuid4().hex}"
    with engine.begin() as conn:
        add_site(conn)
    db.init_db(engine)                                   # safe to repeat
    with engine.connect() as conn, conn.begin() as tr:   # rolled back, role included
        schema = conn.execute(sa.text("SELECT current_schema()")).scalar()
        conn.execute(sa.text(f'CREATE ROLE "{role}"'))
        conn.execute(sa.text(f'GRANT USAGE ON SCHEMA "{schema}" TO "{role}"'))
        conn.execute(sa.text(f'GRANT ALL ON ALL TABLES IN SCHEMA "{schema}" TO "{role}"'))
        count = sa.select(sa.func.count()).select_from(db.site)
        assert conn.execute(count).scalar() == 1
        conn.execute(sa.text(f'SET LOCAL ROLE "{role}"'))
        assert conn.execute(count).scalar() == 0
        assert conn.execute(sa.update(db.site).values(alias="x")).rowcount == 0
        tr.rollback()
