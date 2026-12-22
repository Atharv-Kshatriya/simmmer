"""Nightly database backup with retention. Copy the backup folder off-site (for example with
rclone or a cloud-sync folder); a backup on the same disk does not survive a lost VM.

PostgreSQL is dumped with ``pg_dump`` where it is installed. Elsewhere (a laptop backing up a hosted
database) every table is copied into a SQLite file, which Simmmer can open directly."""
from __future__ import annotations

import datetime as dt
import gzip
import os
import shutil
import sqlite3
import subprocess
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.engine import make_url

from . import db


def copy_to_sqlite(database_url: str, target: Path) -> None:
    """Copy every table, in foreign-key order, from one consistent snapshot."""
    src = db.make_engine(database_url)
    dst = db.make_engine(f"sqlite:///{target.as_posix()}")
    try:
        db.init_db(dst)
        opts = {"isolation_level": "REPEATABLE READ"} if src.dialect.name == "postgresql" else {}
        with src.connect().execution_options(stream_results=True, **opts) as a, dst.begin() as b:
            existing = set(sa.inspect(a).get_table_names())
            for table in db.metadata.sorted_tables:
                if table.name in existing:
                    for rows in a.execute(sa.select(table)).mappings().partitions(5000):
                        b.execute(sa.insert(table), [dict(r) for r in rows])
    finally:
        src.dispose()
        dst.dispose()


def backup(database_url: str, out_dir: str | Path, keep_days: int = 14, now: dt.datetime | None = None) -> Path:
    now = now or dt.datetime.now(dt.timezone.utc)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    url = make_url(db.normalize_url(database_url))
    if url.get_backend_name() == "sqlite":
        src = url.database
        target = out / f"simmmer-{stamp}.sqlite"
        src_conn, dst_conn = sqlite3.connect(src), sqlite3.connect(target)
        try:
            src_conn.backup(dst_conn)         # consistent even while the API is writing
        finally:                              # `with sqlite3.connect()` does not close (Windows locks)
            dst_conn.close()
            src_conn.close()
    elif url.get_backend_name() == "postgresql" and shutil.which("pg_dump") is None:
        target = out / f"simmmer-{stamp}.sqlite"
        copy_to_sqlite(database_url, target)
    elif url.get_backend_name() == "postgresql":
        target = out / f"simmmer-{stamp}.sql"
        env = {**os.environ, "PGPASSWORD": url.password or ""}
        cmd = ["pg_dump", "-h", url.host or "localhost", "-p", str(url.port or 5432),
               "-U", url.username or "postgres", "-d", url.database, "-f", str(target), "--no-owner"]
        subprocess.run(cmd, check=True, env=env)
    else:
        raise ValueError(f"backup not supported for {url.get_backend_name()}")
    gz = target.with_suffix(target.suffix + ".gz")
    with open(target, "rb") as fi, gzip.open(gz, "wb") as fo:
        shutil.copyfileobj(fi, fo)
    target.unlink()
    cutoff = now - dt.timedelta(days=keep_days)
    for old in out.glob("simmmer-*.gz"):
        if dt.datetime.fromtimestamp(old.stat().st_mtime, dt.timezone.utc) < cutoff:
            old.unlink()
    return gz
