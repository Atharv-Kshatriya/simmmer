"""Tests for enhanced scoreboard logger graphs, supervisor accept/deny + choices,
WhatsApp worker pilot dispatch, site-specific heat relief suggestions, and supervisor portal."""
import datetime as dt
import re

import pandas as pd
import sqlalchemy as sa
from fastapi.testclient import TestClient

from helpers import add_plan, add_site, log_in, settings
from simmmer import db, plan as plan_mod, relief, scoreboard, web
from simmmer.api import create_app

NOW = dt.datetime(2027, 3, 1, 11, 0)
TOKEN = "admin-token-for-tests-0123456789"


def _seed_logger_data(engine):
    with engine.begin() as conn:
        add_site(conn, "K-01")
        conn.execute(sa.insert(db.device).values(device_id="SIM-01", token_hash="x", calibration={}))
        conn.execute(sa.insert(db.deployment).values(
            device_id="SIM-01", site_id="K-01", start_ts=dt.datetime(2027, 2, 1)
        ))
        start = dt.datetime(2027, 2, 25, 0, 0)
        for i in range(48):
            ts = start + dt.timedelta(hours=i)
            hour = ts.hour
            ta = 28.0 + (6.0 if 10 <= hour <= 16 else 1.0)
            tg = ta + (4.5 if 10 <= hour <= 16 else 0.5)
            rh = 62.0 if 10 <= hour <= 16 else 70.0
            tnwb = ta - 3.0
            wbgt = 0.7 * tnwb + 0.3 * tg
            conn.execute(sa.insert(db.reading_hourly).values(
                site_id="K-01", hour_ts=ts, ta=ta, rh=rh, tg=tg, tg_max=tg + 1.0,
                tpwb=tnwb - 0.5, tnwb=tnwb, wbgt=wbgt, wbgt_max=wbgt + 0.8, n=58, qc="ok",
            ))
            conn.execute(sa.insert(db.reading_raw).values(
                device_id="SIM-01", ts_utc=ts, seq=i, ta=ta, rh=rh, tg=tg,
                vbat=3.95 - i * 0.002, fw="1.0", received_at=ts,
            ))
        for d in range(5):
            day = dt.date(2027, 2, 23 + d)
            conn.execute(sa.insert(db.score).values(
                site_id="K-01", day=day, lead_d=1, fc_p50_max=32.0 + d * 0.2, fc_p80_max=33.0,
                obs_max=32.3, public_max=27.5, abs_err=0.4, public_abs_err=4.8,
                high_fc=True, high_obs=True, logger_hidden=(d >= 3),
            ))


def test_scoreboard_renders_logger_graphs_and_kpis(engine, tmp_path):
    _seed_logger_data(engine)
    with engine.connect() as conn:
        out = scoreboard.render(conn, tmp_path / "sb", synthetic=True)
    html = out.read_text("utf-8")
    assert "Data received from the logger" in html
    assert "Hourly heat readings from logger" in html
    assert "Average WBGT by hour of day" in html
    assert "Humidity &amp; radiant heat gap" in html
    assert "Logger reporting health" in html
    assert "Daily forecast bias" in html
    assert "kpi-strip" in html
    assert not re.search(r"<script(?![^>]*\ssrc=)|\son\w+=|{{|{%", html)


