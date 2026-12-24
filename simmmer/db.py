"""Database schema and helpers (SQLAlchemy Core).

Conventions
-----------
* Every timestamp column holds a **naive UTC** datetime. Convert at the edges with
  :func:`to_utc_naive` / :func:`utc_index`.
* Works on SQLite (development, tests) and PostgreSQL (production).
* Personal data: the shift-setter's phone number, in ``contact``, encrypted with a key held outside
  the database (``SIMMMER_CONTACT_KEY``) plus a keyed hash for lookups; and the names of our own
  team in ``member`` and ``activity``. Nothing here identifies a worker.
* There are no migrations yet: ``init_db`` creates missing tables only. Add Alembic before the
  first schema change on a database holding real pilot data.
"""
from __future__ import annotations

import datetime as dt
from typing import Iterable, Mapping, Sequence

import pandas as pd
import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine

metadata = sa.MetaData()

device = sa.Table(
    "device", metadata,
    sa.Column("device_id", sa.String, primary_key=True),
    sa.Column("token_hash", sa.String, nullable=False),
    sa.Column("fw", sa.String),
    # {"k": .., "c": .., "bias": ..} from the co-location week
    sa.Column("calibration", sa.JSON, nullable=False, default=dict),
)

site = sa.Table(
    "site", metadata,
    sa.Column("site_id", sa.String, primary_key=True),
    sa.Column("alias", sa.String, nullable=False),          # public name, e.g. "Kitchen K-03"
    sa.Column("city", sa.String, nullable=False),
    sa.Column("site_type", sa.String, nullable=False),      # kitchen | bakery | laundry | workshop | construction
    sa.Column("indoor", sa.Boolean, nullable=False, default=True),
    sa.Column("lat", sa.Float, nullable=False),
    sa.Column("lon", sa.Float, nullable=False),
    sa.Column("language", sa.String, nullable=False, default="en"),
    sa.Column("shift_start", sa.String, nullable=False),    # "09:00" local
    sa.Column("shift_end", sa.String, nullable=False),      # "18:00" local
    sa.Column("off_days", sa.String, nullable=False, default=""),  # "6" or "5,6" (0 = Monday)
    sa.Column("threshold_profile", sa.String, nullable=False, default="screening_v0"),
)

deployment = sa.Table(
    "deployment", metadata,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("device_id", sa.String, sa.ForeignKey("device.device_id"), nullable=False),
    sa.Column("site_id", sa.String, sa.ForeignKey("site.site_id"), nullable=False),
    sa.Column("start_ts", sa.DateTime, nullable=False),
    sa.Column("end_ts", sa.DateTime),
    sa.Column("height_m", sa.Float),
    # "Weeks, not forever": after this time the model stops learning from the logger,
    # but readings are still recorded and scored.
    sa.Column("hide_after", sa.DateTime),
    sa.Column("photo_ref", sa.String),
)

reading_raw = sa.Table(
    "reading_raw", metadata,
    sa.Column("device_id", sa.String, sa.ForeignKey("device.device_id"), primary_key=True),
    sa.Column("ts_utc", sa.DateTime, primary_key=True),
    sa.Column("seq", sa.Integer),
    sa.Column("ta", sa.Float),
    sa.Column("rh", sa.Float),
    sa.Column("tg", sa.Float),
    sa.Column("vbat", sa.Float),
    sa.Column("fw", sa.String),
    sa.Column("received_at", sa.DateTime),
)

reading_hourly = sa.Table(
    "reading_hourly", metadata,
    sa.Column("site_id", sa.String, sa.ForeignKey("site.site_id"), primary_key=True),
    sa.Column("hour_ts", sa.DateTime, primary_key=True),
    sa.Column("ta", sa.Float), sa.Column("rh", sa.Float),
    sa.Column("tg", sa.Float), sa.Column("tg_max", sa.Float),
    sa.Column("tpwb", sa.Float), sa.Column("tnwb", sa.Float),
    sa.Column("wbgt", sa.Float), sa.Column("wbgt_max", sa.Float),
    sa.Column("n", sa.Integer), sa.Column("qc", sa.String),
)

