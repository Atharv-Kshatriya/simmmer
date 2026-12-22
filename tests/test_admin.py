import datetime as dt
import re

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from helpers import add_plan, add_site, settings
from simmmer import db
from simmmer.api import create_app

NOW = dt.datetime(2027, 3, 1, 11, 0)
TOKEN = "admin-token-for-tests-0123456789"


@pytest.fixture
def app_and_plan(engine, tmp_path):
    chart = tmp_path / "c.png"
    chart.write_bytes(b"\x89PNG fake")
    with engine.begin() as conn:
        add_site(conn)
        pid = add_plan(conn, status="pending_review", chart_path=str(chart))
    client = TestClient(create_app(engine, clock=lambda: NOW, settings=settings(tmp_path, admin_token=TOKEN)))
    return client, pid, engine


def login(client):
    r = client.post("/admin/login", data={"admin_token": TOKEN}, follow_redirects=False)
    assert r.status_code == 303
    page = client.get("/admin/").text
    return re.search(r'name="csrf" value="([0-9a-f]+)"', page).group(1)


def test_admin_disabled_without_token(engine, tmp_path):
    client = TestClient(create_app(engine, settings=settings(tmp_path)))
    assert client.get("/admin/").status_code == 404
    assert client.get("/admin/login").status_code == 404


def test_login_required_and_wrong_token(app_and_plan):
    client, pid, _ = app_and_plan
    r = client.get(f"/admin/plans/{pid}", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/admin/login"
    assert "Wrong token" in client.post("/admin/login", data={"admin_token": "nope"}).text


def test_lockout_after_repeated_failures(app_and_plan):
    client, _, _ = app_and_plan
    for _ in range(5):
        client.post("/admin/login", data={"admin_token": "nope"})
    assert "Too many attempts" in client.post("/admin/login", data={"admin_token": TOKEN}).text


def test_review_flow(app_and_plan):
    client, pid, engine = app_and_plan
    csrf = login(client)
    page = client.get("/admin/?date=2027-03-02").text
    assert "Kitchen K-01" in page and "Waiting for review" in page

    # Forms without the CSRF token are refused.
    assert client.post(f"/admin/plans/{pid}/approve", data={"csrf": "bad", "who": "AK"}).status_code == 403

    client.post(f"/admin/plans/{pid}/text", data={"csrf": csrf, "message_text": "Edited text"})
    r = client.post(f"/admin/plans/{pid}/approve", data={"csrf": csrf, "who": "AK"})
    assert "Approved." in r.text
    with engine.connect() as conn:
        p = conn.execute(sa.select(db.plan)).mappings().one()
    assert (p["status"], p["approved_by"], p["edited"], p["message_text"]) == ("approved", "AK", True, "Edited text")

    # Approved plans can no longer be edited.
    r = client.post(f"/admin/plans/{pid}/text", data={"csrf": csrf, "message_text": "late change"})
    assert "Only plans waiting for review" in r.text

    client.post(f"/admin/plans/{pid}/forwarded", data={"csrf": csrf, "kind": "plan", "who": "AK"})
    client.post(f"/admin/plans/{pid}/reply", data={"csrf": csrf, "phase": "pre", "value": "not_possible",
                                                   "reason": "rush order"})
    with engine.connect() as conn:
        assert conn.execute(sa.select(db.plan.c.status)).scalar() == "sent"
        assert conn.execute(sa.select(db.reply.c.reason)).scalar() == "rush order"


def test_approve_needs_initials_and_media_is_protected(app_and_plan):
    client, pid, _ = app_and_plan
    assert client.get(f"/admin/media/{pid}/chart", follow_redirects=False).status_code == 303
    csrf = login(client)
    assert "initials" in client.post(f"/admin/plans/{pid}/approve", data={"csrf": csrf, "who": " "}).text
    r = client.get(f"/admin/media/{pid}/chart")
    assert r.status_code == 200 and r.content.startswith(b"\x89PNG")
    assert client.get(f"/admin/media/{pid}/other").status_code == 404


def test_dashboard_shows_missing_plan_and_alerts(app_and_plan):
    client, _, engine = app_and_plan
    with engine.begin() as conn:
        conn.execute(sa.insert(db.device).values(device_id="SIM-02", token_hash="x", calibration={}))
        add_site(conn, "K-02")
        conn.execute(sa.insert(db.deployment).values(device_id="SIM-02", site_id="K-02",
                                                     start_ts=dt.datetime(2027, 2, 1)))
        conn.execute(sa.insert(db.alert).values(key="k", kind="silent", severity="warn",
                                                message="SIM-02 silent for 5 h", ts=NOW))
    login(client)
    page = client.get("/admin/?date=2027-03-02").text
    assert "No plan" in page and "K-02" in page and "SIM-02 silent for 5 h" in page


def test_browsers_get_a_page_and_tools_get_json(app_and_plan):
    client, pid, _ = app_and_plan
    html = {"accept": "text/html,application/xhtml+xml"}
    r = client.get("/nope", headers=html)
    assert r.status_code == 404 and "find that page" in r.text and 'href="/"' in r.text
    assert client.get("/nope").json() == {"detail": "Not Found"}
    assert client.get("/v1/nope", headers=html).json() == {"detail": "Not Found"}      # the loggers' side

    csrf = login(client)
    for path in ("/admin/?date=soon", "/admin/plans/999", "/admin/plans/x"):
        r = client.get(path, headers=html)
        assert r.status_code == 404 and "Open your plans" in r.text
    r = client.post(f"/admin/plans/{pid}/approve", data={"csrf": "bad", "who": "AK"}, headers=html)
    assert r.status_code == 403 and "Nothing was saved" in r.text
    r = client.get(f"/admin/plans/{pid}", headers=html)
    assert r.status_code == 200 and csrf in r.text