def test_supervisor_choices_keep_shift_length_and_tailor_alternatives():
    day = pd.Timestamp("2027-03-02", tz="Asia/Kolkata")
    hourly = [
        (day + pd.Timedelta(hours=h), "high" if 12 <= h <= 15 else ("caution" if 10 <= h <= 16 else "normal"),
         33.5 if 12 <= h <= 15 else (30.0 if 10 <= h <= 16 else 26.5))
        for h in range(9, 18)
    ]
    th = {"caution": 29.0, "high": 32.0}
    alts_deadline = plan_mod.suggest_alternatives(hourly, "09:00", "18:00", th, "kitchen", deny_reason="deadline")
    assert len(alts_deadline) == 3
    assert alts_deadline[0]["mode"] == "deadline_locked"
    assert all(a["shift_hours"] == 9 and a["do_no_harm_ok"] for a in alts_deadline)

    custom = plan_mod.build_custom_plan(
        hourly, "09:00", "18:00", th, "bakery",
        {"mode": "early_start", "shift_offset_h": -2, "break_style": "staggered_15", "rotation_groups": 3},
        alias="Bakery B-01", for_date=day,
    )
    assert custom["shift_start"] == "07:00" and custom["shift_end"] == "16:00"
    assert custom["shift_hours"] == 9
    assert len(custom["slots"]) == 9
    assert "3 rotating crews" in custom["message_text"]


def test_supervisor_accept_deny_and_whatsapp_worker_pilot(engine, tmp_path):
    with engine.begin() as conn:
        add_site(conn, "K-01")
        pid = add_plan(conn, site_id="K-01", status="pending_review")

    client = TestClient(create_app(engine, clock=lambda: NOW, settings=settings(tmp_path, admin_token=TOKEN)))
    csrf = log_in(client, TOKEN)

    r = client.post("/admin/workers", data={
        "csrf": csrf, "site_id": "K-01", "worker_code": "W-01", "phone": "9812345678",
    })
    assert "consent" in r.text.lower()

    for code, name, role, grp, ss, se, phone in (
        ("W-01", "Raju", "cooking", "A", "06:00", "14:00", "9812345678"),
        ("W-02", "Meena", "prep", "B", "09:00", "18:00", "9876543210"),
    ):
        res = client.post("/admin/workers", data={
            "csrf": csrf, "site_id": "K-01", "worker_code": code, "display_name": name,
            "station_role": role, "rotation_group": grp, "shift_start": ss, "shift_end": se,
            "language": "en", "phone": phone, "consent": "1",
        })
        assert f"Worker {code} enrolled" in res.text

    denied = client.post(f"/admin/plans/{pid}/supervisor-deny", data={
        "csrf": csrf, "deny_reason": "deadline", "note": "wedding catering rush",
    })
    assert "Suggested new plans" in denied.text
    assert "Staggered fixed-deadline plan" in denied.text

    applied = client.post(f"/admin/plans/{pid}/apply-choice", data={
        "csrf": csrf, "mode": "deadline_locked", "shift_offset_h": "0",
        "heavy_pref": "fixed_window", "break_style": "staggered_15",
        "rotation_groups": "3", "accept_now": "1",
    })
    assert "2 worker plan(s) prepared" in applied.text
    assert "https://wa.me/919812345678?text=" in applied.text
    assert "https://wa.me/919876543210?text=" in applied.text
    assert "Raju" in applied.text and "Meena" in applied.text
    assert "Group A" in applied.text and "Group B" in applied.text

    worker_outbox = tmp_path / "outbox" / "2027-03-02" / "K-01" / "workers"
    assert (worker_outbox / "W-01.txt").is_file()
    assert (worker_outbox / "W-02.txt").is_file()

    for path in (f"/admin/plans/{pid}", "/admin/workers", "/admin/relief", "/admin/relief?site=K-01&deadline=1"):
        page = client.get(path)
        assert page.status_code == 200
        assert page.headers["content-security-policy"] == web.CSP
        assert not re.search(r"<script(?![^>]*\ssrc=)|\son\w+=|{{|{%", page.text)

    sent = client.post(f"/admin/plans/{pid}/dispatches/mark-all-sent", data={"csrf": csrf})
    assert "Marked 2 worker message(s) as sent" in sent.text

    with engine.connect() as conn:
        wid = conn.execute(sa.select(db.pilot_worker.c.id).where(db.pilot_worker.c.worker_code == "W-01")).scalar()
    rm = client.post(f"/admin/workers/{wid}/remove", data={"csrf": csrf})
    assert "wiped" in rm.text.lower()
    with engine.connect() as conn:
        row = conn.execute(sa.select(db.pilot_worker).where(db.pilot_worker.c.id == wid)).mappings().one()
        assert row["active"] is False and row["phone_enc"] == ""


