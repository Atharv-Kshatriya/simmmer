"""Team alerts: stored in the database, shown in the review screen, optionally pushed to a chat
webhook. The same problem raises one alert per dedupe window, not one every half hour."""
from __future__ import annotations

import datetime as dt
import logging

import requests
import sqlalchemy as sa
from sqlalchemy.engine import Connection

from . import db
from .config import get_settings

log = logging.getLogger("simmmer.alerts")
DEDUPE_HOURS = 6


def raise_alert(conn: Connection, key: str, kind: str, message: str, now, *,
                severity: str = "warn", site_id: str | None = None,
                device_id: str | None = None, dedupe_hours: float = DEDUPE_HOURS,
                notify: bool = True) -> bool:
    """Store an alert unless the same key is still open and recent. Returns True if new."""
    now = db.to_utc_naive(now)
    recent = conn.execute(
        sa.select(db.alert.c.id).where(db.alert.c.key == key)
        .where(db.alert.c.ack_ts.is_(None))
        .where(db.alert.c.ts > now - dt.timedelta(hours=dedupe_hours))
    ).first()
    if recent:
        return False
    conn.execute(sa.insert(db.alert).values(key=key, kind=kind, severity=severity, site_id=site_id,
                                            device_id=device_id, message=message, ts=now))
    log.warning("alert %s: %s", key, message)
    if notify:
        _push(f"[Simmmer {severity}] {message}")
    return True


def _push(text: str) -> None:
    url = get_settings().alert_webhook_url
    if not url:
        return
    try:
        requests.post(url, json={"text": text, "content": text}, timeout=10)
    except requests.RequestException as e:  # alerting must never break a job
        log.error("alert webhook failed: %s", e)


def open_alerts(conn: Connection, limit: int = 100) -> list[dict]:
    rows = conn.execute(sa.select(db.alert).where(db.alert.c.ack_ts.is_(None))
                        .order_by(db.alert.c.ts.desc()).limit(limit)).mappings().all()
    return [dict(r) for r in rows]


def acknowledge(conn: Connection, alert_id: int, who: str, now) -> None:
    conn.execute(sa.update(db.alert).where(db.alert.c.id == alert_id)
                 .values(ack_ts=db.to_utc_naive(now), ack_by=who[:40]))
