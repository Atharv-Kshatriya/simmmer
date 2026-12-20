"""Correction of the public ICON forecast with LightGBM (the area model).

Design (same as the proof of concept): two LightGBM regressors predict the forecast ERROR of air
temperature and dew point, ``target = observed − forecast``; the correction ADDS the prediction.

Training data
-------------
* Forecasts: Open-Meteo Previous Runs API for the same ICON model id, at lead days 1–5.
* Observations: a station CSV (``ts_utc,t,td``; preferred) or, as a fallback, ERA5 reanalysis
  from the Open-Meteo archive (gridded, ~25 km: weaker than a station).

When the PoC repository is available, prefer its own feature builder and saved boosters: wrap
them in a class with the same ``name`` / ``correct(raw, run_ts)`` interface (see ``area.Corrector``)
and select it in ``make_corrector``. Do not mix this module's features with the PoC's boosters.
"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import numpy as np
import pandas as pd
import requests

from .area import HOURLY_VARS, NoCorrection

PREVIOUS_RUNS_URL = "https://previous-runs-api.open-meteo.com/v1/forecast"
ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
LEADS = (1, 2, 3, 4, 5)
FEATURES = ["lead_d", "hour_sin", "hour_cos", "doy_sin", "doy_cos", *HOURLY_VARS, "spread"]
TARGETS = {"t": "temperature_2m", "td": "dew_point_2m"}
PARAMS = dict(objective="regression_l1", learning_rate=0.05, num_leaves=31, min_data_in_leaf=40,
              feature_fraction=0.9, bagging_fraction=0.8, bagging_freq=1, verbose=-1, seed=7)


# ----------------------------------------------------------------------------- features

def features(raw: pd.DataFrame, lead_d, tz: str) -> pd.DataFrame:
    """raw: hourly forecast with HOURLY_VARS, tz-aware UTC index. lead_d: int or array."""
    local = raw.index.tz_convert(tz)
    hour = np.asarray(local.hour) + np.asarray(local.minute) / 60
    doy = np.asarray(local.day_of_year)
    X = pd.DataFrame(index=raw.index)
    X["lead_d"] = lead_d
    X["hour_sin"], X["hour_cos"] = np.sin(2 * np.pi * hour / 24), np.cos(2 * np.pi * hour / 24)
    X["doy_sin"], X["doy_cos"] = np.sin(2 * np.pi * doy / 365.25), np.cos(2 * np.pi * doy / 365.25)
    for v in HOURLY_VARS:
        X[v] = raw[v].to_numpy()
    X["spread"] = raw["temperature_2m"].to_numpy() - raw["dew_point_2m"].to_numpy()
    return X[FEATURES]


def live_lead_days(index: pd.DatetimeIndex, run_ts) -> np.ndarray:
    run = pd.Timestamp(run_ts)
    run = run.tz_localize("UTC") if run.tzinfo is None else run.tz_convert("UTC")
    hours = (index - run) / pd.Timedelta(hours=1)
    return np.clip(np.ceil(np.asarray(hours) / 24), 1, max(LEADS)).astype(int)


# ----------------------------------------------------------------------------- data

def fetch_previous_runs(lat: float, lon: float, model: str, start: dt.date, end: dt.date,
                        session=None) -> pd.DataFrame:
    """Long frame: index valid time (UTC), columns lead_d + HOURLY_VARS."""
    http = session or requests
    names = [f"{v}_previous_day{d}" for d in LEADS for v in HOURLY_VARS]
    r = http.get(PREVIOUS_RUNS_URL, params={
        "latitude": lat, "longitude": lon, "hourly": ",".join(names), "models": model,
        "start_date": start.isoformat(), "end_date": end.isoformat(), "timezone": "UTC"}, timeout=120)
    r.raise_for_status()
    h = r.json()["hourly"]
    idx = pd.DatetimeIndex(pd.to_datetime(h["time"])).tz_localize("UTC")
    frames = []
    for d in LEADS:
        f = pd.DataFrame({v: h.get(f"{v}_previous_day{d}") for v in HOURLY_VARS}, index=idx, dtype=float)
        f["lead_d"] = d
        frames.append(f)
    return pd.concat(frames).dropna(subset=["temperature_2m", "dew_point_2m"])


def fetch_era5(lat: float, lon: float, start: dt.date, end: dt.date, session=None) -> pd.DataFrame:
    http = session or requests
    r = http.get(ARCHIVE_URL, params={"latitude": lat, "longitude": lon,
                                     "hourly": "temperature_2m,dew_point_2m",
                                     "start_date": start.isoformat(), "end_date": end.isoformat(),
                                     "timezone": "UTC"}, timeout=120)
    r.raise_for_status()
    h = r.json()["hourly"]
    idx = pd.DatetimeIndex(pd.to_datetime(h["time"])).tz_localize("UTC")
    return pd.DataFrame({"t": h["temperature_2m"], "td": h["dew_point_2m"]}, index=idx, dtype=float).dropna()


def load_station_csv(path: str | Path) -> pd.DataFrame:
    """CSV with columns ts_utc,t,td (°C). Hourly or finer; averaged to the hour."""
    df = pd.read_csv(path)
    df.index = pd.DatetimeIndex(pd.to_datetime(df.pop("ts_utc"), utc=True))
    return df[["t", "td"]].astype(float).resample("1h").mean().dropna()


# ----------------------------------------------------------------------------- training

def train(fc_long: pd.DataFrame, obs: pd.DataFrame, tz: str, out_dir: str | Path, model_id: str,
          valid_frac: float = 0.2, rounds: int = 600) -> dict:
    """Train T and Td error models; the last ``valid_frac`` of time is held out for the report."""
    import lightgbm as lgb

    df = fc_long.join(obs, how="inner").dropna(subset=["t", "td"])
    if len(df) < 500:
        raise ValueError(f"only {len(df)} matched forecast/observation hours: need at least 500")
    df = df.sort_index()
    cut = df.index.unique().sort_values()[int(len(df.index.unique()) * (1 - valid_frac))]
    train_df, valid_df = df[df.index < cut], df[df.index >= cut]
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    metrics = {}
    for key, col in TARGETS.items():
        Xtr, Xva = features(train_df, train_df["lead_d"].to_numpy(), tz), features(valid_df, valid_df["lead_d"].to_numpy(), tz)
        ytr, yva = train_df[key] - train_df[col], valid_df[key] - valid_df[col]
        booster = lgb.train(PARAMS, lgb.Dataset(Xtr, ytr), num_boost_round=rounds,
                            valid_sets=[lgb.Dataset(Xva, yva)],
                            callbacks=[lgb.early_stopping(50, verbose=False)])
        # Refit on all data with the chosen number of rounds.
        Xall = features(df, df["lead_d"].to_numpy(), tz)
        final = lgb.train(PARAMS, lgb.Dataset(Xall, df[key] - df[col]),
                          num_boost_round=max(booster.best_iteration, 50))
        final.save_model(str(out / f"{key}_error.txt"))
        pred = booster.predict(Xva, num_iteration=booster.best_iteration)
        per_lead = {}
        for d in LEADS:
            m = (valid_df["lead_d"] == d).to_numpy()
            if m.any():
                per_lead[d] = {"raw_mae": float(np.abs(yva[m]).mean()),
                               "corrected_mae": float(np.abs(yva[m] - pred[m]).mean())}
        metrics[key] = {"raw_mae": float(np.abs(yva).mean()),
                        "corrected_mae": float(np.abs(yva - pred).mean()), "per_lead": per_lead}
    meta = {"model_id": model_id, "target": "observed_minus_forecast", "features": FEATURES,
            "tz": tz, "train_start": str(df.index.min()), "train_end": str(df.index.max()),
            "validation_from": str(cut), "n_hours": int(len(df)), "metrics": metrics,
            "lightgbm": lgb.__version__, "created": dt.datetime.now(dt.timezone.utc).isoformat()}
    (out / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return meta


# ----------------------------------------------------------------------------- serving

class LightGBMCorrector:
    name = "lightgbm"

    def __init__(self, model_dir: str | Path, expected_model_id: str | None = None):
        import lightgbm as lgb

        d = Path(model_dir)
        self.meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        if self.meta.get("target") != "observed_minus_forecast":
            raise ValueError("correction model must predict observed − forecast")
        if expected_model_id and self.meta["model_id"] != expected_model_id:
            raise ValueError(f"correction model was trained on '{self.meta['model_id']}' but the live "
                             f"forecast uses '{expected_model_id}': they must match")
        if self.meta["features"] != FEATURES:
            raise ValueError("correction model features differ from this code version: retrain")
        self.tz = self.meta["tz"]
        self.boost = {k: lgb.Booster(model_file=str(d / f"{k}_error.txt")) for k in TARGETS}
        self.name = f"lightgbm:{Path(model_dir).name}"

    def correct(self, raw: pd.DataFrame, run_ts) -> tuple[np.ndarray, np.ndarray]:
        X = features(raw, live_lead_days(raw.index, run_ts), self.tz)
        t = raw["temperature_2m"].to_numpy() + self.boost["t"].predict(X)
        td = raw["dew_point_2m"].to_numpy() + self.boost["td"].predict(X)
        return t, td


def make_corrector(settings):
    if settings.corrector == "none":
        return NoCorrection()
    if settings.corrector == "lightgbm":
        return LightGBMCorrector(settings.correction_dir, expected_model_id=settings.icon_model)
    raise ValueError(f"unknown SIMMMER_CORRECTOR: {settings.corrector}")