def test_relief_guide_covers_all_site_types():
    for st in relief.SITE_TYPES:
        g = relief.get_relief_guide(st, "high", deadline_locked=True)
        assert g["fixed_deadline"] and g["engineering"] and g["recovery"]
        assert g["deadline_locked"] is True


def test_supervisor_portal_auth_future_plans_workers_and_landing_whatsapp(engine, tmp_path):
    client = TestClient(create_app(engine, clock=lambda: NOW, settings=settings(tmp_path, single_process=True)))

    # Landing page showcases WhatsApp messaging with image and links to supervisor portal
    home = client.get("/")
    assert home.status_code == 200
    assert "whatsapp.webp" in home.text
    assert "/portal/login" in home.text
    assert "WhatsApp" in home.text

    # Signup with workplace email + site info auto-loads shared simulated logger data & 5 future plans
    resp = client.post("/portal/signup", data={
        "supervisor_name": "Rajesh Patel",
        "email": "rajesh@sunrisekitchen.in",
        "password": "secretpassword",
        "site_type": "kitchen",
        "workplace_name": "Sunrise Kitchen",
        "city": "Ahmedabad",
        "shift_start": "09:00",
        "shift_end": "18:00",
    })
    assert resp.status_code == 200
    assert "Welcome, Rajesh Patel" in resp.text
    assert "fix 24 h ahead" in resp.text.lower()
    assert "5-day model view" in resp.text.lower()
    assert "Live logger data (demo feed)" in resp.text

    csrf = re.search(r'name="csrf" value="([0-9a-f]+)"', resp.text).group(1)

    # Add workers with distinct regular shift hours
    w1 = client.post("/portal/workers", data={
        "csrf": csrf, "display_name": "Raju", "worker_code": "W-10",
        "phone": "9812345678", "shift_start": "06:00", "shift_end": "14:00",
        "station_role": "cooking", "rotation_group": "A", "consent": "1",
    })
    assert "06:00–14:00" in w1.text
    w2 = client.post("/portal/workers", data={
        "csrf": csrf, "display_name": "Meena", "worker_code": "W-11",
        "phone": "9876543210", "shift_start": "13:00", "shift_end": "21:00",
        "station_role": "prep", "rotation_group": "B", "consent": "1",
    })
    assert "13:00–21:00" in w2.text

    # Accept tomorrow's plan -> generates shift-wise WhatsApp plans for both workers
    with engine.connect() as conn:
        pid = conn.execute(sa.select(db.plan.c.id).order_by(db.plan.c.for_date.asc()).limit(1)).scalar()
    acc = client.post(f"/portal/plans/{pid}/accept", data={"csrf": csrf, "back": "plan"})
    assert "2 individualized worker plan(s) ready" in acc.text
    assert "06:00–14:00" in acc.text
    assert "13:00–21:00" in acc.text
    assert "24 hours before your shift" in acc.text
    assert "https://wa.me/919812345678?text=" in acc.text

    # Verify CSP & no inline JS on all portal pages
    for path in ("/portal/", f"/portal/plans/{pid}", "/portal/workers", "/portal/safety"):
        page = client.get(path)
        assert page.status_code == 200
        assert page.headers["content-security-policy"] == web.CSP
        assert not re.search(r"<script(?![^>]*\ssrc=)|\son\w+=|{{|{%", page.text)

    # Logout and test Google demo sign-in
    client.post("/portal/logout", data={"csrf": csrf})
    g = client.post("/portal/google/demo", data={
        "email": "bakery.demo@gmail.com", "supervisor_name": "Anita",
        "site_type": "bakery", "workplace_name": "Morning Bakery", "city": "Surat",
    })
    assert g.status_code == 200
    assert "Welcome, Anita" in g.text
    assert "Morning Bakery" in g.text