area_forecast = sa.Table(
    "area_forecast", metadata,
    sa.Column("site_id", sa.String, sa.ForeignKey("site.site_id"), primary_key=True),
    sa.Column("run_ts", sa.DateTime, primary_key=True),     # fetch/issue time of the forecast
    sa.Column("valid_ts", sa.DateTime, primary_key=True),
    sa.Column("model", sa.String),
    sa.Column("t", sa.Float), sa.Column("td", sa.Float), sa.Column("rh", sa.Float),
    sa.Column("wind", sa.Float), sa.Column("swrad", sa.Float), sa.Column("cloud", sa.Float),
    sa.Column("t_corr", sa.Float), sa.Column("td_corr", sa.Float), sa.Column("rh_corr", sa.Float),
    sa.Column("wbgt_area", sa.Float), sa.Column("wbgt_public", sa.Float),
)

site_forecast = sa.Table(
    "site_forecast", metadata,
    sa.Column("site_id", sa.String, sa.ForeignKey("site.site_id"), primary_key=True),
    sa.Column("issued_ts", sa.DateTime, primary_key=True),
    sa.Column("valid_ts", sa.DateTime, primary_key=True),
    sa.Column("wbgt_p50", sa.Float), sa.Column("wbgt_p80", sa.Float),
    sa.Column("wbgt_public", sa.Float),
    sa.Column("level", sa.String),
    sa.Column("used_logger", sa.Boolean),
    sa.Column("model_ver", sa.String),
)

plan = sa.Table(
    "plan", metadata,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("site_id", sa.String, sa.ForeignKey("site.site_id"), nullable=False),
    sa.Column("for_date", sa.Date, nullable=False),
    sa.Column("issued_ts", sa.DateTime),
    sa.Column("level_max", sa.String),
    sa.Column("hot_window", sa.String),
    sa.Column("lines", sa.JSON),
    # {"window": [iso, iso] | null, "hottest": float, "hottest_ts": iso, "hourly": [[iso, level, p80]]}
    sa.Column("detail", sa.JSON),
    sa.Column("language", sa.String),
    sa.Column("message_text", sa.Text),
    sa.Column("chart_path", sa.String),
    sa.Column("voice_path", sa.String),
    sa.Column("voice_error", sa.Text),
    # pending_review → approved → sent   (or → rejected)
    sa.Column("status", sa.String, nullable=False, default="pending_review"),
    sa.Column("edited", sa.Boolean, nullable=False, default=False),   # reviewer changed the text
    sa.Column("approved_by", sa.String),
    sa.Column("approved_ts", sa.DateTime),
    sa.Column("review_note", sa.Text),
    sa.Column("sent_ts", sa.DateTime),
    sa.UniqueConstraint("site_id", "for_date"),
)

reply = sa.Table(
    "reply", metadata,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("plan_id", sa.Integer, sa.ForeignKey("plan.id"), nullable=False),
    sa.Column("phase", sa.String, nullable=False),   # pre | post
    sa.Column("value", sa.String, nullable=False),   # ok | not_possible
    sa.Column("reason", sa.Text),
    sa.Column("source", sa.String, nullable=False, default="manual"),   # manual | whatsapp
    sa.Column("ts", sa.DateTime),
)

contact = sa.Table(
    "contact", metadata,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("site_id", sa.String, sa.ForeignKey("site.site_id"), nullable=False),
    sa.Column("role", sa.String, nullable=False, default="shift_setter"),
    sa.Column("phone_enc", sa.Text, nullable=False),      # Fernet ciphertext of E.164 number
    sa.Column("phone_hash", sa.String, nullable=False, unique=True),   # HMAC for webhook lookup
    sa.Column("language", sa.String),                     # overrides site.language if set
    sa.Column("consent_ts", sa.DateTime, nullable=False), # data-use agreement signed
    sa.Column("active", sa.Boolean, nullable=False, default=True),
    sa.Column("last_inbound_ts", sa.DateTime),            # opens WhatsApp's 24 h service window
)

outbound_message = sa.Table(
    "outbound_message", metadata,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("plan_id", sa.Integer, sa.ForeignKey("plan.id"), nullable=False),
    sa.Column("contact_id", sa.Integer, sa.ForeignKey("contact.id")),
    sa.Column("kind", sa.String, nullable=False),         # plan | voice | post_shift
    sa.Column("channel", sa.String, nullable=False),      # assisted | whatsapp_cloud
    sa.Column("status", sa.String, nullable=False),       # ready | sent | failed | delivered | read
    sa.Column("provider_id", sa.String),
    sa.Column("error", sa.Text),
    sa.Column("created_ts", sa.DateTime, nullable=False),
    sa.Column("sent_ts", sa.DateTime),
)

