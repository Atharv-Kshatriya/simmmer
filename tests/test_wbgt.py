import numpy as np

from simmmer.wbgt import error_report, fit_k_c, rh_from_dewpoint, wbgt, wet_bulb_stull


def test_stull_reference_point():
    # Stull (2011) worked example: 20 °C, 50 % RH → 13.7 °C
    assert abs(float(wet_bulb_stull(20, 50)) - 13.7) < 0.05


def test_saturated_air_no_radiant_load_wbgt_equals_air_temperature():
    assert abs(float(wbgt(30, 99, 30)) - 30) < 0.5


def test_hotter_globe_raises_wbgt_by_its_weight():
    assert abs(float(wbgt(30, 50, 40) - wbgt(30, 50, 30)) - 3.0) < 1e-9          # 0.3 × 10 K indoors
    assert abs(float(wbgt(30, 50, 40, indoor=False) - wbgt(30, 50, 30, indoor=False)) - 2.0) < 1e-9


def test_rh_from_dewpoint_bounds():
    assert abs(float(rh_from_dewpoint(25, 25)) - 100) < 1e-6
    assert 0 < float(rh_from_dewpoint(35, 10)) < 30


def test_fit_k_c_recovers_known_values():
    rng = np.random.default_rng(0)
    ta = rng.uniform(20, 38, 500)
    rh = rng.uniform(20, 70, 500)
    tg = ta + rng.uniform(0, 15, 500)
    ref = wbgt(ta, rh, tg, k=0.12, c=0.8)
    k, c = fit_k_c(ta, rh, tg, ref)
    assert abs(k - 0.12) < 1e-6 and abs(c - 0.8) < 1e-6


def test_error_report_pass_fail():
    assert error_report([30, 31, 29.5], [30, 30, 30])["pass"]
    assert not error_report([30, 33], [30, 30])["pass"]
