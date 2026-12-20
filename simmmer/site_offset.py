"""Site offset: how this workplace differs from the area forecast, learned from the logger.

Indoor heat is driven mostly by process heat (stoves, ovens, dryers) on a schedule, so the
residual ``WBGT_obs − WBGT_area`` is modelled per (day type, local hour). Cells with few samples
are shrunk toward that hour's mean across all days, NOT toward zero: shrinking toward zero would
pull the lunch-rush offset down and under-forecast the hottest hours (false safety).

P80 is published next to P50 and drives the plan's heat levels: the proof of concept showed that
correcting each hour smooths the daily peak, so levels err toward safety.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

MODEL_VERSION = "offset-v2"
DEFAULT_SHRINK_K = 1.0
MIN_HOURS_PER_HOUR_QUANTILE = 10


def _keys(idx: pd.DatetimeIndex, tz: str, off_days) -> pd.MultiIndex:
    local = idx.tz_convert(tz)
    dtype = np.where(np.isin(local.day_of_week, list(off_days)), "off", "work")
    return pd.MultiIndex.from_arrays([dtype, np.asarray(local.hour)], names=["dtype", "h"])


def learn(obs_wbgt: pd.Series, area_wbgt: pd.Series, tz: str, off_days=(),
          k: float = DEFAULT_SHRINK_K) -> dict:
    """Both series hourly with tz-aware UTC index. Returns a model dict (JSON-friendly)."""
    df = pd.concat({"obs": obs_wbgt, "area": area_wbgt}, axis=1).dropna()
    if df.empty:
        return empty_model()
    r = df["obs"] - df["area"]
    r.index = _keys(df.index, tz, off_days)
    st = r.groupby(level=[0, 1]).agg(["mean", "count"])
    hour_mean = r.groupby(level=1).mean()
    target = hour_mean.reindex(st.index.get_level_values("h")).to_numpy()
    st["offset"] = (st["count"] * st["mean"] + k * target) / (st["count"] + k)
    resid = r.to_numpy() - st["offset"].reindex(r.index).to_numpy()
    resid_s = pd.Series(resid, index=r.index)
    q80_global = float(np.nanquantile(resid, 0.8))
    q80_h = resid_s.groupby(level=1).agg(
        lambda s: np.nanquantile(s, 0.8) if len(s) >= MIN_HOURS_PER_HOUR_QUANTILE else np.nan)
    return {
        "offset": {f"{d}|{h}": float(v) for (d, h), v in st["offset"].items()},
        "q80_h": {int(h): float(v) for h, v in q80_h.fillna(q80_global).items()},
        "q80": max(q80_global, 0.0),
        "hour_mean": {int(h): float(v) for h, v in hour_mean.items()},
        "global_mean": float(r.mean()),
        "n_hours": int(len(df)),
        "version": MODEL_VERSION,
    }


def empty_model() -> dict:
    return {"offset": {}, "q80_h": {}, "q80": 0.0, "hour_mean": {}, "global_mean": 0.0,
            "n_hours": 0, "version": MODEL_VERSION}


def predict(model: dict, area_wbgt: pd.Series, tz: str, off_days=()) -> pd.DataFrame:
    keys = _keys(area_wbgt.index, tz, off_days)
    def cell(d, h):  # fall back: same hour any day → site mean → 0 (no data)
        return model["offset"].get(f"{d}|{h}",
                                   model["hour_mean"].get(int(h), model["global_mean"]))
    off = np.array([cell(d, h) for d, h in keys])
    q80 = np.array([max(model["q80_h"].get(int(h), model["q80"]), 0.0) for _, h in keys])
    p50 = area_wbgt.to_numpy() + off
    return pd.DataFrame({"wbgt_p50": p50, "wbgt_p80": p50 + q80}, index=area_wbgt.index)
