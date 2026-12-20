"""Co-location calibration of the loggers against a reference WBGT meter (BUILD_GUIDE §13).

1. Reference CSV: ``ts_local,wbgt_ref[,ta_ref,rh_ref,tg_ref]`` (local time, as written by hand
   or by the meter's own logger).
2. Logger minute data (after QC) is matched to each reference reading (nearest minute, ±1 min),
   then both are averaged over 15 minutes to smooth timing mismatch.
3. One global (k, c) is fitted across all loggers for the natural wet-bulb estimate.
4. The error each logger reports is **leave-one-logger-out**: k and c are fitted without that
   logger, so the number is not fitted to itself.
5. Each logger's remaining mean error (bias) is stored with k and c in ``device.calibration``.

Honesty note: most low-cost WBGT meters compute the natural wet-bulb rather than measuring it
with a wet wick, so name the reference instrument in the published table.
"""
from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd
import sqlalchemy as sa
from sqlalchemy.engine import Connection

from . import db
from .qc import qc_minutes
from .wbgt import error_report, fit_k_c, wbgt

MATCH_TOLERANCE = pd.Timedelta(minutes=1)
AVERAGE = "15min"


def load_reference(path, tz: str) -> pd.DataFrame:
    df = pd.read_csv(path)
    if "wbgt_ref" not in df or "ts_local" not in df:
        raise ValueError("reference CSV needs columns ts_local and wbgt_ref")
    idx = pd.DatetimeIndex(pd.to_datetime(df.pop("ts_local")))
    df.index = (idx.tz_localize(tz) if idx.tz is None else idx).tz_convert("UTC")
    return df.sort_index()


def _logger_minutes(conn: Connection, device_id: str, start, end) -> pd.DataFrame:
    rows = conn.execute(
        sa.select(db.reading_raw.c.ts_utc, db.reading_raw.c.ta, db.reading_raw.c.rh, db.reading_raw.c.tg)
        .where(db.reading_raw.c.device_id == device_id)
        .where(db.reading_raw.c.ts_utc >= db.to_utc_naive(start))
        .where(db.reading_raw.c.ts_utc <= db.to_utc_naive(end))
        .order_by(db.reading_raw.c.ts_utc)).all()
    df = pd.DataFrame(rows, columns=["ts_utc", "ta", "rh", "tg"])
    if df.empty:
        return df
    df.index = db.utc_index(df.pop("ts_utc"))
    return qc_minutes(df).dropna()


def align(ref: pd.DataFrame, minutes: pd.DataFrame) -> pd.DataFrame:
    if minutes.empty:
        return pd.DataFrame()
    m = pd.merge_asof(ref[["wbgt_ref"]].reset_index(names="ts"), minutes.reset_index(names="ts"),
                      on="ts", direction="nearest", tolerance=MATCH_TOLERANCE).dropna()
    return m.set_index("ts").resample(AVERAGE).mean().dropna()


def calibrate(conn: Connection, ref_path, device_ids: list[str], tz: str, *, indoor: bool = True,
              tolerance: float = 2.0, reference_name: str = "unnamed reference meter",
              store: bool = True) -> dict:
    ref = load_reference(ref_path, tz)
    start, end = ref.index.min() - MATCH_TOLERANCE, ref.index.max() + MATCH_TOLERANCE
    data = {d: align(ref, _logger_minutes(conn, d, start, end)) for d in device_ids}
    data = {d: f for d, f in data.items() if len(f) >= 4}
    if not data:
        raise ValueError("no logger data overlaps the reference readings")
    allf = pd.concat(data.values())
    k, c = fit_k_c(allf["ta"], allf["rh"], allf["tg"], allf["wbgt_ref"], indoor)

    devices = []
    for d, f in data.items():
        others = pd.concat([g for e, g in data.items() if e != d]) if len(data) > 1 else f
        k_o, c_o = fit_k_c(others["ta"], others["rh"], others["tg"], others["wbgt_ref"], indoor)
        est_lolo = wbgt(f["ta"], f["rh"], f["tg"], indoor, k_o, c_o)
        est_global = wbgt(f["ta"], f["rh"], f["tg"], indoor, k, c)
        bias = float(np.mean(est_global - f["wbgt_ref"]))
        honest = error_report(est_lolo, f["wbgt_ref"], tolerance)
        after_bias = error_report(est_global - bias, f["wbgt_ref"], tolerance)
        devices.append({"device_id": d, "n": len(f), "bias": bias, "lolo": honest,
                        "after_bias": after_bias, "pass": bool(honest["pass"]),
                        "loo_valid": len(data) > 1})
        if store:
            cal = {"k": float(k), "c": float(c), "bias": bias, "reference": reference_name,
                   "date": dt.date.today().isoformat(), "report": honest}
            conn.execute(sa.update(db.device).where(db.device.c.device_id == d).values(calibration=cal))
    return {"k": float(k), "c": float(c), "reference": reference_name, "tolerance": tolerance,
            "devices": devices, "skipped": [d for d in device_ids if d not in data]}


def calibration_table(conn: Connection) -> list[dict]:
    """Published table: device, bias, MAE, max error, % within tolerance, pass/fail."""
    out = []
    for r in conn.execute(sa.select(db.device.c.device_id, db.device.c.calibration)
                          .order_by(db.device.c.device_id)):
        cal = r.calibration or {}
        rep = cal.get("report")
        if rep:
            out.append({"device_id": r.device_id, "bias": cal.get("bias"), "mae": rep.get("mae"),
                        "max_abs": rep.get("max_abs"), "within_tol": rep.get("within_tol"),
                        "pass": rep.get("pass"), "reference": cal.get("reference"),
                        "date": cal.get("date")})
    return out
