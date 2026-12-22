"""In-process scheduler, on the sites' local clock. Runs as ``simmmer worker``, or as a thread
inside ``simmmer serve`` when ``SIMMMER_SINGLE_PROCESS=1``.

| Job        | When (local)      | What |
|------------|-------------------|------|
| hourly_qc  | every hour at :05 | raw minutes → hourly WBGT |
| daily      | 16:30             | ICON fetch → correction → site forecast → draft plans + media |
| send       | 18:00             | send approved plans for tomorrow |
| post_shift | every 30 min      | after each shift: "could the plan be followed?" |
| score      | 01:00             | score yesterday, rebuild the public scoreboard |
| backup     | 02:30             | database backup with retention |
| health     | every 30 min      | silent loggers, battery, sparse data, shaded globe |

Each job runs in its own transaction; a failure raises a team alert and never stops the loop.
Each run is claimed in ``job_run`` first, so overlapping schedulers do not repeat it, and runs
missed while the server was down are caught up at start if they are still useful (``CATCH_UP``).
Every job is idempotent, so running one twice (or by hand with ``simmmer run-job``) is safe.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Callable

import pandas as pd
import sqlalchemy as sa
from sqlalchemy.engine import Engine

from . import backup as backup_mod
from . import db, health, jobs, messaging, scoreboard
from .alerts import raise_alert
from .area import fetch_icon
from .config import Settings
from .correction import make_corrector

log = logging.getLogger("simmmer.scheduler")


@dataclass(frozen=True)
class Spec:
    kind: str        # daily | hourly | every
    value: object    # "16:30" | minute 5 | minutes 30


def next_run(spec: Spec, after: pd.Timestamp) -> pd.Timestamp:
    """First run time strictly after ``after`` (tz-aware, local)."""
    if spec.kind == "daily":
        hh, mm = map(int, str(spec.value).split(":"))
        t = after.normalize() + pd.Timedelta(hours=hh, minutes=mm)
        return t if t > after else t + pd.Timedelta(days=1)
    if spec.kind == "hourly":
        t = after.floor("h") + pd.Timedelta(minutes=int(spec.value))
        return t if t > after else t + pd.Timedelta(hours=1)
    if spec.kind == "every":
        step = pd.Timedelta(minutes=int(spec.value))
        return after.floor(step) + step
    raise ValueError(spec.kind)


def prev_run(spec: Spec, at: pd.Timestamp) -> pd.Timestamp:
    """Latest run time at or before ``at`` (tz-aware, local)."""
    step = {"daily": pd.Timedelta(days=1), "hourly": pd.Timedelta(hours=1),
            "every": pd.Timedelta(minutes=int(spec.value) if spec.kind == "every" else 0)}[spec.kind]
    return next_run(spec, at) - step


# ----------------------------------------------------------------------------- jobs

def _hourly_qc(engine, s: Settings, now):
    with engine.begin() as conn:
        return sum(jobs.hourly_qc(conn, site, now, s.qc_lookback_hours) for site in jobs.active_sites(conn, now))


def _daily(engine, s: Settings, now):
    corrector = make_corrector(s)
    fetcher = lambda lat, lon, model: fetch_icon(lat, lon, model)
    with engine.begin() as conn:
        res = jobs.daily_run(conn, now, s.tz, s.icon_model, fetcher, corrector, s.media_dir, s.voice_dir)
    return f"{sum(1 for r in res if r.get('plan'))} plan(s) drafted for review"


def _send(engine, s: Settings, now):
    with engine.begin() as conn:
        res = messaging.send_approved(conn, s, now, s.tz)
    return f"{sum(r['ok'] for r in res)}/{len(res)} sent or ready"


def _post_shift(engine, s: Settings, now):
    with engine.begin() as conn:
        return messaging.post_shift_ask(conn, s, now, s.tz)


def _score(engine, s: Settings, now):
    yday = (pd.Timestamp(db.to_utc_naive(now)).tz_localize("UTC").tz_convert(s.tz).normalize()
            - pd.Timedelta(days=1)).date()
    with engine.begin() as conn:
        n = jobs.nightly_score(conn, yday, s.tz)
        scoreboard.render(conn, s.scoreboard_dir)
    return f"{n} scores for {yday}"


def _backup(engine, s: Settings, now):
    if s.single_process:
        return "skipped: no lasting disk here; run `simmmer backup` from a laptop"
    return str(backup_mod.backup(s.database_url, s.backup_dir, s.backup_keep_days))


def _health(engine, s: Settings, now):
    with engine.begin() as conn:
        return health.check(conn, now, s.tz)


JOBS: dict[str, tuple[Spec, Callable]] = {
    "hourly_qc": (Spec("hourly", 5), _hourly_qc),
    "daily": (Spec("daily", "16:30"), _daily),
    "send": (Spec("daily", "18:00"), _send),
    "post_shift": (Spec("every", 30), _post_shift),
    "score": (Spec("daily", "01:00"), _score),
    "backup": (Spec("daily", "02:30"), _backup),
    "health": (Spec("every", 30), _health),
}

# How late a missed run is still worth doing. The evening jobs stop well before midnight,
# because "tomorrow" would then be the wrong day.
CATCH_UP: dict[str, pd.Timedelta] = {
    "hourly_qc": pd.Timedelta(hours=1),
    "daily": pd.Timedelta(hours=5),
    "send": pd.Timedelta(hours=4),
    "score": pd.Timedelta(hours=20),
}
CLAIM_EXPIRES = pd.Timedelta(minutes=15)     # a run with no result by then died with its server


def claim(engine: Engine, name: str, slot: pd.Timestamp, now: pd.Timestamp) -> bool:
    """True if this process should do the run of ``name`` that was due at ``slot``."""
    t, at = db.job_run, db.to_utc_naive(now)
    key = sa.and_(t.c.job == name, t.c.slot_ts == db.to_utc_naive(slot))
    with engine.begin() as conn:
        if db.insert_ignore(conn, t, [{"job": name, "slot_ts": db.to_utc_naive(slot), "started_ts": at}]):
            return True
        return conn.execute(sa.update(t).where(key).where(t.c.finished_ts.is_(None))
                            .where(t.c.started_ts < at - CLAIM_EXPIRES)
                            .values(started_ts=at)).rowcount == 1


def _run_slot(name: str, slot: pd.Timestamp, engine: Engine, settings: Settings, clock) -> None:
    """Claim and do one scheduled run. Never raises: the loop must go on."""
    try:
        if not claim(engine, name, slot, clock()):
            return
        ok = True
        try:
            run_job(name, engine, settings, clock())
        except Exception:  # noqa: BLE001 - already logged and alerted
            ok = False
        with engine.begin() as conn:
            conn.execute(sa.update(db.job_run).where(db.job_run.c.job == name)
                         .where(db.job_run.c.slot_ts == db.to_utc_naive(slot))
                         .values(finished_ts=db.to_utc_naive(clock()), ok=ok))
    except Exception:  # noqa: BLE001 - e.g. the database is unreachable
        log.exception("job %s: could not record the run", name)


def run_job(name: str, engine: Engine, settings: Settings, now=None):
    now = now or pd.Timestamp.now(tz="UTC")
    _, fn = JOBS[name]
    try:
        result = fn(engine, settings, now)
        log.info("job %s ok: %s", name, result)
        return result
    except Exception as e:
        log.exception("job %s failed", name)
        with engine.begin() as conn:
            raise_alert(conn, f"job:{name}", "job", f"Scheduled job '{name}' failed: {e}", now,
                        severity="error")
        raise


def run_forever(engine: Engine, settings: Settings, clock=lambda: pd.Timestamp.now(tz="UTC"),
                sleep=time.sleep, max_iterations: int | None = None) -> None:
    now_local = clock().tz_convert(settings.tz)
    due = {name: next_run(spec, now_local) for name, (spec, _) in JOBS.items()}
    log.info("worker started; next runs: %s", {k: v.strftime("%H:%M") for k, v in due.items()})
    for name, (spec, _) in JOBS.items():
        slot = prev_run(spec, now_local)
        if name in CATCH_UP and now_local - slot <= CATCH_UP[name]:
            _run_slot(name, slot, engine, settings, clock)
    i = 0
    while max_iterations is None or i < max_iterations:
        i += 1
        name = min(due, key=due.get)
        wait = (due[name] - clock().tz_convert(settings.tz)).total_seconds()
        if wait > 0:
            sleep(min(wait, 60))
            continue
        _run_slot(name, due[name], engine, settings, clock)
        due[name] = next_run(JOBS[name][0], clock().tz_convert(settings.tz))


def start_thread(engine: Engine, settings: Settings) -> threading.Thread:
    """Run the scheduler beside the API. A daemon thread, so it stops with the server."""
    t = threading.Thread(target=run_forever, args=(engine, settings), name="scheduler", daemon=True)
    t.start()
    return t
