"""Turn tomorrow's hourly site forecast into heat levels and a short work-rest plan.

Do-no-harm rule: a plan only MOVES heavy work and ADDS rest and water. It never shortens the
shift or cuts hours, because for daily-wage workers unpaid rest is the main risk of harm.
"""
from __future__ import annotations

from functools import lru_cache
from importlib import resources

import pandas as pd
import yaml

LEVELS = ("normal", "caution", "high")
FORBIDDEN_LINE_PREFIXES = ("cut", "shorten", "send_home", "reduce_hours")


@lru_cache
def load_thresholds(profile: str = "screening_v0") -> dict:
    data = yaml.safe_load(resources.files("simmmer").joinpath("thresholds.yaml").read_text("utf-8"))
    th = data[profile]
    if not th["caution"] < th["high"]:
        raise ValueError(f"threshold profile {profile}: caution must be below high")
    return th


@lru_cache
def load_messages(lang: str) -> dict:
    path = resources.files("simmmer").joinpath("messages", f"{lang}.yaml")
    if not path.is_file():
        path = resources.files("simmmer").joinpath("messages", "en.yaml")
    return yaml.safe_load(path.read_text("utf-8"))


def level_of(value: float, th: dict) -> str:
    if value >= th["high"]:
        return "high"
    if value >= th["caution"]:
        return "caution"
    return "normal"


def shift_slice(fc_local: pd.DataFrame, shift_start: str, shift_end: str) -> pd.DataFrame:
    """Hours whose interval overlaps the shift (hour blocks are [ts, ts+1h))."""
    day = fc_local.index[0].normalize()
    s = day + pd.Timedelta(shift_start + ":00")
    e = day + pd.Timedelta(shift_end + ":00")
    starts = fc_local.index
    return fc_local[(starts + pd.Timedelta(hours=1) > s) & (starts < e)]


def make_plan(fc_local: pd.DataFrame, shift_start: str, shift_end: str, th: dict) -> dict:
    """fc_local: one local day of hourly forecast (tz-aware local index), column wbgt_p80
    (and optionally wbgt_p50). Returns plan codes, the hot window and hourly levels."""
    shift = shift_slice(fc_local, shift_start, shift_end)
    if shift.empty:
        return {"level_max": "normal", "window": None, "lines": ["water"], "hourly": []}
    levels = shift["wbgt_p80"].apply(level_of, th=th)
    top = max(levels, key=LEVELS.index)
    window = None
    lines: list[str] = []
    if top != "normal":
        hot = (levels == top).to_numpy()
        best, cur_start, best_len = None, None, 0
        for i, flag in enumerate(list(hot) + [False]):
            if flag and cur_start is None:
                cur_start = i
            if not flag and cur_start is not None:
                if i - cur_start > best_len:
                    best, best_len = (cur_start, i - 1), i - cur_start
                cur_start = None
        w0 = shift.index[best[0]]
        w1 = shift.index[best[1]] + pd.Timedelta(hours=1)
        window = (w0, w1)
        if w0 > shift.index[0]:
            lines.append("heavy_before")
        lines.append(f"rest_{top}")
    lines.append("water")
    assert not any(l.startswith(FORBIDDEN_LINE_PREFIXES) for l in lines), "plan must never cut hours"
    peak_col = "wbgt_p50" if "wbgt_p50" in shift else "wbgt_p80"
    hottest_ts = shift[peak_col].idxmax()
    return {
        "level_max": top,
        "window": window,
        "lines": lines,
        "hottest": float(shift[peak_col].max()),
        "hottest_ts": hottest_ts,
        "hourly": [(ts, lvl, float(v)) for (ts, lvl), v in zip(levels.items(), shift["wbgt_p80"])],
    }


def fmt_time(ts: pd.Timestamp) -> str:
    """11:30 AM / 2 PM style."""
    hour12 = ts.hour % 12 or 12
    suffix = "AM" if ts.hour < 12 else "PM"
    return f"{hour12}:{ts.minute:02d} {suffix}" if ts.minute else f"{hour12} {suffix}"


def render_message(plan: dict, alias: str, for_date: pd.Timestamp, lang: str = "en") -> str:
    m = load_messages(lang)
    ctx = {"alias": alias, "weekday": m["weekdays"][for_date.day_of_week]}
    if plan["window"]:
        ctx["start"], ctx["end"] = fmt_time(plan["window"][0]), fmt_time(plan["window"][1])
    out = [m["title"].format(**ctx), m["site"].format(**ctx), "",
           m["level"][plan["level_max"]].format(**ctx)]
    if plan.get("hourly"):
        out.append(m["hottest"].format(hottest=f"{plan['hottest']:.0f}",
                                       hottest_time=fmt_time(plan["hottest_ts"])))
    out.append("")
    for code in plan["lines"]:
        out.append("• " + m["lines"][code].format(**ctx))
    out += ["", m["ask"], "", m["footer"]]
    return "\n".join(out)
