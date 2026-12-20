import numpy as np
import pandas as pd
import pytest

from simmmer import site_offset
from simmmer.plan import FORBIDDEN_LINE_PREFIXES, fmt_time, make_plan, render_message
from simmmer.qc import qc_minutes, to_hourly

TZ = "Asia/Kolkata"
TH = {"caution": 29.0, "high": 32.0}


def minutes(n=180):
    idx = pd.date_range("2027-01-20T04:00Z", periods=n, freq="min")
    rng = np.random.default_rng(1)
    return pd.DataFrame({"ta": 28 + rng.normal(0, 0.1, n), "rh": 40 + rng.normal(0, 0.5, n),
                         "tg": 33 + rng.normal(0, 0.1, n)}, index=idx)


def test_qc_flags_spikes_range_and_stuck_values():
    df = minutes()
    df.iloc[10, df.columns.get_loc("ta")] = 99       # out of range
    df.iloc[20, df.columns.get_loc("tg")] = 50       # spike
    df.iloc[60:100, df.columns.get_loc("rh")] = 41.0  # stuck for 40 samples
    q = qc_minutes(df)
    assert np.isnan(q["ta"].iloc[10]) and np.isnan(q["tg"].iloc[20])
    assert q["rh"].iloc[60:100].isna().all()
    assert q["ta"].iloc[50] == pytest.approx(df["ta"].iloc[50])


def test_hourly_marks_sparse_hours():
    df = minutes()
    df.iloc[60:100] = np.nan                           # hour 2 keeps only 20 samples
    h = to_hourly(qc_minutes(df))
    assert list(h["qc"]) == ["ok", "sparse", "ok"]


def test_site_offset_learns_the_lunch_rush():
    idx = pd.date_range("2027-01-05T18:30Z", periods=24 * 14, freq="h")
    local_h = idx.tz_convert(TZ).hour
    area = pd.Series(20 + 4 * np.sin((local_h - 9) / 24 * 2 * np.pi), index=idx)
    rush = np.where((local_h >= 12) & (local_h < 15), 8.0, 1.5)
    obs = area + rush + np.random.default_rng(0).normal(0, 0.5, len(idx))
    model = site_offset.learn(obs, area, TZ, off_days=())
    pred = site_offset.predict(model, area[-24:], TZ)
    h = pred.index.tz_convert(TZ).hour
    gap = (pred["wbgt_p50"] - area[-24:]).to_numpy()
    assert gap[(h >= 12) & (h < 15)].mean() == pytest.approx(8.0, abs=0.6)
    assert gap[h < 9].mean() == pytest.approx(1.5, abs=0.6)
    assert (pred["wbgt_p80"] >= pred["wbgt_p50"]).all()


def day_forecast(values_by_hour):
    idx = pd.date_range("2027-01-21 00:00", periods=24, freq="h", tz=TZ)
    v = np.array([values_by_hour.get(h, 24.0) for h in range(24)])
    return pd.DataFrame({"wbgt_p50": v - 1, "wbgt_p80": v}, index=idx)


def test_plan_finds_hot_window_and_moves_heavy_work():
    fc = day_forecast({11: 32.5, 12: 33.0, 13: 32.2, 16: 30.0})
    p = make_plan(fc, "09:00", "18:00", TH)
    assert p["level_max"] == "high"
    assert (p["window"][0].hour, p["window"][1].hour) == (11, 14)
    assert p["lines"] == ["heavy_before", "rest_high", "water"]


def test_plan_never_cuts_hours_and_always_includes_water():
    for peak in (20.0, 30.0, 35.0):
        p = make_plan(day_forecast({h: peak for h in range(9, 18)}), "09:00", "18:00", TH)
        assert "water" in p["lines"]
        assert not any(l.startswith(FORBIDDEN_LINE_PREFIXES) for l in p["lines"])


def test_heat_outside_the_shift_is_ignored():
    p = make_plan(day_forecast({20: 35.0, 21: 35.0}), "09:00", "18:00", TH)
    assert p["level_max"] == "normal" and p["window"] is None


def test_hot_from_shift_start_has_no_heavy_before_line():
    p = make_plan(day_forecast({h: 33.0 for h in range(9, 12)}), "09:00", "18:00", TH)
    assert p["lines"] == ["rest_high", "water"]


def test_message_renders_times():
    fc = day_forecast({11: 32.5, 12: 33.0, 13: 32.2})
    msg = render_message(make_plan(fc, "09:00", "18:00", TH), "Kitchen K-01",
                         pd.Timestamp("2027-01-21", tz=TZ))
    assert "High heat, 11 AM–2 PM" in msg and "Heavy work before 11 AM" in msg
    assert fmt_time(pd.Timestamp("2027-01-21 14:30")) == "2:30 PM"