alert = sa.Table(
    "alert", metadata,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("key", sa.String, nullable=False),          # dedupe key, e.g. "silent:SIM-03"
    sa.Column("kind", sa.String, nullable=False),         # silent | battery | sparse | stuck_globe | fetch | send
    sa.Column("severity", sa.String, nullable=False, default="warn"),
    sa.Column("site_id", sa.String),
    sa.Column("device_id", sa.String),
    sa.Column("message", sa.Text, nullable=False),
    sa.Column("ts", sa.DateTime, nullable=False),
    sa.Column("ack_ts", sa.DateTime),
    sa.Column("ack_by", sa.String),
)

member = sa.Table(
    # Our own team: who may log in to the review screen. See accounts.py.
    "member", metadata,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("username", sa.String, nullable=False, unique=True),     # lower case
    sa.Column("name", sa.String, nullable=False),                      # shown on the plans they approve
    sa.Column("role", sa.String, nullable=False),                      # owner | member
    sa.Column("active", sa.Boolean, nullable=False, default=True),
    sa.Column("password_hash", sa.String, nullable=False),             # scrypt
    sa.Column("temp_until", sa.DateTime),     # set: the password is temporary, valid until then
    sa.Column("created_ts", sa.DateTime, nullable=False),
    sa.Column("last_login_ts", sa.DateTime),
)

member_session = sa.Table(
    "member_session", metadata,
    sa.Column("token_hash", sa.String, primary_key=True),              # SHA-256 of the cookie
    sa.Column("member_id", sa.Integer, sa.ForeignKey("member.id"), nullable=False, index=True),
    sa.Column("created_ts", sa.DateTime, nullable=False),
    sa.Column("expires_ts", sa.DateTime, nullable=False),
)

activity = sa.Table(
    # Who did what in the review screen. Rows are only ever added.
    "activity", metadata,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("ts", sa.DateTime, nullable=False),
    sa.Column("member_id", sa.Integer, sa.ForeignKey("member.id")),    # empty: done with the team token
    sa.Column("who", sa.String, nullable=False),
    sa.Column("action", sa.String, nullable=False),
    sa.Column("site_id", sa.String, sa.ForeignKey("site.site_id")),    # with for_date: the plan, if about one
    sa.Column("for_date", sa.Date),
    sa.Column("note", sa.Text),
    sa.Index("ix_activity_plan", "site_id", "for_date"),
)

closure = sa.Table(
    "closure", metadata,
    # Holidays and other closed days: no plan is made, and the day is left out of learning.
    sa.Column("site_id", sa.String, sa.ForeignKey("site.site_id"), primary_key=True),
    sa.Column("day", sa.Date, primary_key=True),
    sa.Column("reason", sa.String),
)

job_run = sa.Table(
    "job_run", metadata,
    # One row per scheduled run. The primary key lets one process claim a run, so two overlapping
    # servers (during a deploy) never do it twice, and a restarted one can see what it missed.
    sa.Column("job", sa.String, primary_key=True),
    sa.Column("slot_ts", sa.DateTime, primary_key=True),    # when it was due
    sa.Column("started_ts", sa.DateTime, nullable=False),
    sa.Column("finished_ts", sa.DateTime),
    sa.Column("ok", sa.Boolean),
)

score = sa.Table(
    "score", metadata,
    sa.Column("site_id", sa.String, sa.ForeignKey("site.site_id"), primary_key=True),
    sa.Column("day", sa.Date, primary_key=True),
    sa.Column("lead_d", sa.Integer, primary_key=True),
    sa.Column("fc_p50_max", sa.Float), sa.Column("fc_p80_max", sa.Float),
    sa.Column("obs_max", sa.Float), sa.Column("public_max", sa.Float),
    sa.Column("abs_err", sa.Float), sa.Column("public_abs_err", sa.Float),
    sa.Column("high_fc", sa.Boolean), sa.Column("high_obs", sa.Boolean),
    sa.Column("logger_hidden", sa.Boolean),
)

