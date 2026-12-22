"""Shared test helpers: a small site with one approved plan, and settings for tests."""
import dataclasses
import datetime as dt
import re

import pandas as pd
import sqlalchemy as sa

from simmmer import db
from simmmer.config import get_settings
from simmmer.contacts import generate_key

TZ = "Asia/Kolkata"
KEY = generate_key()


def settings(tmp_path, **kw):
    base = get_settings()
    return dataclasses.replace(base, tz=TZ, contact_key=KEY, media_dir=str(tmp_path / "media"),
                               outbox_dir=str(tmp_path / "outbox"), voice_dir=str(tmp_path / "voice"),
                               admin_token=kw.pop("admin_token", None), alert_webhook_url=None, **kw)


def add_site(conn, site_id="K-01", lang="en", off_days="6"):
    conn.execute(sa.insert(db.site).values(
        site_id=site_id, alias=f"Kitchen {site_id}", city="Ahmedabad", site_type="kitchen", indoor=True,
        lat=23.0, lon=72.6, language=lang, shift_start="09:00", shift_end="18:00", off_days=off_days))


def add_plan(conn, site_id="K-01", for_date=dt.date(2027, 3, 2), status="approved", lang="en",
             chart_path=None, voice_path=None):
    w0 = pd.Timestamp(f"{for_date} 12:30", tz=TZ)
    detail = {"window": [w0.isoformat(), (w0 + pd.Timedelta(hours=3)).isoformat()], "hottest": 33.2,
              "hottest_ts": (w0 + pd.Timedelta(hours=1)).isoformat(),
              "hourly": [[(w0 + pd.Timedelta(hours=h)).isoformat(), "high", 32.5] for h in range(3)]}
    return conn.execute(sa.insert(db.plan).values(
        site_id=site_id, for_date=for_date, issued_ts=dt.datetime(2027, 3, 1, 11), level_max="high",
        hot_window="x", lines=["heavy_before", "rest_high", "water"], detail=detail, language=lang,
        message_text="Heat plan for tomorrow\nKitchen\n\nHigh heat, 12:30 PM–3:30 PM\n• Heavy work before 12:30 PM",
        status=status, edited=False, chart_path=chart_path, voice_path=voice_path)).inserted_primary_key[0]


PASSWORD = "copper kettle on tiles"


def log_in(client, token, username="asha", name="Asha Rao"):
    """Create the owner with the team token (first call only) and log in. Returns the CSRF token."""
    client.post("/admin/setup", data={"admin_token": token, "name": name, "username": username, "password": PASSWORD})
    page = client.get("/admin/").text
    return re.search(r'name="csrf" value="([0-9a-f]+)"', page).group(1)
