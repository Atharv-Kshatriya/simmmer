"""The firmware's golden rows and upload body (firmware/test/golden/) must be accepted by the
server. The firmware's own tests check it produces exactly these bytes, so a change on either
side that breaks the other fails a test."""
import datetime as dt
import json
from pathlib import Path

import sqlalchemy as sa
from fastapi.testclient import TestClient

from simmmer import db
from simmmer.api import create_app, hash_token, parse_rows

GOLDEN = Path(__file__).resolve().parents[1] / "firmware" / "test" / "golden"
NOW = dt.datetime(2028, 3, 1, tzinfo=dt.timezone.utc)


def test_golden_rows_parse():
    rows = (GOLDEN / "rows.txt").read_text(encoding="utf-8").splitlines()
    records, rejected = parse_rows("SIM-01", rows, db.to_utc_naive(NOW))
    assert rejected == 0 and len(records) == 3
    first, sht_failed, sim = records
    assert first["ts_utc"] == dt.datetime(2027, 1, 12, 4, 30) and first["seq"] == 1234
    assert (first["ta"], first["rh"], first["tg"], first["vbat"]) == (31.25, 45.1, 36.8, 3.95)
    assert sht_failed["ta"] is None and sht_failed["rh"] is None and sht_failed["tg"] == 36.75
    assert sim["tg"] is None and sim["fw"] == "1.0.0-sim" and sim["ts_utc"] == dt.datetime(2028, 2, 29, 23, 59, 59)


def test_golden_body_is_accepted_and_resend_is_harmless(engine):
    with engine.begin() as conn:
        conn.execute(sa.insert(db.device).values(device_id="SIM-01", token_hash=hash_token("tok"), calibration={}))
    client = TestClient(create_app(engine, clock=lambda: NOW))
    body = (GOLDEN / "body.json").read_bytes()
    headers = {"Authorization": "Bearer tok", "Content-Type": "application/json"}
    r = client.post("/v1/readings", content=body, headers=headers)
    assert r.status_code == 200 and r.json()["accepted"] == 3 and r.json()["rejected"] == 0
    again = client.post("/v1/readings", content=body, headers=headers).json()
    assert again["accepted"] == 0 and again["duplicates"] == 3       # firmware retries are safe
    assert json.loads(body)["device_id"] == "SIM-01"


def test_unsynced_clock_rows_are_rejected():
    # What the firmware would send if it ignored an unset DS3231 (it writes these to
    # /unsynced.csv instead of the upload queue).
    row = "SIM-01,5,2000-01-01T00:05:00Z,30.00,40.0,35.00,3.90,1.0.0"
    assert parse_rows("SIM-01", [row], db.to_utc_naive(NOW)) == ([], 1)
