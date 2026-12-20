import datetime as dt

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from simmmer import db
from simmmer.api import create_app, hash_token

NOW = dt.datetime(2027, 1, 20, 12, 0, tzinfo=dt.timezone.utc)
TOKEN = "test-token-123"


@pytest.fixture
def client(engine):
    with engine.begin() as conn:
        conn.execute(sa.insert(db.device).values(device_id="SIM-01", token_hash=hash_token(TOKEN),
                                                 calibration={}))
    return TestClient(create_app(engine, clock=lambda: NOW))


def row(ts="2027-01-20T11:00:00Z", dev="SIM-01", seq=1):
    return f"{dev},{seq},{ts},29.10,45.0,33.20,3.98,1.0.0"


def post(client, rows, token=TOKEN, dev="SIM-01"):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return client.post("/v1/readings", json={"device_id": dev, "rows": rows}, headers=headers)


def test_missing_token_is_401(client):
    assert post(client, [row()], token=None).status_code == 401


def test_wrong_token_is_403(client):
    assert post(client, [row()], token="nope").status_code == 403


def test_unknown_device_is_403(client):
    assert post(client, [row(dev="SIM-99")], dev="SIM-99").status_code == 403


def test_ingest_is_idempotent(client, engine):
    r1 = post(client, [row(seq=1), row("2027-01-20T11:01:00Z", seq=2)])
    assert r1.status_code == 200 and r1.json()["accepted"] == 2
    r2 = post(client, [row(seq=1), row("2027-01-20T11:01:00Z", seq=2)])
    assert r2.json() == {**r2.json(), "accepted": 0, "duplicates": 2}
    with engine.connect() as conn:
        assert conn.execute(sa.select(sa.func.count()).select_from(db.reading_raw)).scalar() == 2


def test_rejects_future_unsynced_and_malformed_rows(client):
    rows = [row("2027-01-20T13:00:00Z"),           # 1 h in the future
            row("2000-01-01T00:05:00Z"),           # RTC never synced
            "SIM-01,garbage",                      # wrong shape
            row(dev="SIM-02"),                     # row for another device
            row()]                                 # good
    j = post(client, rows).json()
    assert j["accepted"] == 1 and j["rejected"] == 4


def test_nan_values_are_stored_as_null(client, engine):
    post(client, ["SIM-01,5,2027-01-20T11:30:00Z,nan,45.0,33.20,3.98,1.0.0"])
    with engine.connect() as conn:
        ta = conn.execute(sa.select(db.reading_raw.c.ta)).scalar()
    assert ta is None


def test_status_endpoint_disabled_without_admin_token(client, monkeypatch):
    monkeypatch.delenv("SIMMMER_ADMIN_TOKEN", raising=False)
    assert client.get("/v1/devices/SIM-01/status").status_code == 404