pilot_worker = sa.Table(
    # Workers enrolled in the WhatsApp shift-plan pilot for a site.
    # Kept separate from `contact` so existing databases upgrade cleanly via init_db().
    "pilot_worker", metadata,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("site_id", sa.String, sa.ForeignKey("site.site_id"), nullable=False, index=True),
    sa.Column("worker_code", sa.String, nullable=False),
    sa.Column("display_name", sa.String),
    sa.Column("station_role", sa.String, nullable=False, default="general"),
    sa.Column("rotation_group", sa.String, nullable=False, default="A"),
    sa.Column("shift_start", sa.String, nullable=False, default="09:00"),
    sa.Column("shift_end", sa.String, nullable=False, default="18:00"),
    sa.Column("language", sa.String, nullable=False, default="en"),
    sa.Column("phone_enc", sa.Text, nullable=False),
    sa.Column("phone_hash", sa.String, nullable=False),
    sa.Column("phone_last4", sa.String, nullable=False, default=""),
    sa.Column("encrypted", sa.Boolean, nullable=False, default=True),
    sa.Column("consent_ts", sa.DateTime, nullable=False),
    sa.Column("active", sa.Boolean, nullable=False, default=True),
)

supervisor_account = sa.Table(
    # Self-service supervisor accounts for the workplace login portal (/portal).
    "supervisor_account", metadata,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("email", sa.String, nullable=False, unique=True),
    sa.Column("supervisor_name", sa.String, nullable=False),
    sa.Column("site_id", sa.String, sa.ForeignKey("site.site_id"), nullable=False),
    sa.Column("site_type", sa.String, nullable=False, default="kitchen"),
    sa.Column("workplace_name", sa.String, nullable=False),
    sa.Column("city", sa.String, nullable=False, default="Ahmedabad"),
    sa.Column("auth_provider", sa.String, nullable=False, default="email"),   # email | google
    sa.Column("password_hash", sa.String),
    sa.Column("active", sa.Boolean, nullable=False, default=True),
    sa.Column("created_ts", sa.DateTime, nullable=False),
    sa.Column("last_login_ts", sa.DateTime),
)

supervisor_session = sa.Table(
    "supervisor_session", metadata,
    sa.Column("token_hash", sa.String, primary_key=True),
    sa.Column("supervisor_id", sa.Integer, sa.ForeignKey("supervisor_account.id"), nullable=False, index=True),
    sa.Column("created_ts", sa.DateTime, nullable=False),
    sa.Column("expires_ts", sa.DateTime, nullable=False),
)

worker_dispatch = sa.Table(
    # Per-worker personalized shift-plan deliveries triggered when a supervisor accepts a plan.
    "worker_dispatch", metadata,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("plan_id", sa.Integer, sa.ForeignKey("plan.id"), nullable=False, index=True),
    sa.Column("worker_id", sa.Integer, sa.ForeignKey("pilot_worker.id"), nullable=False, index=True),
    sa.Column("channel", sa.String, nullable=False, default="pilot_whatsapp"),
    sa.Column("status", sa.String, nullable=False, default="ready"),   # ready | sent | failed
    sa.Column("message_text", sa.Text, nullable=False),
    sa.Column("provider_id", sa.String),
    sa.Column("error", sa.Text),
    sa.Column("created_ts", sa.DateTime, nullable=False),
    sa.Column("sent_ts", sa.DateTime),
)


# --------------------------------------------------------------------------- engine

def normalize_url(url: str) -> str:
    """Hosted databases hand out postgres:// or postgresql:// URLs; use the psycopg 3 driver."""
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


def make_engine(url: str) -> Engine:
    url = normalize_url(url)
    kwargs = {}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
    else:
        kwargs["pool_pre_ping"] = True      # hosted databases drop idle connections
    engine = sa.create_engine(url, future=True, **kwargs)
    if url.startswith("sqlite"):
        @sa.event.listens_for(engine, "connect")
        def _fk_on(dbapi_conn, _):  # enforce foreign keys on SQLite
            dbapi_conn.execute("PRAGMA foreign_keys=ON")
    return engine


