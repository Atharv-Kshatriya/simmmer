"""Tests for enhanced scoreboard logger graphs, supervisor accept/deny + choices,
WhatsApp worker pilot dispatch, and site-specific heat relief suggestions."""
import datetime as dt
import re

import pandas as pd
import sqlalchemy as sa
from fastapi.testclient import TestClient

from helpers import add_plan, add_site, log_in, settings
from simmmer import db, plan as plan_mod, relief, scoreboard, web, worker_pilot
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
    # Privacy & CSP check: no inline scripts or handlers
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

    # Consent required to enroll pilot worker
    r = client.post("/admin/workers", data={
        "csrf": csrf, "site_id": "K-01", "worker_code": "W-01", "phone": "9812345678",
    })
    assert "consent" in r.text.lower()

    # Enroll two workers in different rotation groups
    for code, name, role, grp, phone in (
        ("W-01", "Raju", "cooking", "A", "9812345678"),
        ("W-02", "Meena", "prep", "B", "9876543210"),
    ):
        res = client.post("/admin/workers", data={
            "csrf": csrf, "site_id": "K-01", "worker_code": code, "display_name": name,
            "station_role": role, "rotation_group": grp, "language": "en",
            "phone": phone, "consent": "1",
        })
        assert f"Worker {code} enrolled" in res.text

    # Deny plan with deadline reason -> shows suggested alternatives
    denied = client.post(f"/admin/plans/{pid}/supervisor-deny", data={
        "csrf": csrf, "deny_reason": "deadline", "note": "wedding catering rush",
    })
    assert "Suggested new plans" in denied.text
    assert "Staggered fixed-deadline plan" in denied.text

    # Apply custom choice & accept immediately -> dispatches to both workers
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

    # Check outbox files written for each worker
    worker_outbox = tmp_path / "outbox" / "2027-03-02" / "K-01" / "workers"
    assert (worker_outbox / "W-01.txt").is_file()
    assert (worker_outbox / "W-02.txt").is_file()

    # Verify CSP / no inline JS on all new pages
    for path in (f"/admin/plans/{pid}", "/admin/workers", "/admin/relief", "/admin/relief?site=K-01&deadline=1"):
        page = client.get(path)
        assert page.status_code == 200
        assert page.headers["content-security-policy"] == web.CSP
        assert not re.search(r"<script(?![^>]*\ssrc=)|\son\w+=|{{|{%", page.text)

    # Mark all worker messages sent
    sent = client.post(f"/admin/plans/{pid}/dispatches/mark-all-sent", data={"csrf": csrf})
    assert "Marked 2 worker message(s) as sent" in sent.text

    # Remove worker wipes number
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
