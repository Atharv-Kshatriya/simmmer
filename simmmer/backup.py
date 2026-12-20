"""Nightly database backup with retention. Copy the backup folder off-site (for example with
rclone or a cloud-sync folder); a backup on the same disk does not survive a lost VM."""
from __future__ import annotations

import datetime as dt
import gzip
import os
import shutil
import sqlite3
import subprocess
from pathlib import Path

from sqlalchemy.engine import make_url


def backup(database_url: str, out_dir: str | Path, keep_days: int = 14, now: dt.datetime | None = None) -> Path:
    now = now or dt.datetime.now(dt.timezone.utc)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    url = make_url(database_url)
    if url.get_backend_name() == "sqlite":
        src = url.database
        target = out / f"simmmer-{stamp}.sqlite"
        src_conn, dst_conn = sqlite3.connect(src), sqlite3.connect(target)
        try:
            src_conn.backup(dst_conn)         # consistent even while the API is writing
        finally:                              # `with sqlite3.connect()` does not close (Windows locks)
            dst_conn.close()
            src_conn.close()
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
