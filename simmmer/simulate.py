"""Synthetic data for development and tests. NOT real measurements.

One shared, seeded "weather" drives both a simulated kitchen logger and a simulated ICON forecast,
so the pipeline can be exercised end to end without hardware or network:

* outdoor air follows a winter diurnal cycle with a random anomaly per day
* the kitchen is buffered from outdoors and gets process heat in the lunch and dinner rush
  (radiant heat shows up mostly in the globe temperature)
* the "public forecast" sees only outdoor weather, with a bias and errors that grow with lead
"""
from __future__ import annotations

import numpy as np
import pandas as pd


class Weather:
    def __init__(self, seed: int = 7, tz: str = "Asia/Kolkata",
                 mean_t: float = 21.0, amp_t: float = 7.0, mean_td: float = 9.0):
        self.seed, self.tz = seed, tz
        self.mean_t, self.amp_t, self.mean_td = mean_t, amp_t, mean_td

    def _anomaly(self, dates: pd.Index) -> np.ndarray:
        ords = np.array([d.toordinal() for d in dates])
        return np.array([np.random.default_rng(self.seed * 100_003 + o).normal(0, 2.0) for o in ords])

    def outdoor(self, idx_utc: pd.DatetimeIndex) -> pd.DataFrame:
        local = idx_utc.tz_convert(self.tz)
        hour = local.hour + local.minute / 60.0
        anom = self._anomaly(pd.Index(local.date))
        t = self.mean_t + anom + self.amp_t * np.sin((hour - 9.0) / 24.0 * 2 * np.pi)
        td = self.mean_td + 0.4 * anom + np.zeros_like(t)
        return pd.DataFrame({"t": t, "td": np.minimum(td, t - 0.5)}, index=idx_utc)


def _rush(hour: np.ndarray, start: float, end: float, ramp: float = 0.75) -> np.ndarray:
    """0..1 profile: ramps up over `ramp` hours from start, down after end."""
    up = np.clip((hour - start) / ramp, 0, 1)
    down = np.clip((end + ramp - hour) / ramp, 0, 1)
    return np.minimum(up, down)


def kitchen_minutes(weather: Weather, start, days: int, off_days=(6,), seed: int = 1,
                    lunch=(12.0, 15.0), dinner=(19.0, 22.0)) -> pd.DataFrame:
    """Minute-level ta, rh, tg for a simulated restaurant kitchen (stove line)."""
    t0 = pd.Timestamp(start)
    t0 = t0.tz_localize("UTC") if t0.tzinfo is None else t0.tz_convert("UTC")
    idx = pd.date_range(t0, periods=days * 1440, freq="min")
    out = weather.outdoor(idx)
    local = idx.tz_convert(weather.tz)
    hour = np.asarray(local.hour + local.minute / 60.0)
    working = ~np.isin(local.day_of_week, off_days)
    open_hours = np.where(working, _rush(hour, 9.0, 23.0, 0.5), 0.0)
    rush = np.where(working, np.maximum(_rush(hour, *lunch), 0.7 * _rush(hour, *dinner)), 0.0)

    rng = np.random.default_rng(seed)
    ta = 0.55 * out["t"].to_numpy() + 11.0 + 2.0 * open_hours + 7.0 * rush + rng.normal(0, 0.15, idx.size)
    td = out["td"].to_numpy() + 2.0 * open_hours + 8.0 * rush  # cooking steam
    tg = ta + 0.4 + 1.5 * open_hours + 15.0 * rush + rng.normal(0, 0.25, idx.size)
    from .wbgt import rh_from_dewpoint
    rh = rh_from_dewpoint(ta, np.minimum(td, ta - 0.5)) + rng.normal(0, 0.5, idx.size)
    return pd.DataFrame({"ta": ta, "rh": np.clip(rh, 1, 100), "tg": tg}, index=idx)


def to_csv_lines(device_id: str, df: pd.DataFrame, fw: str = "sim-0.1", start_seq: int = 0) -> list[str]:
    """Format like the firmware: device_id,seq,ts_utc,ta,rh,tg,vbat,fw"""
    lines = []
    for i, (ts, r) in enumerate(df.iterrows()):
        lines.append(f"{device_id},{start_seq + i},{ts.strftime('%Y-%m-%dT%H:%M:%SZ')},"
                     f"{r.ta:.2f},{r.rh:.1f},{r.tg:.2f},3.95,{fw}")
    return lines


def icon_like_forecast(weather: Weather, run_ts, days: int = 6, past_days: int = 7,
                       bias_t: float = -1.2, bias_td: float = 1.0, seed: int = 3) -> pd.DataFrame:
    """Mimics an Open-Meteo hourly response (UTC index) issued at run_ts.

    Columns match :data:`simmmer.area.HOURLY_VARS`. Errors grow with lead time.
    """
    run = pd.Timestamp(run_ts)
    run = run.tz_localize("UTC") if run.tzinfo is None else run.tz_convert("UTC")
    start = run.floor("D") - pd.Timedelta(days=past_days)
    idx = pd.date_range(start, run.floor("D") + pd.Timedelta(days=days), freq="h", inclusive="left")
    truth = weather.outdoor(idx)
    lead_h = np.clip((idx - run) / pd.Timedelta(hours=1), 0, None)
    rng = np.random.default_rng(seed + int(run.timestamp()) // 3600)
    noise = rng.normal(0, 1.0, idx.size) * (0.6 + 0.25 * lead_h / 24.0)
    t = truth["t"].to_numpy() + bias_t + noise
    td = np.minimum(truth["td"].to_numpy() + bias_td + 0.5 * noise, t - 0.5)
    from .wbgt import rh_from_dewpoint
    return pd.DataFrame({
        "temperature_2m": t,
        "dew_point_2m": td,
        "relative_humidity_2m": rh_from_dewpoint(t, td),
        "wind_speed_10m": np.full(idx.size, 6.0),
        "shortwave_radiation": np.zeros(idx.size),
        "cloud_cover": np.full(idx.size, 10.0),
    }, index=idx)
