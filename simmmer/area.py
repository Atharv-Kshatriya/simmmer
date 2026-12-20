"""Area (public) forecast: fetch ICON from Open-Meteo, correct it, convert to WBGT, store.

The correction is pluggable. Until the proof-of-concept LightGBM model is integrated,
:class:`NoCorrection` passes the forecast through unchanged, so the pipeline runs end to end.
To integrate the PoC, implement :class:`Corrector` in a ``LightGBMCorrector`` that reuses the
PoC's own feature builder and saved boosters (do not re-implement the features, or training
and serving will drift).
"""
from __future__ import annotations

from typing import Protocol

import numpy as np
import pandas as pd
import requests
import sqlalchemy as sa
from sqlalchemy.engine import Connection

from . import db
from .wbgt import rh_from_dewpoint, wbgt

OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
HOURLY_VARS = ["temperature_2m", "dew_point_2m", "relative_humidity_2m",
               "wind_speed_10m", "shortwave_radiation", "cloud_cover"]


class Corrector(Protocol):
    name: str

    def correct(self, raw: pd.DataFrame, run_ts: pd.Timestamp) -> tuple[np.ndarray, np.ndarray]:
        """Return corrected (t, td) arrays aligned with raw.index."""


class NoCorrection:
    """Identity correction: the public forecast as issued."""
    name = "none"

    def correct(self, raw, run_ts):
        return raw["temperature_2m"].to_numpy(), raw["dew_point_2m"].to_numpy()


def fetch_icon(lat: float, lon: float, model: str, days: int = 6, past_days: int = 7,
               session: requests.Session | None = None) -> pd.DataFrame:
    """Hourly ICON forecast from Open-Meteo (UTC index). Wind speed is in km/h.

    ``model`` must equal the model id the PoC was trained on. ``past_days`` returns recent
    model hours too; they serve as the area reference when learning the site offset.
    """
    http = session or requests
    r = http.get(OPEN_METEO_URL, params={
        "latitude": lat, "longitude": lon, "hourly": ",".join(HOURLY_VARS),
        "models": model, "forecast_days": days, "past_days": past_days, "timezone": "UTC",
    }, timeout=30)
    r.raise_for_status()
    hourly = r.json()["hourly"]
    df = pd.DataFrame({v: hourly[v] for v in HOURLY_VARS}, dtype=float)
    df.index = pd.DatetimeIndex(pd.to_datetime(hourly["time"])).tz_localize("UTC")
    return df


def build_area(raw: pd.DataFrame, run_ts, corrector: Corrector, indoor: bool = True) -> pd.DataFrame:
    """Add corrected T/Td, RH, area WBGT and the public-baseline WBGT.

    Both WBGT columns assume no radiant load (Tg ≈ Ta), which is what public data alone offers.
    ``wbgt_public`` uses the uncorrected forecast and is the scoreboard's baseline.
    """
    run = pd.Timestamp(run_ts)
    run = run.tz_localize("UTC") if run.tzinfo is None else run.tz_convert("UTC")
    raw = raw.dropna(subset=["temperature_2m", "dew_point_2m"])
    t_corr, td_corr = corrector.correct(raw, run)
    td_corr = np.minimum(td_corr, t_corr)
    out = pd.DataFrame(index=raw.index)
    out["t"], out["td"] = raw["temperature_2m"], raw["dew_point_2m"]
    out["rh"] = raw["relative_humidity_2m"]
    out["wind"], out["swrad"], out["cloud"] = (raw["wind_speed_10m"],
                                               raw["shortwave_radiation"], raw["cloud_cover"])
    out["t_corr"], out["td_corr"] = t_corr, td_corr
    out["rh_corr"] = rh_from_dewpoint(t_corr, td_corr)
    out["wbgt_area"] = wbgt(out["t_corr"], out["rh_corr"], out["t_corr"], indoor=indoor)
    rh_pub = rh_from_dewpoint(out["t"], np.minimum(out["td"], out["t"]))
    out["wbgt_public"] = wbgt(out["t"], rh_pub, out["t"], indoor=indoor)
    return out


def store(conn: Connection, site_id: str, run_ts, model: str, area: pd.DataFrame) -> int:
    run = db.to_utc_naive(run_ts)
    cols = ["t", "td", "rh", "wind", "swrad", "cloud", "t_corr", "td_corr", "rh_corr",
            "wbgt_area", "wbgt_public"]
    db.upsert(conn, db.area_forecast, [
        {"site_id": site_id, "run_ts": run, "valid_ts": db.to_utc_naive(ts), "model": model,
         **{c: db.none_if_nan(r[c]) for c in cols}}
        for ts, r in area.iterrows()
    ])
    return len(area)


def load_reference(conn: Connection, site_id: str, start, end) -> pd.DataFrame:
    """For each valid hour in [start, end), the area values from the most recent run.

    Used when learning the site offset (recent runs ≈ the model's best estimate of that hour).
    """
    rows = conn.execute(
        sa.select(db.area_forecast.c.valid_ts, db.area_forecast.c.run_ts,
                  db.area_forecast.c.wbgt_area, db.area_forecast.c.wbgt_public)
        .where(db.area_forecast.c.site_id == site_id)
        .where(db.area_forecast.c.valid_ts >= db.to_utc_naive(start))
        .where(db.area_forecast.c.valid_ts < db.to_utc_naive(end))
        .where(db.area_forecast.c.run_ts <= db.to_utc_naive(end))
    ).all()
    df = pd.DataFrame(rows, columns=["valid_ts", "run_ts", "wbgt_area", "wbgt_public"])
    if df.empty:
        return df
    df = df.sort_values("run_ts").drop_duplicates("valid_ts", keep="last")
    df.index = db.utc_index(df.pop("valid_ts"))
    return df.sort_index()


def load_run(conn: Connection, site_id: str, run_ts) -> pd.DataFrame:
    rows = conn.execute(
        sa.select(db.area_forecast)
        .where(db.area_forecast.c.site_id == site_id)
        .where(db.area_forecast.c.run_ts == db.to_utc_naive(run_ts))
        .order_by(db.area_forecast.c.valid_ts)
    ).mappings().all()
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    df.index = db.utc_index(df.pop("valid_ts"))
    return df
