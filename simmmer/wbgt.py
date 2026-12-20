"""WBGT estimation from the logger's three readings.

WBGT weights are from the US OSHA Technical Manual (Section III, Chapter 4):

* indoors / no sun:  WBGT = 0.7·Tnwb + 0.3·Tg
* outdoors in sun:   WBGT = 0.7·Tnwb + 0.2·Tg + 0.1·Ta

The logger does NOT measure the natural wet-bulb temperature Tnwb (weight 0.7). We estimate it
as ``Tpwb + k·(Tg − Ta) + c``, where Tpwb is the psychrometric wet-bulb (Stull 2011), and
``k``, ``c`` are fitted against a reference meter during the co-location week
(:func:`fit_k_c`). With k = c = 0 the estimate equals Tpwb, which is a lower bound: in still
air and under radiant heat a real natural wet-bulb reads higher. Uncalibrated loggers therefore
UNDER-read WBGT, which gives false safety, so always calibrate and publish the error.
"""
from __future__ import annotations

import numpy as np

ArrayLike = "float | np.ndarray"


def wet_bulb_stull(ta, rh):
    """Psychrometric wet-bulb (°C), Stull (2011), J. Appl. Meteor. Climatol. 50, 2267–2269.

    Valid for RH 5–99 % and Ta −20…50 °C near sea-level pressure; typical error < 1 °C.
    """
    ta = np.asarray(ta, dtype=float)
    rh = np.clip(np.asarray(rh, dtype=float), 0.0, 100.0)
    return (ta * np.arctan(0.151977 * np.sqrt(rh + 8.313659))
            + np.arctan(ta + rh) - np.arctan(rh - 1.676331)
            + 0.00391838 * rh ** 1.5 * np.arctan(0.023101 * rh)
            - 4.686035)


def natural_wet_bulb(ta, rh, tg, k: float = 0.0, c: float = 0.0):
    """Approximate natural wet-bulb: Tpwb + k·(Tg − Ta) + c (k, c from calibration)."""
    return wet_bulb_stull(ta, rh) + k * (np.asarray(tg, float) - np.asarray(ta, float)) + c


def wbgt(ta, rh, tg, indoor: bool = True, k: float = 0.0, c: float = 0.0):
    """WBGT estimate (°C)."""
    tnwb = natural_wet_bulb(ta, rh, tg, k, c)
    tg = np.asarray(tg, float)
    if indoor:
        return 0.7 * tnwb + 0.3 * tg
    return 0.7 * tnwb + 0.2 * tg + 0.1 * np.asarray(ta, float)


def rh_from_dewpoint(t, td):
    """Relative humidity (%) from temperature and dew point (Magnus, Alduchov & Eskridge 1996)."""
    a, b = 17.625, 243.04
    t, td = np.asarray(t, float), np.asarray(td, float)
    return np.clip(100.0 * np.exp(a * td / (b + td)) / np.exp(a * t / (b + t)), 0.0, 100.0)


def fit_k_c(ta, rh, tg, wbgt_ref, indoor: bool = True) -> tuple[float, float]:
    """Least-squares fit of (k, c) so the logger's WBGT matches a reference meter.

    WBGT is linear in k and c, so this is an ordinary least-squares problem.
    """
    ta, rh, tg, ref = (np.asarray(x, float) for x in (ta, rh, tg, wbgt_ref))
    tp = wet_bulb_stull(ta, rh)
    rest = 0.3 * tg if indoor else 0.2 * tg + 0.1 * ta
    y = ref - 0.7 * tp - rest
    A = np.column_stack([0.7 * (tg - ta), 0.7 * np.ones_like(ta)])
    ok = np.isfinite(y) & np.isfinite(A).all(axis=1)
    (k, c), *_ = np.linalg.lstsq(A[ok], y[ok], rcond=None)
    return float(k), float(c)


def error_report(wbgt_logger, wbgt_ref, tolerance: float = 2.0) -> dict:
    """Bias / MAE / max error / share within ±tolerance (the instrument check, target ±2 °C)."""
    e = np.asarray(wbgt_logger, float) - np.asarray(wbgt_ref, float)
    e = e[np.isfinite(e)]
    return {
        "n": int(e.size),
        "bias": float(e.mean()),
        "mae": float(np.abs(e).mean()),
        "max_abs": float(np.abs(e).max()),
        "within_tol": float((np.abs(e) <= tolerance).mean()),
        "pass": bool(np.abs(e).max() <= tolerance),
    }