def init_db(engine: Engine) -> None:
    metadata.create_all(engine)
    _ensure_pilot_worker_shift_cols(engine)
    if engine.dialect.name == "postgresql":
        _lock_tables(engine)


def _ensure_pilot_worker_shift_cols(engine: Engine) -> None:
    """Keep older pilot_worker tables compatible with per-worker regular shift columns."""
    insp = sa.inspect(engine)
    if "pilot_worker" not in insp.get_table_names():
        return
    cols = {c["name"] for c in insp.get_columns("pilot_worker")}
    with engine.begin() as conn:
        if "shift_start" not in cols:
            conn.execute(sa.text("ALTER TABLE pilot_worker ADD COLUMN shift_start VARCHAR DEFAULT '09:00' NOT NULL"))
        if "shift_end" not in cols:
            conn.execute(sa.text("ALTER TABLE pilot_worker ADD COLUMN shift_end VARCHAR DEFAULT '18:00' NOT NULL"))


def _lock_tables(engine: Engine) -> None:
    """Turn on row-level security with no policies: only the tables' owner (Simmmer) gets in.
    Supabase otherwise lets its public roles read and change every table through its Data API."""
    with engine.begin() as conn:
        is_open = conn.execute(sa.text(
            "SELECT relname FROM pg_class WHERE relkind = 'r' AND NOT relrowsecurity"
            " AND relnamespace = current_schema()::regnamespace")).scalars().all()
        for name in metadata.tables.keys() & set(is_open):
            conn.execute(sa.text(f'ALTER TABLE "{name}" ENABLE ROW LEVEL SECURITY'))


# --------------------------------------------------------------------------- upserts

def _insert(conn: Connection, table: sa.Table):
    name = conn.dialect.name
    if name == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
    elif name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:  # pragma: no cover
        raise RuntimeError(f"unsupported database dialect: {name}")
    return insert(table)


BATCH = 500      # rows per statement: few network round trips, well under both parameter limits


def _batches(rows: Iterable[Mapping]) -> Iterable[list[dict]]:
    """Lists of up to BATCH rows with the same columns, as a multi-row INSERT needs."""
    groups: dict[frozenset, list[dict]] = {}
    for row in rows:
        groups.setdefault(frozenset(row), []).append(dict(row))
    for group in groups.values():
        for i in range(0, len(group), BATCH):
            yield group[i:i + BATCH]


def insert_ignore(conn: Connection, table: sa.Table, rows: Iterable[Mapping]) -> int:
    """Insert rows, silently skipping primary-key duplicates. Returns rows inserted."""
    inserted = 0
    for batch in _batches(rows):
        # psycopg only reports how many rows an INSERT wrote if SQLAlchemy is asked to keep it.
        res = conn.execute(_insert(conn, table).values(batch).on_conflict_do_nothing(),
                           execution_options={"preserve_rowcount": True})
        inserted += max(res.rowcount or 0, 0)
    return inserted


def upsert(conn: Connection, table: sa.Table, rows: Iterable[Mapping]) -> None:
    """Insert or update on primary key. If a key repeats, the last row wins."""
    pk = [c.name for c in table.primary_key.columns]
    latest = {tuple(row[k] for k in pk): row for row in rows}   # one statement may touch a key once
    for batch in _batches(latest.values()):
        stmt = _insert(conn, table).values(batch)
        updates = {k: stmt.excluded[k] for k in batch[0] if k not in pk}
        stmt = stmt.on_conflict_do_update(index_elements=pk, set_=updates) if updates \
            else stmt.on_conflict_do_nothing()
        conn.execute(stmt)


# --------------------------------------------------------------------------- time helpers

def to_utc_naive(ts) -> dt.datetime:
    """Any datetime / string / Timestamp → naive UTC datetime (the storage convention)."""
    t = pd.Timestamp(ts)
    if t.tzinfo is None:
        return t.to_pydatetime()
    return t.tz_convert("UTC").tz_localize(None).to_pydatetime()


def utc_index(values) -> pd.DatetimeIndex:
    """Naive-UTC values from the database → tz-aware UTC DatetimeIndex."""
    return pd.DatetimeIndex(pd.to_datetime(values)).tz_localize("UTC")


def none_if_nan(x):
    try:
        return None if x is None or pd.isna(x) else float(x)
    except (TypeError, ValueError):
        return None
